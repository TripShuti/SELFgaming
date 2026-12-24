"""
SELFgaming — read-only web frontend over the SQLite database.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import threading
from collections import Counter
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version

from fastapi import FastAPI
from fastapi import Request
from fastapi.responses import Response

from selfgaming import db
from selfgaming.log import (
    get_logger,
    log_context,
    new_request_id,
    setup_logging,
)
from selfgaming.web.routes.api import router as api_router
from selfgaming.web.routes.auth import router as auth_router
from selfgaming.web.routes.dashboard import router as dashboard_router
from selfgaming.web.routes.friends import router as friends_router
from selfgaming.web.routes.games import router as games_router
from selfgaming.web.routes.steam import router as steam_router
from selfgaming.web.scheduler import _scheduler_loop

setup_logging()
LOGGER = get_logger("web")

app = FastAPI(title="SELFgaming")

app.include_router(api_router)
app.include_router(dashboard_router)
app.include_router(auth_router)
app.include_router(games_router)
app.include_router(steam_router)
app.include_router(friends_router)

_API_BURST_IDLE_SECONDS = 1.0
_api_bursts: dict[str, dict] = {}
_api_burst_tasks: dict[str, asyncio.Task] = {}
_api_burst_lock = asyncio.Lock()

_SLOW_REQUEST_MS = 500.0
_NOISY_PATHS = {
    "/favicon.ico",
    "/sync-poll",
    "/sync-friends-poll",
    "/steam/sync-poll",
}
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _app_version() -> str:
    try:
        return version("selfgaming")
    except PackageNotFoundError:
        return "dev"


def _client_ip(request: Request) -> str:
    if os.environ.get("SELFGAMING_TRUST_PROXY", "").strip().lower() in (
        "1", "true", "yes", "on",
    ):
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            return forwarded.split(",", 1)[0].strip() or "unknown"
    return request.client.host if request.client else "unknown"


def _api_route(path: str) -> str:
    # Collapse per-game detail paths so summaries stay compact.
    if path.startswith("/api/v1/games/"):
        return "/api/v1/games/{id}"
    if path.startswith("/api/v1/steam/games/"):
        return "/api/v1/steam/games/{appid}"
    return path


def _log_api_burst(client_key: str, burst: dict) -> None:
    routes = ", ".join(
        f"{route} x{count}" for route, count in sorted(burst["routes"].items())
    )
    methods = ",".join(sorted(burst.get("methods", {})))
    statuses = ", ".join(
        f"{status} x{count}"
        for status, count in sorted(burst.get("statuses", {}).items())
    )
    elapsed = (burst["last"] - burst["first"]) * 1000
    LOGGER.info(
        "API summary: client=%s %d requests, %d bytes, %d errors, "
        "%.0fms span, max %.0fms; methods=%s; statuses=%s; %s",
        client_key, burst["count"], burst["bytes"],
        burst["errors"], elapsed, burst.get("max_ms", 0.0),
        methods, statuses or "-", routes,
    )


async def _flush_api_burst(client_key: str) -> None:
    try:
        await asyncio.sleep(_API_BURST_IDLE_SECONDS)
        async with _api_burst_lock:
            burst = _api_bursts.pop(client_key, None)
            _api_burst_tasks.pop(client_key, None)
        if not burst:
            return
        _log_api_burst(client_key, burst)
    except asyncio.CancelledError:
        return


async def _flush_all_api_bursts() -> None:
    for task in list(_api_burst_tasks.values()):
        task.cancel()
    _api_burst_tasks.clear()
    async with _api_burst_lock:
        bursts = list(_api_bursts.items())
        _api_bursts.clear()
    for client_key, burst in bursts:
        _log_api_burst(client_key, burst)


async def _record_api_response(
    request: Request, response, elapsed_ms: float, client_ip: str
) -> None:
    now = time.monotonic()
    try:
        response_bytes = int(response.headers.get("content-length", "0"))
    except ValueError:
        response_bytes = 0
    async with _api_burst_lock:
        burst = _api_bursts.setdefault(client_ip, {
            "first": now, "last": now, "count": 0, "responses": 0,
            "bytes": 0, "errors": 0, "routes": Counter(),
            "methods": Counter(), "statuses": Counter(),
            "max_ms": 0.0, "total_ms": 0.0,
        })
        burst["last"] = now
        burst["count"] += 1
        burst["responses"] += 1
        burst["bytes"] += response_bytes
        burst["errors"] += response.status_code >= 400
        burst["routes"][_api_route(request.url.path)] += 1
        burst["methods"][request.method] += 1
        burst["statuses"][response.status_code] += 1
        burst["max_ms"] = max(burst["max_ms"], elapsed_ms)
        burst["total_ms"] += elapsed_ms
        old_task = _api_burst_tasks.get(client_ip)
        if old_task:
            old_task.cancel()
        _api_burst_tasks[client_ip] = asyncio.create_task(
            _flush_api_burst(client_ip)
        )


@app.middleware("http")
async def concise_access_log(request: Request, call_next):
    incoming = request.headers.get("x-request-id", "").strip()
    request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else new_request_id()
    client_ip = _client_ip(request)
    path = request.url.path
    started = time.perf_counter()
    with log_context(request_id=request_id):
        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000
            LOGGER.exception(
                "HTTP %s %s failed after %.1fms client=%s",
                request.method, path, elapsed_ms, client_ip,
            )
            response = Response("Internal Server Error", status_code=500)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        if path.startswith("/api/"):
            await _record_api_response(request, response, elapsed_ms, client_ip)
            if response.status_code >= 400:
                log = LOGGER.error if response.status_code >= 500 else LOGGER.warning
                log(
                    "API request failed: %s %s -> %d %.1fms client=%s",
                    request.method, _api_route(path), response.status_code,
                    elapsed_ms, client_ip,
                )
        else:
            status = response.status_code
            if path in _NOISY_PATHS and status < 400 and elapsed_ms < _SLOW_REQUEST_MS:
                LOGGER.debug(
                    "HTTP %s %s %d %.1fms client=%s",
                    request.method, path, status, elapsed_ms, client_ip,
                )
            elif status >= 500:
                LOGGER.error(
                    "HTTP %s %s %d %.1fms client=%s",
                    request.method, path, status, elapsed_ms, client_ip,
                )
            elif status >= 400 or elapsed_ms >= _SLOW_REQUEST_MS:
                LOGGER.warning(
                    "HTTP %s %s %d %.1fms client=%s%s",
                    request.method, path, status, elapsed_ms, client_ip,
                    " (slow)" if elapsed_ms >= _SLOW_REQUEST_MS else "",
                )
            else:
                LOGGER.info(
                    "HTTP %s %s %d %.1fms client=%s",
                    request.method, path, status, elapsed_ms, client_ip,
                )
    return response


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.on_event("startup")
def _startup() -> None:
    logging.getLogger("uvicorn.access").disabled = True
    if db.DB_PATH is None:
        from selfgaming import auth
        db.set_db_path(auth.get_db_path())
    db.init_db()
    from selfgaming import auth

    cfg: dict = {}
    try:
        cfg = auth.load_config()
    except Exception:
        LOGGER.warning("Could not read config during startup", exc_info=True)
    api_enabled = bool(
        (os.environ.get("SELFGAMING_API_KEY")
         or os.environ.get("PSNSELF_API_KEY") or "").strip()
    )
    tz = datetime.now().astimezone().tzinfo
    LOGGER.info(
        "SELFgaming started version=%s listen=0.0.0.0:8430 db=%s config_dir=%s "
        "timezone=%s api_readonly=%s psn_configured=%s steam_configured=%s",
        _app_version(), db.DB_PATH, auth.get_config_path().parent, tz,
        api_enabled, bool(cfg.get("npsso")),
        bool(cfg.get("steam_api_key") and cfg.get("steam_id")),
    )
    LOGGER.info("Scheduler launching (checks every 60s, catches up missed runs)")
    threading.Thread(target=_scheduler_loop, daemon=True).start()


@app.on_event("shutdown")
async def _shutdown() -> None:
    LOGGER.info("SELFgaming stopping")
    await _flush_all_api_bursts()

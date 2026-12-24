from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from selfgaming import auth, db, db_steam, sync
from selfgaming.log import get_logger, get_request_id, log_context
from selfgaming.web.template import templates
from selfgaming.web.utils import _auth_context

logger = get_logger("steam")
router = APIRouter()

_steam_sync_status: dict[str, Any] = {}
_steam_sync_lock = threading.Lock()


def _bg_steam_sync(request_id: str | None = None) -> None:
    with log_context(request_id=request_id):
        try:
            cfg = auth.load_config()
            api_key = cfg.get("steam_api_key", "")
            steam_id = cfg.get("steam_id", "")
            if not api_key or not steam_id:
                raise RuntimeError("Steam is not configured")
            playtime = sync.sync_steam_playtime(api_key, steam_id)
            if playtime.get("status") != "success":
                result = {"status": "error", "error": playtime.get("error", "Steam sync failed")}
            else:
                achievements = sync.sync_steam_achievements(api_key, steam_id, recent_only=False)
                result = {
                    "status": "success" if achievements.get("status") == "success" else "error",
                    "error": achievements.get("error"),
                    "games_updated": playtime.get("games_updated", 0),
                    "seconds_added": playtime.get("seconds_added", 0),
                    "achievements_updated": achievements.get("achievements_updated", 0),
                }
            with _steam_sync_lock:
                _steam_sync_status["steam"] = {
                    "running": False, "result": result, "error": None, "time": time.time(),
                }
        except Exception as exc:
            logger.exception("Background Steam sync failed")
            with _steam_sync_lock:
                _steam_sync_status["steam"] = {
                    "running": False, "result": None, "error": str(exc), "time": time.time(),
                }


def start_steam_sync() -> str | None:
    with _steam_sync_lock:
        if _steam_sync_status.get("steam", {}).get("running"):
            return "already running"
        _steam_sync_status["steam"] = {
            "running": True, "result": None, "error": None, "time": time.time(),
        }
    threading.Thread(
        target=_bg_steam_sync, args=(get_request_id(),), daemon=True
    ).start()
    return None


@router.post("/steam/sync")
def trigger_steam_sync(request: Request) -> HTMLResponse:
    cfg = auth.load_config()
    if not cfg.get("steam_api_key") or not cfg.get("steam_id"):
        logger.warning("Manual Steam sync requested but Steam is not configured")
        return HTMLResponse(
            '<span style="color: var(--err);">Steam is not configured — add API key and SteamID on '
            '<a href="/auth" class="underline">/auth</a></span>',
            status_code=400,
        )
    err = start_steam_sync()
    if err:
        logger.info("Manual Steam sync requested but already running")
        return HTMLResponse('<span style="color: var(--fg-dim);">⏳ Steam sync already in progress</span>')
    logger.info("Manual Steam sync requested")
    return HTMLResponse(
        '<span style="color: var(--accent);">Steam sync started…</span>'
        '<span hx-get="/steam/sync-poll" hx-trigger="every 2s" hx-target="#steam-sync-msg" hx-swap="innerHTML"></span>'
    )


@router.get("/steam/sync-poll")
def steam_sync_poll(request: Request) -> HTMLResponse:
    with _steam_sync_lock:
        st = _steam_sync_status.get("steam", {})
        if st.get("running"):
            return HTMLResponse(
                '<span style="color: var(--fg-dim);">⏳ Syncing Steam…</span>'
                '<span hx-get="/steam/sync-poll" hx-trigger="every 2s" hx-target="#steam-sync-msg" hx-swap="innerHTML"></span>'
            )
        result = st.get("result")
        error = st.get("error")
        _steam_sync_status.pop("steam", None)
    if error:
        return HTMLResponse(f'<span style="color: var(--err);">Failed: {error}</span>')
    if result:
        if result.get("status") == "error":
            return HTMLResponse(f'<span style="color: var(--err);">Failed: {result.get("error")}</span>')
        return HTMLResponse(
            '<span style="color: var(--accent);">'
            f'✓ Steam: {result.get("games_updated", 0)} games, '
            f'{result.get("achievements_updated", 0)} achievements'
            '</span>'
        )
    return HTMLResponse('<span style="color: var(--fg-dim);">Waiting…</span>')


def _unix_label(value: int | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "—"


@router.get("/steam/game/{appid}", response_class=HTMLResponse)
def steam_game_detail(request: Request, appid: int) -> HTMLResponse:
    conn = db.get_conn()
    game = db_steam.get_steam_game(conn, appid)
    if game is None:
        raise HTTPException(status_code=404, detail="Steam game not found")
    achievements = [dict(row) for row in db_steam.get_steam_achievements(conn, appid)]
    for a in achievements:
        a["unlocked_label"] = _unix_label(a.get("unlock_time"))
    periods = db_steam.get_steam_game_periods(conn, appid)
    return templates.TemplateResponse(request, "steam_game_detail.html", {
        **_auth_context(), "active": "", "game": game,
        "achievements": achievements, **periods,
    })


@router.post("/steam/game/{appid}/achievements")
async def refresh_steam_achievements(request: Request, appid: int) -> HTMLResponse:
    cfg = auth.load_config()
    api_key = cfg.get("steam_api_key", "")
    steam_id = cfg.get("steam_id", "")
    if not api_key or not steam_id:
        return HTMLResponse('<span style="color: var(--err);">Steam is not configured</span>')
    logger.info("Manual Steam achievements refresh requested for appid=%s", appid)
    result = await run_in_threadpool(
        sync.sync_steam_achievements, api_key, steam_id, [appid]
    )
    if result.get("status") != "success":
        return HTMLResponse(
            f'<span style="color: var(--err);">Failed: {result.get("error", "Steam error")}</span>'
        )
    return HTMLResponse(
        '<span style="color: var(--accent);">✓ Achievements refreshed</span>',
        headers={"HX-Refresh": "true"},
    )

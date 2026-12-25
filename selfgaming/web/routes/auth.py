from __future__ import annotations

import threading
import time
import re
from urllib.parse import urlsplit
from starlette.concurrency import run_in_threadpool

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from selfgaming import auth, sync, notifications
from selfgaming.log import get_logger, get_request_id, log_context, safe_error
from selfgaming.web.scheduler import _load_schedule, _save_schedule
from selfgaming.web.template import templates
from selfgaming.web.utils import _auth_context

router = APIRouter()
logger = get_logger("auth")


@router.get("/auth", response_class=HTMLResponse)
def auth_page(request: Request) -> HTMLResponse:
    sc = _load_schedule()
    cfg = auth.load_config()
    telegram = cfg.get("telegram", {})
    return templates.TemplateResponse(request, "auth.html", {
        **_auth_context(), "active": "auth",
        "telegram": {k: v for k, v in telegram.items() if k != "bot_token"},
        "telegram_token_saved": bool(telegram.get("bot_token")),
        "daily_sync_enabled": sc.get("daily_sync_enabled", False),
        "last_auto_sync_date": sc.get("last_auto_sync_date"),
        "steam_id_value": cfg.get("steam_id", ""),
        "steam_key_saved": bool(cfg.get("steam_api_key")),
        "steam_sync_enabled": sc.get("steam_sync_enabled", True),
        "steam_last_auto_sync_date": sc.get("steam_last_auto_sync_date"),
    })


@router.post("/auth")
async def auth_submit(request: Request) -> HTMLResponse:
    form = await request.form()
    npsso = str(form.get("npsso") or "").strip()

    if len(npsso) != 64:
        logger.warning("NPSSO validation failed: expected 64 characters")
        return HTMLResponse('<span style="color: var(--err);">NPSSO must be exactly 64 characters</span>')

    result = auth.validate_npsso(npsso)
    if result is None:
        logger.warning("NPSSO validation failed: PlayStation rejected the cookie")
        return HTMLResponse('<span style="color: var(--err);">Invalid NPSSO. Make sure you copied it correctly.</span>')
    online_id, account_id = result

    cfg = auth.load_config()
    cfg.update({"npsso": npsso, "online_id": online_id, "account_id": account_id})
    auth.save_config(cfg)
    logger.info("PSN authenticated for %s; starting initial syncs", online_id)
    request_id = get_request_id()

    def _run_both():
        with log_context(request_id=request_id):
            try:
                sync.sync_trophies(npsso)
                time.sleep(30)
                sync.fetch_friends_leaderboard(npsso)
            except Exception:
                logger.exception("Post-authentication sync failed")
    threading.Thread(target=_run_both, daemon=True).start()

    return HTMLResponse(
        f'<span style="color: var(--accent);">✓ Connected as {online_id}! '
        f'Sync started in background — reload in a few minutes.</span>'
    )


@router.post("/auth/schedule")
async def auth_schedule(request: Request) -> HTMLResponse:
    form = await request.form()
    enabled = str(form.get("daily_sync_enabled", "0")).strip() in ("1", "true", "on")
    _save_schedule({"daily_sync_enabled": enabled})
    logger.info("Daily trophy sync %s by user", "enabled" if enabled else "disabled")
    status = "enabled ✓ — runs daily between 23:00 and 00:00; missed runs resume automatically" if enabled else "disabled"
    return HTMLResponse(f'<span style="color: var(--accent);">✓ PSN auto sync {status}</span>')


@router.post("/auth/steam-schedule")
async def steam_schedule(request: Request) -> HTMLResponse:
    form = await request.form()
    enabled = str(form.get("steam_daily_sync_enabled", "0")).strip() in ("1", "true", "on")
    _save_schedule({"steam_sync_enabled": enabled,
                    "steam_retry_at": None, "steam_retry_count": 0})
    logger.info("Daily Steam sync %s by user", "enabled" if enabled else "disabled")
    status = "enabled ✓ — runs daily between 23:00 and 00:00; missed runs resume automatically" if enabled else "disabled"
    return HTMLResponse(f'<span style="color: var(--accent);">✓ Steam auto sync {status}</span>')


@router.post("/auth/steam")
async def steam_auth(request: Request) -> HTMLResponse:
    from selfgaming.sync.steam_sync import validate_steam_credentials

    form = await request.form()
    cfg = auth.load_config()
    api_key = str(form.get("steam_api_key") or "").strip()
    if not api_key:
        api_key = cfg.get("steam_api_key", "")
    steam_input = str(form.get("steam_id") or "").strip()
    if not api_key or not steam_input:
        logger.warning("Steam credential validation failed: missing API key or SteamID")
        return HTMLResponse('<span style="color: var(--err);">Enter both a Steam Web API key and a SteamID64 (or profile URL).</span>')

    result = await run_in_threadpool(validate_steam_credentials, api_key, steam_input)
    if result is None:
        logger.warning("Steam credential validation failed: API rejected credentials or Steam is unreachable")
        return HTMLResponse('<span style="color: var(--err);">Could not validate Steam credentials. Check the API key, SteamID64 and network.</span>')
    steam_id, persona = result
    cfg.update({
        "steam_api_key": api_key,
        "steam_id": steam_id,
        "steam_persona_name": persona,
    })
    auth.save_config(cfg)

    schedule = _load_schedule()
    if "steam_sync_enabled" in form:
        enabled = str(form.get("steam_sync_enabled", "0")).strip().lower() in ("1", "true", "on", "yes")
    else:
        enabled = schedule.get("steam_sync_enabled", True)
    _save_schedule({
        "steam_sync_enabled": enabled,
        "steam_next_sync_at": None,
        "steam_retry_at": None,
        "steam_retry_count": 0,
        "steam_blocked_credentials": None,
    })

    from selfgaming.web.routes.steam import start_steam_sync
    start_steam_sync()
    logger.info("Steam credentials saved (persona=%s, auto_sync=%s)", persona, enabled)
    return HTMLResponse(
        f'<span style="color: var(--accent);">✓ Steam connected as {persona}! '
        f'Steam sync started in background.</span>'
    )


@router.post("/auth/telegram")
async def telegram_settings(request: Request) -> HTMLResponse:
    form = await request.form()
    cfg = auth.load_config()
    previous = cfg.get("telegram", {})
    token = str(form.get("bot_token") or "").strip() or previous.get("bot_token", "")
    chat_id = str(form.get("chat_id") or "").strip()
    auth_url = str(form.get("auth_url") or "").strip()
    enabled = form.get("telegram_enabled") == "1"
    if token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        return HTMLResponse("Invalid bot token format.")
    if chat_id and not re.fullmatch(r"-?[0-9]+", chat_id):
        return HTMLResponse("Chat ID must be a number.")
    if auth_url and (urlsplit(auth_url).scheme not in ("http", "https") or not urlsplit(auth_url).netloc):
        return HTMLResponse("Authentication URL must start with http:// or https://.")
    if (enabled or form.get("action") == "test") and not (token and chat_id):
        return HTMLResponse("Enter a bot token and chat ID first.")
    settings = {"bot_token": token, "chat_id": chat_id, "auth_url": auth_url, "enabled": enabled}
    if form.get("action") == "test":
        try:
            await run_in_threadpool(notifications.send_telegram, settings, "SELFgaming: Telegram notifications are working.")
        except RuntimeError as exc:
            logger.warning("Telegram test message failed: %s", safe_error(exc))
            return HTMLResponse(str(exc))
        logger.info("Telegram test message delivered")
        return HTMLResponse("Test message sent. Click Save to store these settings.")
    cfg["telegram"] = settings
    auth.save_config(cfg)
    logger.info("Telegram notification settings saved (enabled=%s)", enabled)
    await run_in_threadpool(notifications.notify_pending)
    return HTMLResponse("Telegram settings saved.")

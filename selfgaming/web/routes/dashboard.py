from __future__ import annotations

import re
import threading
import time
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from selfgaming import auth, db, db_gamestats, db_steam, sync
from selfgaming.log import get_logger, get_request_id, log_context
from selfgaming.web.services.friend_service import FriendService
from selfgaming.web.services.game_service import GameService
from selfgaming.web.services.stats_service import StatsService
from selfgaming.web.template import templates
from selfgaming.web.utils import RARITY_COLORS, RARITY_LABELS, _auth_context, _month_label, _prev_month, _next_month

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

logger = get_logger("dashboard")
router = APIRouter()

_sync_status: dict[str, Any] = {}
_sync_lock = threading.Lock()
_POLL_TARGET_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _poll_target(request: Request, default: str = "sync-msg") -> str:
    target = str(request.query_params.get("target") or "").strip()
    return target if _POLL_TARGET_RE.fullmatch(target) else default


def _poll_span(poll_url: str, target: str) -> str:
    return (
        f'<span hx-get="{poll_url}" hx-trigger="every 2s" '
        f'hx-target="#{target}" hx-swap="innerHTML"></span>'
    )


def _bg_sync(npsso: str, kind: str, request_id: str | None = None) -> None:
    with log_context(request_id=request_id):
        try:
            if kind == "trophy":
                result = sync.sync_trophies(npsso)
            else:
                result = sync.fetch_friends_leaderboard(npsso)
            with _sync_lock:
                _sync_status[kind] = {"running": False, "result": result, "error": None, "time": time.time()}
        except Exception as e:
            logger.exception("Background %s sync failed", kind)
            with _sync_lock:
                _sync_status[kind] = {"running": False, "result": None, "error": str(e), "time": time.time()}


def _start_sync(kind: str, npsso: str) -> str | None:
    with _sync_lock:
        st = _sync_status.get(kind, {})
        if st.get("running"):
            return "already running"
        _sync_status[kind] = {"running": True, "result": None, "error": None, "time": time.time()}
    threading.Thread(
        target=_bg_sync, args=(npsso, kind, get_request_id()), daemon=True
    ).start()
    return None


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    conn = db.get_conn()
    gs = GameService(conn)
    ss = StatsService(conn)
    fs = FriendService(conn)
    today = date.today()

    games = gs.get_games()
    recent = gs.get_recent(limit=8)
    heatmap = ss.build_heatmap(today)
    playtime = ss.get_playtime_summary(today)
    psn_total_seconds = db_gamestats.get_total_play_time(conn)
    rarest = gs.get_rarest(limit=5)
    steam_games = db_steam.get_steam_games(conn)
    steam_counts = db_steam.get_steam_counts(conn)
    steam_rarest = db_steam.get_rarest_steam_achievements(conn, limit=5)
    steam_recent = db_steam.get_recent_steam_achievements(conn, limit=8)
    steam_last_sync = db_steam.get_last_steam_sync(conn, "playtime")
    steam_profile_row = db_steam.get_steam_profile(conn)
    steam_profile = dict(steam_profile_row) if steam_profile_row else None

    ac = _auth_context()
    self_stats = fs.get_by_account_id(ac.get("account_id", "")) if ac.get("account_id") else None

    has_no_time = any(g.play_seconds == 0 for g in games)

    return templates.TemplateResponse(request, "index.html", {
        **ac, "active": "dashboard",
        "games": games, "recent": recent, "heatmap": heatmap,
        "playtime": playtime,
        "psn_total_seconds": psn_total_seconds,
        "rarest": rarest, "self_stats": self_stats,
        "steam_games": steam_games, "steam_counts": steam_counts,
        "steam_profile": steam_profile,
        "steam_rarest": steam_rarest, "steam_recent": steam_recent,
        "steam_last_sync": dict(steam_last_sync) if steam_last_sync else None,
        "today_year": today.year, "today_month": today.month,
        "has_no_time_games": has_no_time,
        "rarity_labels": RARITY_LABELS,
        "rarity_colors": RARITY_COLORS,
    })


@router.get("/partials/day/{date_str}", response_class=HTMLResponse)
def partial_day(request: Request, date_str: str) -> HTMLResponse:
    if not _DATE_RE.match(date_str):
        return HTMLResponse('<span style="color: var(--err);">Invalid date</span>', status_code=400)
    conn = db.get_conn()
    ss = StatsService(conn)
    trophies = ss.get_daily_counts(date_str)
    steam_achievements = db_steam.get_steam_achievements_by_date(db.get_conn(), date_str)
    return templates.TemplateResponse(request, "partials/day_detail.html", {
        "date_str": date_str, "trophies": trophies,
        "steam_achievements": steam_achievements,
    })


@router.get("/partials/calendar/{year}/{month}", response_class=HTMLResponse)
def partial_calendar(request: Request, year: int, month: int) -> HTMLResponse:
    conn = db.get_conn()
    ss = StatsService(conn)
    cells = ss.get_calendar_data(year, month)
    month_total = sum(c["seconds"] for c in cells if c is not None)
    py, pm = _prev_month(year, month)
    ny, nm = _next_month(year, month)
    return templates.TemplateResponse(request, "partials/calendar.html", {
        "cells": cells, "label": _month_label(year, month),
        "prev_year": py, "prev_month": pm, "next_year": ny, "next_month": nm,
        "month_total": month_total,
    })


@router.get("/partials/playday/{date_str}", response_class=HTMLResponse)
def partial_play_day(request: Request, date_str: str) -> HTMLResponse:
    if not _DATE_RE.match(date_str):
        return HTMLResponse('<span style="color: var(--err);">Invalid date</span>', status_code=400)
    conn = db.get_conn()
    ss = StatsService(conn)
    details = ss.get_play_day_details(date_str)
    return templates.TemplateResponse(request, "partials/calendar_day_detail.html", {
        "date_str": date_str, "details": details,
    })


@router.get("/partials/playrange/{since}/{until}", response_class=HTMLResponse)
def partial_play_range(request: Request, since: str, until: str) -> HTMLResponse:
    if not _DATE_RE.match(since) or not _DATE_RE.match(until):
        return HTMLResponse('<span style="color: var(--err);">Invalid date</span>', status_code=400)
    conn = db.get_conn()
    ss = StatsService(conn)
    details = ss.get_range_play_details(since, until)
    return templates.TemplateResponse(request, "partials/calendar_day_detail.html", {
        "date_str": f"{since} – {until}", "details": details,
    })


@router.post("/sync")
def trigger_sync(request: Request) -> HTMLResponse:
    config = auth.load_config()
    if not config.get("npsso"):
        return HTMLResponse(
            '<span style="color: var(--err);">Not authenticated</span>',
            status_code=400,
        )
    err = _start_sync("trophy", config["npsso"])
    if err:
        logger.info("Manual trophy sync requested but already running")
        return HTMLResponse('<span style="color: var(--fg-dim);">⏳ Sync already in progress</span>')
    logger.info("Manual trophy sync requested")
    target = _poll_target(request)
    poll_url = "/sync-poll" if target == "sync-msg" else f"/sync-poll?target={target}"
    return HTMLResponse(
        '<span style="color: var(--accent);">PSN sync started…</span>'
        + _poll_span(poll_url, target)
    )


@router.get("/sync-poll")
def sync_poll(request: Request) -> HTMLResponse:
    target = _poll_target(request)
    poll_url = "/sync-poll" if target == "sync-msg" else f"/sync-poll?target={target}"
    with _sync_lock:
        st = _sync_status.get("trophy", {})
        if st.get("running"):
            return HTMLResponse(
                '<span style="color: var(--fg-dim);">⏳ Syncing PSN…</span>'
                + _poll_span(poll_url, target)
            )
        result = st.get("result")
        error = st.get("error")
        _sync_status.pop("trophy", None)
    if error:
        return HTMLResponse(f'<span style="color: var(--err);">Failed: {error}</span>')
    if result:
        if result.get("status") == "error":
            return HTMLResponse(f'<span style="color: var(--err);">Failed: {result["error"]}</span>')
        msg = f'✓ PSN: {result["games_updated"]} games, {result["trophies_added"]} trophies'
        if result.get("warnings"):
            msg += f'<br><span style="color: var(--fg-dim);">⚠ {len(result["warnings"])} warnings (no play time data)</span>'
        return HTMLResponse(f'<span style="color: var(--accent);">{msg}</span>')
    return HTMLResponse('<span style="color: var(--fg-dim);">Waiting…</span>')


@router.post("/sync-friends")
def trigger_sync_friends(request: Request) -> HTMLResponse:
    config = auth.load_config()
    if not config.get("npsso"):
        return HTMLResponse(
            '<span style="color: var(--err);">Not authenticated</span>',
            status_code=400,
        )
    err = _start_sync("friends", config["npsso"])
    if err:
        logger.info("Manual friends sync requested but already running")
        return HTMLResponse('<span style="color: var(--fg-dim);">⏳ Sync already in progress</span>')
    logger.info("Manual friends sync requested")
    return HTMLResponse(
        '<span style="color: var(--accent);">Syncing friends…</span>'
        '<span hx-get="/sync-friends-poll" hx-trigger="every 2s" hx-target="#friends-sync-msg" hx-swap="innerHTML"></span>'
    )


@router.get("/sync-friends-poll")
def sync_friends_poll(request: Request) -> HTMLResponse:
    with _sync_lock:
        st = _sync_status.get("friends", {})
        if st.get("running"):
            return HTMLResponse(
                '<span style="color: var(--fg-dim);">⏳ Syncing…</span>'
                '<span hx-get="/sync-friends-poll" hx-trigger="every 2s" hx-target="#friends-sync-msg" hx-swap="innerHTML"></span>'
            )
        result = st.get("result")
        error = st.get("error")
        _sync_status.pop("friends", None)
    if error:
        return HTMLResponse(f'<span style="color: var(--err);">Failed: {error}</span>')
    if result:
        return HTMLResponse(
            f'<span style="color: var(--accent);">'
            f'✓ Completed: {result["processed"]} friends, {result["games_stored"]} games'
            f'</span>'
        )
    return HTMLResponse('<span style="color: var(--fg-dim);">Waiting…</span>')

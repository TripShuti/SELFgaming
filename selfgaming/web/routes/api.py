"""Versioned, read-only integration API over the already-synced local database."""
from __future__ import annotations

import os
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from selfgaming import db, db_steam
from selfgaming.log import get_logger

logger = get_logger("api")
bearer = HTTPBearer(auto_error=False)


def require_api_key(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    expected = (os.environ.get("SELFGAMING_API_KEY")
                or os.environ.get("PSNSELF_API_KEY") or "").strip()
    if not expected:
        logger.warning(
            "Integration API rejected request: API is disabled (%s %s)",
            request.method, request.url.path,
        )
        raise HTTPException(503, "Integration API is disabled: configure SELFGAMING_API_KEY")
    if (credentials is None or credentials.scheme.lower() != "bearer"
            or not secrets.compare_digest(credentials.credentials.encode(), expected.encode())):
        logger.warning(
            "Integration API rejected request: invalid or missing API key (%s %s)",
            request.method, request.url.path,
        )
        raise HTTPException(401, "Invalid API key", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/api/v1", tags=["Integration API"], dependencies=[Depends(require_api_key)])


# These queries intentionally omit NPSSO, credentials, friends and private config.
GAME_SELECT = """
SELECT g.np_communication_id AS id, g.np_title_id AS title_id,
       g.title_name AS name, g.title_icon_url AS cover_url, g.platform,
       g.progress, g.earned_bronze, g.earned_silver, g.earned_gold, g.earned_platinum,
       gs.total_seconds AS playtime_seconds, gs.play_count,
       gs.first_played, gs.last_played, g.updated_at
FROM games g LEFT JOIN game_stats gs ON gs.np_communication_id = g.np_communication_id
"""


@router.get("/games")
def search_games(
    q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    # Casefold in Python gives predictable Unicode search with stock SQLite.
    needle = q.strip().casefold()
    conn = db.get_conn()
    rows = conn.execute(GAME_SELECT + " ORDER BY g.title_name COLLATE NOCASE, g.np_communication_id").fetchall()
    matches = [dict(row) for row in rows if needle in row["name"].casefold()]
    return {"games": matches[offset:offset + limit], "total": len(matches), "limit": limit, "offset": offset}


@router.get("/games/{game_id}")
def get_game(game_id: str) -> dict:
    row = db.get_conn().execute(GAME_SELECT + " WHERE g.np_communication_id = ?", (game_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Game not found in the synced PSN library")
    return dict(row)


@router.get("/status")
def sync_status() -> dict:
    row = db.get_conn().execute(
        "SELECT started_at, finished_at, status FROM sync_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {"api_version": 1, "last_sync": dict(row) if row else None}


STEAM_GAME_SELECT = """
SELECT appid AS id, name, icon_url AS cover_url, total_seconds AS playtime_seconds,
       playtime_forever, playtime_disconnected, playtime_2weeks,
       rtime_last_played, achievement_total, achievement_unlocked,
       achievements_synced_at, updated_at
FROM steam_games
"""


def _steam_game_dict(row) -> dict:
    data = dict(row)
    rtime = data.get("rtime_last_played")
    data["last_played"] = None
    if rtime:
        from datetime import datetime, timezone
        try:
            data["last_played"] = datetime.fromtimestamp(
                int(rtime), tz=timezone.utc
            ).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return data


@router.get("/steam/games")
def search_steam_games(
    q: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    needle = q.strip().casefold()
    rows = db.get_conn().execute(
        STEAM_GAME_SELECT + " ORDER BY name COLLATE NOCASE, appid"
    ).fetchall()
    matches = [_steam_game_dict(r) for r in rows if needle in (r["name"] or "").casefold()]
    return {"games": matches[offset:offset + limit], "total": len(matches),
            "limit": limit, "offset": offset}


@router.get("/steam/games/{appid}")
def get_steam_game(appid: int) -> dict:
    conn = db.get_conn()
    row = conn.execute(STEAM_GAME_SELECT + " WHERE appid = ?", (appid,)).fetchone()
    if row is None:
        raise HTTPException(404, "Game not found in the synced Steam library")
    result = _steam_game_dict(row)
    result["achievements"] = [
        dict(a) for a in db_steam.get_steam_achievements(conn, appid)
    ]
    return result


@router.get("/steam/status")
def steam_sync_status() -> dict:
    conn = db.get_conn()
    row = db_steam.get_last_steam_sync(conn)
    counts = db_steam.get_steam_counts(conn)
    return {"last_sync": dict(row) if row else None, "counts": counts}

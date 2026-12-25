from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta


def _play_date(rtime_last_played: int | None) -> str:
    if rtime_last_played and rtime_last_played > 0:
        try:
            return datetime.fromtimestamp(rtime_last_played).date().isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return date.today().isoformat()


def update_steam_game(conn: sqlite3.Connection, game: dict) -> int:
    """Upsert a Steam library entry and record the positive playtime delta.

    Returns the recorded delta in seconds (0 for the first sighting/baseline).
    The first sighting never invents calendar history for time accumulated
    before the app started tracking this account.
    """
    appid = int(game["appid"])
    forever = int(game.get("playtime_forever") or 0)
    disconnected = int(game.get("playtime_disconnected") or 0)
    new_total = max(0, forever + disconnected) * 60
    rtime = game.get("rtime_last_played") or None
    if rtime is not None:
        rtime = int(rtime) or None

    old = conn.execute(
        "SELECT total_seconds FROM steam_games WHERE appid = ?", (appid,)
    ).fetchone()
    delta = 0
    stored_total = new_total
    if old is not None:
        old_total = int(old["total_seconds"] or 0)
        if new_total > old_total:
            delta = new_total - old_total
            conn.execute("""
                INSERT INTO steam_play_delta_history (appid, date, delta_seconds)
                VALUES (?, ?, ?)
                ON CONFLICT(appid, date)
                DO UPDATE SET delta_seconds = delta_seconds + excluded.delta_seconds
            """, (appid, _play_date(rtime), delta))
            stored_total = new_total
        else:
            # Guard against transient API resets: never let totals move back.
            stored_total = old_total

    conn.execute("""
        INSERT INTO steam_games (
            appid, name, icon_url, has_stats, family_shared,
            playtime_forever, playtime_disconnected, playtime_2weeks,
            playtime_windows, playtime_mac, playtime_linux,
            rtime_last_played, total_seconds, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(appid) DO UPDATE SET
            name = excluded.name,
            icon_url = excluded.icon_url,
            has_stats = excluded.has_stats,
            family_shared = excluded.family_shared,
            playtime_forever = excluded.playtime_forever,
            playtime_disconnected = excluded.playtime_disconnected,
            playtime_2weeks = excluded.playtime_2weeks,
            playtime_windows = excluded.playtime_windows,
            playtime_mac = excluded.playtime_mac,
            playtime_linux = excluded.playtime_linux,
            rtime_last_played = excluded.rtime_last_played,
            total_seconds = excluded.total_seconds,
            updated_at = excluded.updated_at
    """, (
        appid, game.get("name") or f"Steam App {appid}", game.get("icon_url"),
        int(bool(game.get("has_community_visible_stats"))),
        int(bool(game.get("family_shared"))),
        forever, disconnected, int(game.get("playtime_2weeks") or 0),
        int(game.get("playtime_windows_forever") or 0),
        int(game.get("playtime_mac_forever") or 0),
        int(game.get("playtime_linux_forever") or 0),
        rtime, stored_total,
    ))
    return delta


def get_steam_game(conn: sqlite3.Connection, appid: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM steam_games WHERE appid = ?", (appid,)
    ).fetchone()


def get_steam_games(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT * FROM steam_games
        ORDER BY (total_seconds > 0) DESC, name COLLATE NOCASE
    """).fetchall()


def get_steam_achievements(conn: sqlite3.Connection, appid: int) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT * FROM steam_achievements
        WHERE appid = ?
        ORDER BY achieved DESC, (unlock_time IS NULL), unlock_time DESC,
                 (global_percent IS NULL), global_percent ASC, name COLLATE NOCASE
    """, (appid,)).fetchall()


def get_steam_game_periods(conn: sqlite3.Connection, appid: int) -> dict:
    today = date.today()
    day = today.isoformat()
    week_start = (today - timedelta(days=today.weekday())).isoformat()
    month_start = today.replace(day=1).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    row = conn.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN date = ? THEN delta_seconds END), 0) AS today_sec,
            COALESCE(SUM(CASE WHEN date >= ? AND date <= ? THEN delta_seconds END), 0) AS week_sec,
            COALESCE(SUM(CASE WHEN date >= ? AND date <= ? THEN delta_seconds END), 0) AS month_sec
        FROM steam_play_delta_history
        WHERE appid = ? AND date >= ? AND date <= ?
    """, (day, week_start, today.isoformat(), month_start, today.isoformat(),
          appid, week_start, tomorrow)).fetchone()
    return {
        "today_sec": int(row["today_sec"] or 0),
        "week_sec": int(row["week_sec"] or 0),
        "month_sec": int(row["month_sec"] or 0),
    }


def replace_steam_achievements(conn: sqlite3.Connection, appid: int,
                               achievements: list[dict]) -> tuple[int, int]:
    unlocked = sum(1 for a in achievements if a.get("achieved"))
    conn.execute("DELETE FROM steam_achievements WHERE appid = ?", (appid,))
    conn.executemany("""
        INSERT INTO steam_achievements (
            appid, api_name, name, description, hidden, icon_url, icon_gray_url,
            achieved, unlock_time, global_percent
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, [(
        appid, a["api_name"], a.get("name"), a.get("description"),
        int(bool(a.get("hidden"))), a.get("icon_url"), a.get("icon_gray_url"),
        int(bool(a.get("achieved"))), a.get("unlock_time"),
        a.get("global_percent"),
    ) for a in achievements])
    conn.execute("""
        UPDATE steam_games
        SET achievement_total = ?, achievement_unlocked = ?,
            achievements_synced_at = datetime('now')
        WHERE appid = ?
    """, (len(achievements), unlocked, appid))
    return len(achievements), unlocked


def get_rarest_steam_achievements(conn: sqlite3.Connection, limit: int = 5) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT a.*, g.name AS title_name
        FROM steam_achievements a
        JOIN steam_games g ON g.appid = a.appid
        WHERE a.achieved = 1 AND a.global_percent IS NOT NULL
        ORDER BY a.global_percent ASC
        LIMIT ?
    """, (limit,)).fetchall()


def get_recent_steam_achievements(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT a.*, g.name AS title_name
        FROM steam_achievements a
        JOIN steam_games g ON g.appid = a.appid
        WHERE a.achieved = 1 AND a.unlock_time IS NOT NULL AND a.unlock_time > 0
        ORDER BY a.unlock_time DESC
        LIMIT ?
    """, (limit,)).fetchall()


def upsert_steam_profile(conn: sqlite3.Connection, steam_id: str, profile: dict) -> None:
    conn.execute("""
        INSERT INTO steam_profile (
            steam_id, player_level, player_xp, badge_count, updated_at
        ) VALUES (?, ?, ?, ?, datetime('now'))
        ON CONFLICT(steam_id) DO UPDATE SET
            player_level = excluded.player_level,
            player_xp = excluded.player_xp,
            badge_count = excluded.badge_count,
            updated_at = excluded.updated_at
    """, (
        steam_id,
        int(profile.get("player_level") or 0),
        int(profile.get("player_xp") or 0),
        int(profile.get("badge_count") or 0),
    ))


def get_steam_profile(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM steam_profile ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()


def get_steam_counts(conn: sqlite3.Connection) -> dict:
    row = conn.execute("""
        SELECT COUNT(*) AS games,
               COALESCE(SUM(achievement_unlocked), 0) AS unlocked,
               COALESCE(SUM(achievement_total), 0) AS total,
               COALESCE(SUM(total_seconds), 0) AS seconds
        FROM steam_games
    """).fetchone()
    return dict(row) if row else {"games": 0, "unlocked": 0, "total": 0, "seconds": 0}


def start_steam_sync(conn: sqlite3.Connection, kind: str = "playtime") -> int:
    cur = conn.execute(
        "INSERT INTO steam_sync_log (kind) VALUES (?)", (kind,)
    )
    return int(cur.lastrowid or 0)


def finish_steam_sync(conn: sqlite3.Connection, sync_id: int, status: str,
                      games_updated: int = 0, achievements_updated: int = 0,
                      error_message: str | None = None) -> None:
    conn.execute("""
        UPDATE steam_sync_log
        SET finished_at = datetime('now'), status = ?, games_updated = ?,
            achievements_updated = ?, error_message = ?
        WHERE id = ?
    """, (status, games_updated, achievements_updated, error_message, sync_id))


def get_last_steam_sync(conn: sqlite3.Connection, kind: str | None = None) -> sqlite3.Row | None:
    if kind:
        return conn.execute(
            "SELECT * FROM steam_sync_log WHERE kind = ? ORDER BY id DESC LIMIT 1",
            (kind,),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM steam_sync_log ORDER BY id DESC LIMIT 1"
    ).fetchone()


def get_steam_achievements_by_date(conn: sqlite3.Connection,
                                   date_str: str) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT a.*, g.name AS title_name
        FROM steam_achievements a
        JOIN steam_games g ON g.appid = a.appid
        WHERE a.achieved = 1 AND a.unlock_time IS NOT NULL AND a.unlock_time > 0
          AND DATE(a.unlock_time, 'unixepoch', 'localtime') = ?
        ORDER BY a.unlock_time
    """, (date_str,)).fetchall()

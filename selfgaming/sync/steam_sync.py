from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from .. import db, db_steam
from ..log import get_logger, log_context, new_job_id, safe_error

logger = get_logger("steam_sync")

STEAM_API = "https://api.steampowered.com"
STEAM_ICON = "https://shared.akamai.steamstatic.com/community_assets/images/apps/{appid}/{icon}.jpg"
_HTTP_TIMEOUT = 20
_steam_sync_lock = Lock()


class SteamAPIError(RuntimeError):
    pass


def _api_get(path: str, params: dict) -> dict:
    query = urllib.parse.urlencode(params)
    url = f"{STEAM_API}/{path}?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": "SELFgaming/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SteamAPIError(f"Steam API HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SteamAPIError("Steam API is unreachable") from None
    except (ValueError, json.JSONDecodeError):
        raise SteamAPIError("Steam API returned invalid JSON") from None
    if not isinstance(payload, dict):
        raise SteamAPIError("Steam API returned an unexpected response")
    return payload


def resolve_steam_id(api_key: str, value: str) -> str | None:
    raw = value.strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{17}", raw):
        return raw
    match = re.search(r"/profiles/(\d{17})", raw)
    if match:
        return match.group(1)
    vanity = raw
    match = re.search(r"/id/([^/?#]+)", raw)
    if match:
        vanity = match.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", vanity):
        return None
    payload = _api_get("ISteamUser/ResolveVanityURL/v1/", {
        "key": api_key, "vanityurl": vanity,
    })
    response = payload.get("response") or {}
    if response.get("success") != 1:
        return None
    steam_id = str(response.get("steamid") or "")
    return steam_id if re.fullmatch(r"\d{17}", steam_id) else None


def validate_steam_credentials(api_key: str, steam_id_or_url: str) -> tuple[str, str] | None:
    try:
        steam_id = resolve_steam_id(api_key, steam_id_or_url)
        if not steam_id:
            return None
        payload = _api_get("ISteamUser/GetPlayerSummaries/v2/", {
            "key": api_key, "steamids": steam_id,
        })
    except SteamAPIError:
        return None
    players = (payload.get("response") or {}).get("players") or []
    if not players:
        return None
    player = players[0]
    return steam_id, str(player.get("personaname") or steam_id)


def fetch_player_profile(api_key: str, steam_id: str) -> dict:
    payload = _api_get("IPlayerService/GetBadges/v1/", {
        "key": api_key, "steamid": steam_id,
    })
    response = payload.get("response") or {}
    badges = response.get("badges") or []
    return {
        "player_level": int(response.get("player_level") or 0),
        "player_xp": int(response.get("player_xp") or 0),
        "badge_count": len(badges),
    }


def fetch_owned_games(api_key: str, steam_id: str) -> list[dict]:
    payload = _api_get("IPlayerService/GetOwnedGames/v1/", {
        "key": api_key,
        "steamid": steam_id,
        "include_appinfo": 1,
        "include_played_free_games": 1,
        "include_family_licenses": 1,
    })
    games = (payload.get("response") or {}).get("games") or []
    result: list[dict] = []
    for raw in games:
        try:
            appid = int(raw["appid"])
        except (KeyError, TypeError, ValueError):
            continue
        icon = raw.get("img_icon_url")
        result.append({
            "appid": appid,
            "name": raw.get("name") or f"Steam App {appid}",
            "icon_url": STEAM_ICON.format(appid=appid, icon=icon) if icon else None,
            "has_community_visible_stats": bool(raw.get("has_community_visible_stats")),
            "family_shared": bool(raw.get("family_shared")),
            "playtime_forever": int(raw.get("playtime_forever") or 0),
            "playtime_disconnected": int(raw.get("playtime_disconnected") or 0),
            "playtime_2weeks": int(raw.get("playtime_2weeks") or 0),
            "playtime_windows_forever": int(raw.get("playtime_windows_forever") or 0),
            "playtime_mac_forever": int(raw.get("playtime_mac_forever") or 0),
            "playtime_linux_forever": int(raw.get("playtime_linux_forever") or 0),
            "rtime_last_played": int(raw.get("rtime_last_played") or 0) or None,
        })
    return result


def _fetch_game_achievements(api_key: str, steam_id: str, appid: int) -> list[dict] | None:
    """Fetch schema, player unlock state and global rates for one app.

    Returns None when the data could not be fetched (so existing rows are kept).
    """
    try:
        schema_payload = _api_get("ISteamUserStats/GetSchemaForGame/v2/", {
            "key": api_key, "appid": appid, "l": "english",
        })
        game = (schema_payload.get("game") or {})
        schema_achievements = ((game.get("availableGameStats") or {})
                               .get("achievements") or [])
    except SteamAPIError as exc:
        logger.debug("Steam achievements skipped app %s: %s", appid, safe_error(exc))
        return None
    if not schema_achievements:
        return []

    try:
        player_payload = _api_get("ISteamUserStats/GetPlayerAchievements/v1/", {
            "key": api_key, "steamid": steam_id, "appid": appid, "l": "english",
        })
    except SteamAPIError as exc:
        logger.debug("Steam achievements skipped app %s: %s", appid, safe_error(exc))
        return None
    playerstats = player_payload.get("playerstats") or {}
    if not playerstats.get("success", True):
        return None
    player_by_name = {
        a.get("apiname"): a for a in (playerstats.get("achievements") or [])
        if a.get("apiname")
    }

    percentages: dict[str, float] = {}
    try:
        global_payload = _api_get("ISteamUserStats/GetGlobalAchievementPercentagesForApp/v2/", {
            "gameid": appid,
        })
        for item in ((global_payload.get("achievementpercentages") or {})
                     .get("achievements") or []):
            name = item.get("name")
            try:
                percentages[name] = float(item.get("percent"))
            except (TypeError, ValueError):
                pass
    except SteamAPIError:
        pass

    achievements: list[dict] = []
    for item in schema_achievements:
        api_name = item.get("name")
        if not api_name:
            continue
        player = player_by_name.get(api_name) or {}
        achieved = bool(player.get("achieved"))
        unlock = int(player.get("unlocktime") or 0)
        achievements.append({
            "api_name": api_name,
            "name": item.get("displayName") or api_name,
            "description": item.get("description") or "",
            "hidden": bool(item.get("hidden")),
            "icon_url": item.get("icon"),
            "icon_gray_url": item.get("icongray"),
            "achieved": achieved,
            "unlock_time": unlock if achieved and unlock > 0 else None,
            "global_percent": percentages.get(api_name),
        })
    return achievements


def sync_steam_playtime(api_key: str, steam_id: str) -> dict:
    with log_context(job_id=new_job_id("steam-playtime")):
        with _steam_sync_lock:
            conn = db.get_conn()
            sync_id = db_steam.start_steam_sync(conn, "playtime")
            conn.commit()
            logger.info("Steam playtime sync started")
            try:
                games = fetch_owned_games(api_key, steam_id)
                games_updated = 0
                seconds_added = 0
                for game in games:
                    delta = db_steam.update_steam_game(conn, game)
                    games_updated += 1
                    seconds_added += delta
                try:
                    profile = fetch_player_profile(api_key, steam_id)
                except SteamAPIError as exc:
                    logger.warning("Steam profile sync skipped: %s", safe_error(exc))
                else:
                    db_steam.upsert_steam_profile(conn, steam_id, profile)
                db_steam.finish_steam_sync(
                    conn, sync_id, "success",
                    games_updated=games_updated,
                )
                conn.commit()
                logger.info("Steam playtime sync done: %d games, +%ds", games_updated, seconds_added)
                return {
                    "status": "success", "games_updated": games_updated,
                    "seconds_added": seconds_added,
                }
            except Exception as exc:
                conn.rollback()
                error = safe_error(exc)
                try:
                    db_steam.finish_steam_sync(
                        conn, sync_id, "error", error_message=error
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
                logger.error(
                    "Steam playtime sync failed (%s): %s",
                    type(exc).__name__, error,
                )
                return {"status": "error", "error": error}


def sync_steam_achievements(api_key: str, steam_id: str,
                            appids: list[int] | None = None,
                            recent_only: bool = False) -> dict:
    with log_context(job_id=new_job_id("steam-achievements")):
        with _steam_sync_lock:
            conn = db.get_conn()
            sync_id = db_steam.start_steam_sync(conn, "achievements")
            conn.commit()
            try:
                if appids is not None:
                    targets = [int(a) for a in appids]
                elif recent_only:
                    rows = conn.execute("""
                        SELECT appid FROM steam_games
                        WHERE (playtime_2weeks > 0 OR achievements_synced_at IS NULL)
                          AND has_stats != 0 AND total_seconds > 0
                    """).fetchall()
                    targets = [int(r["appid"]) for r in rows]
                else:
                    rows = conn.execute("""
                        SELECT appid FROM steam_games
                        WHERE has_stats != 0 AND total_seconds > 0
                    """).fetchall()
                    targets = [int(r["appid"]) for r in rows]
                logger.info("Steam achievements sync started for %d games", len(targets))

                results: dict[int, list[dict] | None] = {}
                if len(targets) > 1:
                    with ThreadPoolExecutor(max_workers=6) as pool:
                        futures = {
                            pool.submit(_fetch_game_achievements, api_key, steam_id, appid): appid
                            for appid in targets
                        }
                        for future in as_completed(futures):
                            appid = futures[future]
                            try:
                                results[appid] = future.result()
                            except Exception as exc:
                                logger.warning(
                                    "Steam achievements fetch failed for app %d: %s",
                                    appid, safe_error(exc),
                                )
                                results[appid] = None
                else:
                    for appid in targets:
                        results[appid] = _fetch_game_achievements(api_key, steam_id, appid)

                achievements_updated = 0
                games_updated = 0
                skipped = 0
                for appid, achievements in results.items():
                    if achievements is None:
                        skipped += 1
                        continue
                    db_steam.replace_steam_achievements(conn, appid, achievements)
                    games_updated += 1
                    achievements_updated += len(achievements)
                db_steam.finish_steam_sync(
                    conn, sync_id, "success",
                    games_updated=games_updated, achievements_updated=achievements_updated,
                )
                conn.commit()
                if skipped:
                    logger.warning(
                        "Steam achievements sync skipped %d of %d games",
                        skipped, len(targets),
                    )
                logger.info(
                    "Steam achievements sync done: %d games, %d achievements (%d targets, %d skipped)",
                    games_updated, achievements_updated, len(targets), skipped,
                )
                return {
                    "status": "success", "games_updated": games_updated,
                    "achievements_updated": achievements_updated,
                    "games_skipped": skipped,
                }
            except Exception as exc:
                conn.rollback()
                error = safe_error(exc)
                try:
                    db_steam.finish_steam_sync(
                        conn, sync_id, "error", error_message=error
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
                logger.error(
                    "Steam achievements sync failed (%s): %s",
                    type(exc).__name__, error,
                )
                return {"status": "error", "error": error}

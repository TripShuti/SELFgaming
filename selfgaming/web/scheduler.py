from __future__ import annotations

import hashlib
import json
import os
import random
import time
from datetime import datetime, timedelta, timezone
from threading import RLock

from selfgaming import auth, db, notifications
from selfgaming.log import get_logger, safe_error
from selfgaming.sync import sync_steam_achievements, sync_steam_playtime, sync_trophies

SCHEDULE_PATH = auth.get_config_path().parent / "schedule.json"

_schedule_lock = RLock()

logger = get_logger("scheduler")


def _load_schedule() -> dict:
    if SCHEDULE_PATH.exists():
        return json.loads(SCHEDULE_PATH.read_text())
    return {}


def _save_schedule(data: dict) -> None:
    with _schedule_lock:
        existing = _load_schedule()
        existing.update(data)
        # Retire settings from the former interval and minute-only schedules.
        for key in ("trophy_interval_hours", "friends_interval_hours",
                    "last_trophy_sync", "last_friends_sync",
                    "scheduled_minute", "scheduled_date",
                    "steam_sync_interval_minutes"):
            existing.pop(key, None)
        SCHEDULE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = SCHEDULE_PATH.with_suffix(".tmp")
        with temporary.open("w") as handle:
            json.dump(existing, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(SCHEDULE_PATH)
        directory = os.open(SCHEDULE_PATH.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _last_success() -> float | None:
    # Sync log timestamps are UTC, including manual syncs.
    value = db.get_last_sync_time(db.get_conn())
    return value.replace(tzinfo=timezone.utc).timestamp() if value else None


def _evening(day) -> float:
    return datetime.combine(day, datetime.min.time()).replace(
        hour=23, minute=random.randint(0, 59)
    ).timestamp()


def _steam_last_success() -> float | None:
    # Steam sync log timestamps are UTC, including manual syncs.
    row = db.get_conn().execute("""
        SELECT started_at FROM steam_sync_log
        WHERE kind = 'playtime' AND status = 'success'
        ORDER BY started_at DESC LIMIT 1
    """).fetchone()
    if not row or not row["started_at"]:
        return None
    try:
        return datetime.fromisoformat(row["started_at"]).replace(
            tzinfo=timezone.utc
        ).timestamp()
    except ValueError:
        return None


def _steam_credentials_hash(api_key: str, steam_id: str) -> str:
    return hashlib.sha256(f"{api_key}:{steam_id}".encode()).hexdigest()


def _steam_auth_failed(error: str) -> bool:
    # Steam returns 403 (or 401) for an invalid/revoked Web API key.
    return "HTTP 403" in error or "HTTP 401" in error


def _steam_scheduler_tick() -> None:
    cfg = auth.load_config()
    api_key = cfg.get("steam_api_key", "")
    steam_id = cfg.get("steam_id", "")
    if not api_key or not steam_id:
        return
    schedule = _load_schedule()
    if not schedule.get("steam_sync_enabled", True):
        return
    now = time.time()
    local_now = datetime.fromtimestamp(now)
    success = _steam_last_success()
    due = schedule.get("steam_next_sync_at")
    if due is None:
        # Recover even if power failed before a schedule could be saved.
        day = local_now.date() - timedelta(days=1)
        due = _evening(day)
        _save_schedule({"steam_next_sync_at": due})
        logger.info("Next daily Steam sync scheduled for %s",
                    datetime.fromtimestamp(due).isoformat())

    if success is not None and success >= due:
        # A manual sync satisfies a missed run. Skip elapsed days.
        success_local = datetime.fromtimestamp(success)
        day = success_local.date() + timedelta(days=success_local.hour >= 23)
        due = _evening(day)
        _save_schedule({"steam_next_sync_at": due, "steam_retry_at": None,
                        "steam_retry_count": 0, "steam_blocked_credentials": None})
        schedule = _load_schedule()
        logger.info("Next daily Steam sync scheduled for %s (successful sync already covered previous run)",
                    datetime.fromtimestamp(due).isoformat())
    if now < due:
        return
    cred_hash = _steam_credentials_hash(api_key, steam_id)
    if schedule.get("steam_blocked_credentials") == cred_hash:
        return
    if schedule.get("steam_retry_at") and now < schedule["steam_retry_at"]:
        return
    _save_schedule({"steam_last_auto_sync_date": local_now.date().isoformat(),
                    "steam_last_auto_attempt_at": now})
    logger.info("Starting daily auto Steam sync (scheduled %s)",
                datetime.fromtimestamp(due).isoformat())
    auth_failed = False
    try:
        result = sync_steam_playtime(api_key, steam_id)
        if result.get("status") != "success":
            error = str(result.get("error") or "Sync failed")
            auth_failed = _steam_auth_failed(error)
            raise RuntimeError(error)
    except Exception as exc:
        retry_count = schedule.get("steam_retry_count", 0) + 1
        delay = (300, 900, 1800)[min(retry_count - 1, 2)]
        retry_at = time.time() + delay
        blocked = auth_failed or _steam_auth_failed(str(exc))
        _save_schedule({"steam_retry_count": retry_count,
                        "steam_retry_at": retry_at,
                        "steam_last_error_at": time.time(),
                        "steam_blocked_credentials": cred_hash if blocked else None})
        logger.error(
            "Daily auto Steam sync failed (%s): %s; %s",
            type(exc).__name__, safe_error(exc),
            "waiting for updated credentials" if blocked else
            f"retry scheduled for {datetime.fromtimestamp(retry_at).isoformat()}",
        )
        return
    ach = sync_steam_achievements(api_key, steam_id, recent_only=False)
    if ach.get("status") != "success":
        logger.warning(
            "Scheduled Steam achievements sync failed: %s",
            safe_error(ach.get("error") or "unknown error"),
        )
    finished = time.time()
    finished_local = datetime.fromtimestamp(finished)
    next_day = finished_local.date() + timedelta(days=finished_local.hour >= 23)
    _save_schedule({"steam_last_auto_success_at": finished,
                    "steam_next_sync_at": _evening(next_day),
                    "steam_retry_at": None, "steam_retry_count": 0,
                    "steam_blocked_credentials": None})
    logger.info("Daily auto Steam sync done: %d games, +%ds, %d achievements; next run %s",
                result.get("games_updated", 0), result.get("seconds_added", 0),
                ach.get("achievements_updated", 0) if isinstance(ach, dict) else 0,
                datetime.fromtimestamp(_load_schedule()["steam_next_sync_at"]).isoformat())


def _scheduler_tick() -> None:
    notifications.notify_pending()
    _steam_scheduler_tick()
    _psn_scheduler_tick()


def _psn_scheduler_tick() -> None:
    cfg = _load_schedule()
    if not cfg.get("daily_sync_enabled", False):
        return
    npsso = auth.load_config().get("npsso")
    if not npsso:
        return
    now = time.time()
    local_now = datetime.fromtimestamp(now)
    success = _last_success()
    due = cfg.get("next_sync_at")
    if due is None:
        # Recover even if power failed before a schedule could be saved.
        day = local_now.date() - timedelta(days=1)
        due = _evening(day)
        _save_schedule({"next_sync_at": due})
        logger.info("Next daily trophy sync scheduled for %s", datetime.fromtimestamp(due).isoformat())

    if success is not None and success >= due:
        # A manual sync satisfies a missed run. Skip elapsed days.
        success_local = datetime.fromtimestamp(success)
        day = success_local.date() + timedelta(days=success_local.hour >= 23)
        due = _evening(day)
        _save_schedule({"next_sync_at": due, "retry_at": None,
                        "retry_count": 0, "blocked_token": None})
        cfg = _load_schedule()
        logger.info("Next daily trophy sync scheduled for %s (successful sync already covered previous run)",
                    datetime.fromtimestamp(due).isoformat())
    if now < due:
        return
    token_hash = hashlib.sha256(npsso.encode()).hexdigest()
    if cfg.get("blocked_token") == token_hash:
        return
    if cfg.get("retry_at") and now < cfg["retry_at"]:
        return
    _save_schedule({"last_auto_sync_date": local_now.date().isoformat(),
                    "last_auto_attempt_at": now})
    logger.info("Starting daily auto trophy sync (scheduled %s)",
                datetime.fromtimestamp(due).isoformat())
    auth_failed = False
    try:
        result = sync_trophies(npsso)
        if result.get("status") != "success":
            auth_failed = str(result.get("error", "")).startswith("NPSSO is no longer valid")
            raise RuntimeError(result.get("error") or "Sync failed")
    except Exception as exc:
        retry_count = cfg.get("retry_count", 0) + 1
        delay = (300, 900, 1800)[min(retry_count - 1, 2)]
        blocked = auth_failed or isinstance(exc, notifications.AUTH_ERRORS)
        retry_at = time.time() + delay
        _save_schedule({"retry_count": retry_count,
                        "retry_at": retry_at,
                        "blocked_token": token_hash if blocked else None})
        logger.error(
            "Daily auto sync failed (%s): %s; %s",
            type(exc).__name__, safe_error(exc),
            "waiting for updated NPSSO" if blocked else
            f"retry scheduled for {datetime.fromtimestamp(retry_at).isoformat()}",
        )
        return
    finished = time.time()
    finished_local = datetime.fromtimestamp(finished)
    next_day = finished_local.date() + timedelta(days=finished_local.hour >= 23)
    _save_schedule({"last_auto_success_at": finished,
                    "next_sync_at": _evening(next_day),
                    "retry_at": None, "retry_count": 0, "blocked_token": None})
    next_sync = datetime.fromtimestamp(_load_schedule()["next_sync_at"])
    logger.info("Daily auto sync done: +%d trophies, %d games; next run %s",
                result.get("trophies_added", 0), result.get("games_updated", 0),
                next_sync.isoformat())


def _scheduler_loop() -> None:
    logger.info("Scheduler started (checking every 60s; missed runs catch up)")
    while True:
        # Let networking settle after boot before the first attempt.
        time.sleep(60)
        try:
            _scheduler_tick()
        except Exception:
            logger.exception("Scheduler error")

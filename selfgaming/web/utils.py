from __future__ import annotations

import re
from datetime import date, datetime, timezone

from selfgaming import auth, notifications

RARITY_LABELS = {
    "ultra_rare": "Ultra Rare", "very_rare": "Very Rare",
    "rare": "Rare", "common": "Common",
}

RARITY_COLORS = {
    "ultra_rare": "plat", "very_rare": "gold", "rare": "silver",
}


def fmt_date(d: str | None) -> str:
    if not d:
        return "–"
    return d[8:10] + "/" + d[5:7]


def unix_timestamp(value) -> int:
    """Return a unix timestamp for Steam unix values or PSN ISO dates."""
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def fmt_ts_date(value) -> str:
    ts = unix_timestamp(value)
    if not ts:
        return "–"
    try:
        return datetime.fromtimestamp(ts).strftime("%d/%m")
    except (OverflowError, OSError, ValueError):
        return "–"


def fmt_hms(total_seconds: int) -> str:
    h, rem = divmod(int(total_seconds or 0), 3600)
    m = rem // 60
    if h == 0 and m == 0:
        return "0m"
    if h == 0:
        return f"{m}m"
    return f"{h}h {m}m"


def _parse_play_time(raw: str) -> int | None:
    raw = raw.strip().lower()
    try:
        if "h" in raw and "m" in raw:
            m = re.match(r"(\d+(?:\.\d+)?)\s*h\s*(\d+)\s*m", raw)
            if m:
                return int(float(m.group(1)) * 3600 + int(m.group(2)) * 60)
        elif "h" in raw:
            h = float(raw.replace("h", ""))
            return int(h * 3600)
        elif "m" in raw:
            m = int(raw.replace("m", ""))
            return m * 60
        else:
            h = float(raw)
            return int(h * 3600)
    except (ValueError, AttributeError):
        return None


def _month_label(year: int, month: int) -> str:
    return date(year, month, 1).strftime("%B %Y")


def _prev_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _auth_context() -> dict:
    cfg = auth.load_config()
    health = notifications.load_state()
    last_success = health.get("last_success")
    steam_configured = bool(cfg.get("steam_api_key") and cfg.get("steam_id"))
    return {
        "authenticated": bool(cfg.get("npsso")) and not health.get("invalid", False),
        "auth_invalid": bool(cfg.get("npsso")) and health.get("invalid", False),
        "last_success": datetime.fromtimestamp(last_success).strftime("%Y-%m-%d %H:%M") if last_success else None,
        "online_id": cfg.get("online_id", "unknown") if cfg.get("npsso") else None,
        "account_id": cfg.get("account_id", "") if cfg.get("npsso") else None,
        "steam_configured": steam_configured,
        "steam_id": cfg.get("steam_id") if steam_configured else None,
        "steam_persona_name": cfg.get("steam_persona_name") if steam_configured else None,
    }

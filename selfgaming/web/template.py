from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.templating import Jinja2Templates

from selfgaming.web.utils import fmt_date, fmt_hms, fmt_ts_date, unix_timestamp


def fmt_unix_date(value) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "—"


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["fmt_date"] = fmt_date
templates.env.filters["fmt_unix_date"] = fmt_unix_date
templates.env.filters["fmt_ts_date"] = fmt_ts_date
templates.env.filters["unix_timestamp"] = unix_timestamp
templates.env.filters["fmt_hms"] = fmt_hms

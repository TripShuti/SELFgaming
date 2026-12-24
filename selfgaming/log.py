from __future__ import annotations

import json
import logging
import os
import re
import sys
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Iterator

LOG_FORMAT = "[%(asctime)s] [%(levelname)-5s] [%(name)s]%(log_context)s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_LEVEL_NAMES = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}

_STANDARD_ATTRS = {
    "args", "asctime", "created", "exc_info", "exc_text", "filename",
    "funcName", "levelname", "levelno", "lineno", "message", "module",
    "msecs", "msg", "name", "pathname", "process", "processName",
    "relativeCreated", "stack_info", "thread", "threadName", "taskName",
    "log_context", "request_id", "job_id",
}

_SECRET_PATTERNS = (
    # Authorization: Bearer <token>
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    # Secret query-string / key=value parameters (Steam Web API key, tokens, etc.)
    (re.compile(
        r"(?i)(\b(?:key|api_key|steam_api_key|token|access_token|npsso|cookie|password|secret)=)[^&\s,;]+"
    ), r"\1***"),
    # Telegram bot URLs: https://api.telegram.org/bot123:secret/...
    (re.compile(r"(?i)(/bot)\d+:[A-Za-z0-9_-]+"), r"\1***"),
    # Common JSON-ish secret fields if an exception ever contains them.
    (re.compile(r'(?i)("?(?:npsso|steam_api_key|bot_token|password|secret)"?\s*[:=]\s*"?)[^"&\s,}]+'), r"\1***"),
    # Uppercase env-style assignments: SELFGAMING_API_KEY=..., BOT_TOKEN=...
    (re.compile(r"(?i)(\b[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)=)[^\s,;]+"), r"\1***"),
)

_request_id: ContextVar[str | None] = ContextVar("selfgaming_request_id", default=None)
_job_id: ContextVar[str | None] = ContextVar("selfgaming_job_id", default=None)
_UNSET = object()


def new_request_id() -> str:
    return uuid.uuid4().hex[:12]


def new_job_id(prefix: str = "job") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def get_request_id() -> str | None:
    return _request_id.get()


def get_job_id() -> str | None:
    return _job_id.get()


@contextmanager
def log_context(
    *, request_id: Any = _UNSET, job_id: Any = _UNSET
) -> Iterator[None]:
    """Temporarily bind request/job ids for log correlation."""
    tokens: list[tuple[ContextVar[str | None], Any]] = []
    if request_id is not _UNSET:
        tokens.append((_request_id, _request_id.set(request_id)))
    if job_id is not _UNSET:
        tokens.append((_job_id, _job_id.set(job_id)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def redact(value: Any) -> str:
    """Remove common secret shapes from log output."""
    text = str(value)
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def safe_error(exc: BaseException | str, limit: int = 300) -> str:
    """Return a short, redacted error description safe to log."""
    text = redact(str(exc)).strip().replace("\n", " ")
    if not text:
        text = "no details" if isinstance(exc, str) else type(exc).__name__
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        request_id = getattr(record, "request_id", None) or _request_id.get()
        job_id = getattr(record, "job_id", None) or _job_id.get()
        record.request_id = request_id or "-"
        record.job_id = job_id or "-"
        context = ""
        if record.request_id != "-":
            context += f" [req={record.request_id}]"
        if record.job_id != "-":
            context += f" [job={record.job_id}]"
        record.log_context = context
        return True


class _TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__(LOG_FORMAT)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return datetime.fromtimestamp(record.created).astimezone().isoformat(
            timespec="milliseconds"
        )

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))

    def formatException(self, ei) -> str:
        return redact(super().formatException(ei))


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created).astimezone().isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        if getattr(record, "request_id", "-") != "-":
            payload["request_id"] = record.request_id
        if getattr(record, "job_id", "-") != "-":
            payload["job_id"] = record.job_id
        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key.startswith("_"):
                continue
            payload[key] = _json_value(value)
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack_info"] = redact(self.formatStack(record.stack_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return redact(value) if isinstance(value, str) else value
    if isinstance(value, (list, tuple, set)):
        return [_json_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    return redact(value)


def _level_from(value: int | str | None) -> int:
    if isinstance(value, int):
        return value
    if not value:
        value = os.environ.get("SELFGAMING_LOG_LEVEL", "INFO")
    text = str(value).strip().upper()
    if text.isdigit():
        return int(text)
    if text in _LEVEL_NAMES:
        return _LEVEL_NAMES[text]
    return logging.INFO


def _format_from(value: str | None) -> str:
    if not value:
        value = os.environ.get("SELFGAMING_LOG_FORMAT", "text")
    return str(value).strip().lower()


def _make_handler(level: int, fmt: str, stream=None) -> logging.Handler:
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setLevel(level)
    handler.addFilter(_ContextFilter())
    if _format_from(fmt) == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(_TextFormatter())
    return handler


def _install_handler(logger: logging.Logger, handler: logging.Handler,
                     *, logger_level: int) -> None:
    """Install our handler on a logger, replacing only handlers we created."""
    for existing in list(logger.handlers):
        if getattr(existing, "_selfgaming_handler", False):
            logger.removeHandler(existing)
            existing.close()
    handler._selfgaming_handler = True  # type: ignore[attr-defined]
    logger.addHandler(handler)
    logger.setLevel(logger_level)
    logger.propagate = False


def setup_logging(
    level: int | str | None = None,
    fmt: str | None = None,
    *,
    stream=None,
    force: bool = False,
) -> logging.Logger:
    """Configure unified logging for the app, uvicorn and third-party warnings."""
    configured_level = _level_from(level)
    configured_fmt = _format_from(fmt)

    root = logging.getLogger()
    # Keep importing libraries quiet unless application code enables debug.
    root.setLevel(max(logging.WARNING, configured_level))
    # Only touch our own handler; pytest/caplog and embedding apps may have theirs.
    if force or not any(getattr(h, "_selfgaming_handler", False)
                        for h in root.handlers):
        handler = _make_handler(configured_level, configured_fmt, stream)
        _install_handler(root, handler, logger_level=root.level)
    else:
        for existing in root.handlers:
            if getattr(existing, "_selfgaming_handler", False):
                existing.setLevel(configured_level)
                existing.setFormatter(
                    _JsonFormatter() if configured_fmt == "json" else _TextFormatter()
                )
                if stream is not None:
                    existing.setStream(stream)

    app_logger = logging.getLogger("selfgaming")
    app_logger.setLevel(configured_level)
    app_logger.propagate = True
    for existing in list(app_logger.handlers):
        if getattr(existing, "_selfgaming_handler", False):
            app_logger.removeHandler(existing)
            existing.close()

    # Uvicorn normally installs its own handlers; route it through our root
    # handler so stdout and stderr lines share one format and one destination.
    for name, logger_level in (
        ("uvicorn", logging.INFO),
        ("uvicorn.error", logging.INFO),
        ("uvicorn.access", logging.INFO),
    ):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(logger_level)

    return app_logger


def setup_logger(name: str = "selfgaming", level: int = logging.INFO) -> logging.Logger:
    """Backward-compatible helper: configure logging and return a logger."""
    setup_logging(level=level)
    logger = logging.getLogger(name)
    if name != "selfgaming":
        logger.setLevel(_level_from(level))
        logger.propagate = True
    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"selfgaming.{name}")

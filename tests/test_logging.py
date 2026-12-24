from __future__ import annotations

import io
import json

from selfgaming.log import (
    get_logger,
    log_context,
    new_job_id,
    redact,
    setup_logging,
)


def test_redact_hides_common_secret_shapes() -> None:
    text = redact(
        "GET https://api.steampowered.com/x?key=SECRET1&foo=bar "
        "Authorization: Bearer SECRET2 "
        "https://api.telegram.org/bot123:SECRET3/sendMessage "
        "SELFGAMING_API_KEY=SECRET4 npsso=SECRET5"
    )
    for secret in ("SECRET1", "SECRET2", "SECRET3", "SECRET4", "SECRET5"):
        assert secret not in text
    assert "foo=bar" in text


def test_text_logging_includes_context_and_redacts() -> None:
    stream = io.StringIO()
    setup_logging(level="DEBUG", fmt="text", stream=stream, force=True)
    logger = get_logger("test")
    with log_context(request_id="req123"):
        with log_context(job_id=new_job_id("sync")):
            logger.info("value key=SECRET")
    output = stream.getvalue()
    assert "[req=req123]" in output
    assert "[job=sync-" in output
    assert "value key=***" in output
    assert "SECRET" not in output


def test_json_logging_is_structured_and_redacted() -> None:
    stream = io.StringIO()
    setup_logging(level="INFO", fmt="json", stream=stream, force=True)
    with log_context(request_id="req456"):
        get_logger("test").info("hello", extra={"event": "sync.done", "count": 2})
    payload = json.loads(stream.getvalue().strip())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "selfgaming.test"
    assert payload["message"] == "hello"
    assert payload["request_id"] == "req456"
    assert payload["event"] == "sync.done"
    assert payload["count"] == 2
    assert "timestamp" in payload


def test_setup_logging_respects_env(monkeypatch) -> None:
    monkeypatch.setenv("SELFGAMING_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("SELFGAMING_LOG_FORMAT", "json")
    stream = io.StringIO()
    setup_logging(stream=stream, force=True)
    logger = get_logger("test")
    logger.info("hidden")
    logger.warning("shown")
    lines = stream.getvalue().strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["message"] == "shown"

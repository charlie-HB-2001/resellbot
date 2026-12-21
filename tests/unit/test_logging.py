import json
import logging

import pytest

from app.config import Settings
from app.domain.sanitizing import MAX_LENGTH, sanitize
from app.infrastructure.logging import JsonFormatter, configure_logging

TOKEN = "123456789:" + "token-ficticio-de-pruebas-0123456789"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"POST https://api.telegram.org/bot{TOKEN}/sendMessage", TOKEN),
        ("https://api.example/v1?api_key=abc123", "abc123"),
        ("Authorization: Bearer abc.def", "abc.def"),
        ("password=hunter2", "hunter2"),
        ("https://user:clave@host.example/x", "clave"),
        ("escribe a persona@example.com", "persona@example.com"),
        ("tarjeta 4111 1111 1111 1111", "1111"),
        ("ES91 2100 0418 4502 0005 1332", "2100"),
        ("llama al +34 600 000 000", "600"),
    ],
)
def test_sensitive_data_is_removed(text: str, secret: str) -> None:
    assert secret not in sanitize(text)


def test_useful_text_is_kept() -> None:
    text = "demo: 12 observaciones importadas, 0 rechazadas; próxima 21/12/2026 10:30 UTC"
    assert sanitize(text) == text
    assert sanitize("fecha 2026-12-21T10:30:00+00:00") == "fecha 2026-12-21T10:30:00+00:00"
    assert len(sanitize("a" * 2000)) == MAX_LENGTH


def test_log_line_has_the_required_fields() -> None:
    record = logging.LogRecord("app.x", logging.WARNING, "f.py", 1, "Fallo %s", (TOKEN,), None)
    record.task_id, record.source, record.duration_ms = "send_alerts", "demo", 12
    record.result, record.error = "failed", f"token={TOKEN}"
    event = json.loads(JsonFormatter().format(record))
    assert event["time"].endswith("+00:00")
    assert (event["level"], event["module"]) == ("WARNING", "app.x")
    assert (event["task_id"], event["source"], event["duration_ms"]) == ("send_alerts", "demo", 12)
    assert event["result"] == "failed"
    assert TOKEN not in json.dumps(event)


def test_exception_trace_has_no_values() -> None:
    try:
        raise RuntimeError("password=hunter2")
    except RuntimeError as exc:
        record = logging.LogRecord(
            "app", logging.ERROR, "f.py", 1, "x", (), (type(exc), exc, exc.__traceback__)
        )
    text = JsonFormatter().format(record)
    assert "hunter2" not in text and "RuntimeError" in text and "test_logging.py" in text


def test_configuring_twice_does_not_duplicate_lines() -> None:
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        configure_logging(Settings())
        configure_logging(Settings())
        added = [h for h in root.handlers if h not in before]
        assert len([h for h in root.handlers if isinstance(h.formatter, JsonFormatter)]) == 1
        assert len(added) <= 1
    finally:
        root.handlers[:] = before
        root.setLevel(level)

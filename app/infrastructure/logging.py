"""Logs estructurados: una línea JSON por evento, sin datos sensibles.

Campos: ``time`` (UTC), ``level``, ``module``, ``message`` y, si existen, ``task_id``,
``source``, ``duration_ms``, ``result``, ``error`` y ``error_kind``.
"""

from __future__ import annotations

import json
import logging
import traceback
from datetime import UTC, datetime
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.domain.sanitizing import sanitize

FIELDS = ("task_id", "source", "duration_ms", "result", "error", "error_kind")
STACK_FRAMES = 5


class JsonFormatter(logging.Formatter):
    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = secrets

    def format(self, record: logging.LogRecord) -> str:
        event: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "module": record.name,
            "message": sanitize(record.getMessage(), self._secrets),
        }
        for name in FIELDS:
            value = getattr(record, name, None)
            if value is not None:
                event[name] = value if isinstance(value, int) else sanitize(value, self._secrets)
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            event["error"] = sanitize(f"{type(exc).__name__}: {exc}", self._secrets)
            # Solo dónde ocurrió: el código y las variables podrían contener datos.
            frames = traceback.extract_tb(exc.__traceback__)[-STACK_FRAMES:]
            event["trace"] = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames]
        return json.dumps(event, ensure_ascii=False)


def configure_logging(settings: Settings) -> None:
    """Configura el log de todo el proceso. Llamarla otra vez no duplica líneas."""
    secrets = tuple(
        value.get_secret_value()
        for _, value in settings
        if isinstance(value, SecretStr) and value.get_secret_value()
    )
    root = logging.getLogger()
    handler = next((h for h in root.handlers if isinstance(h.formatter, JsonFormatter)), None)
    if handler is None:
        handler = logging.StreamHandler()
        root.addHandler(handler)
    handler.setFormatter(JsonFormatter(secrets))
    root.setLevel(settings.log_level)
    # Con nivel INFO escriben detalles internos, o la URL con el token.
    for name in ("httpx", "httpcore", "apscheduler", "watchdog"):
        logging.getLogger(name).setLevel(logging.WARNING)

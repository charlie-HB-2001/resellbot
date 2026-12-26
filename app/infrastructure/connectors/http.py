"""Peticiones HTTP de los conectores, con los errores traducidos y sin credenciales."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx

from app.domain.errors import ErrorKind
from app.infrastructure.connectors.base import ConnectorError, RateLimitError

DEFAULT_RETRY_AFTER = timedelta(hours=1)


def _retry_after(response: httpx.Response, default: timedelta) -> timedelta:
    value = response.headers.get("Retry-After", "")
    if value.isascii() and value.isdigit():
        return timedelta(seconds=min(int(value), 7 * 24 * 3600))
    return default


def request(
    client: httpx.Client,
    name: str,
    method: str,
    url: str,
    *,
    retry_after: timedelta = DEFAULT_RETRY_AFTER,
    **kwargs: Any,
) -> httpx.Response:
    """Hace la petición. ``name`` es la fuente que verá el usuario si falla.

    ``retry_after`` es la espera tras un HTTP 429 que no diga cuánto esperar.
    """
    try:
        response = client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        # "from None": la excepción original puede incluir credenciales.
        raise ConnectorError(f"{name} no responde ({type(exc).__name__})") from None
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        wait = _retry_after(response, retry_after)
        raise RateLimitError(f"{name} pide esperar (HTTP 429)", retry_after=wait)
    return response


def read_json(name: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise ConnectorError(f"Respuesta de {name} ilegible", kind=ErrorKind.INVALID_DATA) from None

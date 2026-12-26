"""Cliente mínimo de la Bot API: enviar mensajes y leer los recibidos.

Solo admite los métodos de ``ALLOWED_METHODS`` y botones que abren una página. El
token forma parte de la URL, así que se evita que aparezca en logs y en errores.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import httpx

from app.application.notifications import LinkButton, NotificationError
from app.config import Settings
from app.domain.errors import ErrorKind

API_URL = "https://api.telegram.org"
ALLOWED_METHODS = frozenset({"sendMessage", "getUpdates", "getMe"})
TIMEOUT_SECONDS = 10.0
POLL_SECONDS = 20

# httpx registra la URL completa (con el token) en nivel INFO.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


# 401 y 404: token no válido; 403: el chat bloqueó al bot o lo expulsó.
_KIND_BY_STATUS = {
    401: ErrorKind.PERMISSION,
    403: ErrorKind.PERMISSION,
    404: ErrorKind.PERMISSION,
    429: ErrorKind.RATE_LIMIT,
}


def _rejected(what: str, status: int) -> NotificationError:
    return NotificationError(
        f"Telegram rechazó {what} (HTTP {status})", kind=_KIND_BY_STATUS.get(status)
    )


class TelegramClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None) -> None:
        self._base = f"{API_URL}/bot{token}"
        self._transport = transport

    def _call(
        self, method: str, payload: dict[str, Any], timeout: float = TIMEOUT_SECONDS
    ) -> httpx.Response:
        if method not in ALLOWED_METHODS:
            raise ValueError(f"Método de Telegram no permitido: {method}")
        try:
            with httpx.Client(timeout=timeout, transport=self._transport) as client:
                return client.post(f"{self._base}/{method}", json=payload)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # "from None": la excepción original puede incluir la URL con el token.
            raise NotificationError(
                f"Telegram no responde ({type(exc).__name__})", kind=ErrorKind.CONNECTION
            ) from None

    def bot_name(self) -> str:
        """Nombre del bot: sirve para comprobar que el token vale."""
        response = self._call("getMe", {})
        if response.status_code != httpx.codes.OK:
            raise _rejected("el token", response.status_code)
        try:
            return str(response.json()["result"]["username"])
        except (ValueError, KeyError, TypeError):
            raise NotificationError("Respuesta de Telegram ilegible") from None

    def send_message(self, chat_id: str, text: str, buttons: Sequence[LinkButton] = ()) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if buttons:
            keyboard = [[{"text": b.label, "url": b.url} for b in buttons]]
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        response = self._call("sendMessage", payload)
        if buttons and response.status_code == httpx.codes.BAD_REQUEST:
            # Un enlace que Telegram no admite no debe impedir el aviso.
            payload.pop("reply_markup")
            response = self._call("sendMessage", payload)
        if response.status_code != httpx.codes.OK:
            raise _rejected("el mensaje", response.status_code)

    def get_updates(self, offset: int | None, wait_seconds: int = POLL_SECONDS) -> list[dict]:
        """Mensajes nuevos; espera hasta ``wait_seconds`` a que llegue alguno."""
        payload: dict[str, Any] = {"timeout": wait_seconds, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        response = self._call("getUpdates", payload, timeout=wait_seconds + TIMEOUT_SECONDS)
        if response.status_code != httpx.codes.OK:
            raise _rejected("la consulta", response.status_code)
        try:
            updates = response.json()["result"]
        except (ValueError, KeyError, TypeError):
            raise NotificationError("Respuesta de Telegram ilegible") from None
        return [u for u in updates if isinstance(u, dict) and isinstance(u.get("update_id"), int)]


class TelegramNotifier:
    """Envía los avisos al chat configurado."""

    def __init__(
        self, token: str, chat_id: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._client = TelegramClient(token, transport)
        self._chat_id = chat_id

    def send(self, text: str, buttons: Sequence[LinkButton] = ()) -> None:
        self._client.send_message(self._chat_id, text, buttons)


def build_client(settings: Settings) -> TelegramClient | None:
    """Cliente para leer comandos o ``None`` si Telegram está desactivado."""
    if settings.telegram_bot_token is None:
        return None
    return TelegramClient(settings.telegram_bot_token.get_secret_value())


def build_channel(settings: Settings) -> TelegramNotifier | None:
    """Para publicar en el canal elegido, o ``None`` si no hay bot o canal."""
    if settings.telegram_bot_token is None or settings.telegram_channel_id is None:
        return None
    return TelegramNotifier(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_channel_id
    )


def build_notifier(settings: Settings) -> TelegramNotifier | None:
    """Notificador configurado o ``None`` si Telegram está desactivado."""
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        return None
    return TelegramNotifier(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id
    )

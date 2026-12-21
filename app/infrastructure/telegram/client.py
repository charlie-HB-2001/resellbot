"""Cliente mínimo de la Bot API: solo ``sendMessage``.

No recibe órdenes ni añade botones. El token forma parte de la URL, así que se
evita que aparezca en logs y en mensajes de error.
"""

from __future__ import annotations

import logging

import httpx

from app.application.alerts import NotificationError
from app.config import Settings

API_URL = "https://api.telegram.org"
TIMEOUT_SECONDS = 10.0

# httpx registra la URL completa (con el token) en nivel INFO.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class TelegramNotifier:
    def __init__(
        self, token: str, chat_id: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._url = f"{API_URL}/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._transport = transport

    def send(self, text: str) -> None:
        try:
            with httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as client:
                response = client.post(self._url, json={"chat_id": self._chat_id, "text": text})
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # "from None": la excepción original puede incluir la URL con el token.
            raise NotificationError(f"Telegram no responde ({type(exc).__name__})") from None
        if response.status_code != httpx.codes.OK:
            raise NotificationError(f"Telegram rechazó el mensaje (HTTP {response.status_code})")


def build_notifier(settings: Settings) -> TelegramNotifier | None:
    """Notificador configurado o ``None`` si Telegram está desactivado."""
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        return None
    return TelegramNotifier(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id
    )

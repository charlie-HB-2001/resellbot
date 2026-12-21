import json
import logging

import httpx
import pytest

from app.application.alerts import NotificationError
from app.config import Settings
from app.infrastructure.telegram.client import TelegramNotifier, build_notifier

TOKEN = "123:token-ficticio"


def test_sends_plain_text_only(caplog: pytest.LogCaptureFixture) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    with caplog.at_level(logging.INFO):
        TelegramNotifier(TOKEN, "42", httpx.MockTransport(handler)).send("Hola")
    assert requests[0].url.path.endswith("/sendMessage")
    assert json.loads(requests[0].content) == {"chat_id": "42", "text": "Hola"}
    assert TOKEN not in caplog.text


def _timeout(_request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectTimeout(f"fallo en https://api.telegram.org/bot{TOKEN}/")


@pytest.mark.parametrize("handler", [_timeout, lambda _r: httpx.Response(401)])
def test_errors_never_reveal_the_token(handler) -> None:
    with pytest.raises(NotificationError) as info:
        TelegramNotifier(TOKEN, "42", httpx.MockTransport(handler)).send("Hola")
    assert TOKEN not in str(info.value)
    assert info.value.__suppress_context__ or info.value.__context__ is None


def test_disabled_without_configuration() -> None:
    assert build_notifier(Settings()) is None
    enabled = Settings(telegram_bot_token=TOKEN, telegram_chat_id="42")
    assert isinstance(build_notifier(enabled), TelegramNotifier)

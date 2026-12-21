import json
import logging

import httpx
import pytest

from app.application.notifications import LinkButton, NotificationError
from app.config import Settings
from app.infrastructure.telegram.client import TelegramClient, TelegramNotifier, build_notifier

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


def test_buttons_only_open_links_and_never_block_the_message() -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(400 if "reply_markup" in bodies[-1] else 200)

    button = LinkButton("Ver ficha", "https://panel.example/?producto=1")
    TelegramNotifier(TOKEN, "42", httpx.MockTransport(handler)).send("Hola", [button])
    assert bodies[0]["reply_markup"]["inline_keyboard"] == [
        [{"text": "Ver ficha", "url": "https://panel.example/?producto=1"}]
    ]
    assert bodies[1] == {"chat_id": "42", "text": "Hola"}


def test_only_two_api_methods_are_possible() -> None:
    client = TelegramClient(TOKEN, httpx.MockTransport(lambda _r: httpx.Response(200)))
    with pytest.raises(ValueError, match="no permitido"):
        client._call("sendInvoice", {})


def test_unreadable_updates_are_an_error() -> None:
    client = TelegramClient(TOKEN, httpx.MockTransport(lambda _r: httpx.Response(200, text="x")))
    with pytest.raises(NotificationError):
        client.get_updates(None)

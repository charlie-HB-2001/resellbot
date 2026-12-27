"""La calculadora del bot abierta a cualquiera."""

from datetime import UTC, datetime, timedelta

import pytest

from app.application.public_bot import (
    HELP,
    PRIVACY,
    RateLimiter,
    public_reply,
    read_numbers,
)
from app.domain.analysis_config import AnalysisConfig

CONFIG = AnalysisConfig()
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("120 180", (12_000, 18_000, 0)),
        (" 120€  180,50 €  6 ", (12_000, 18_050, 600)),
        ("0 50", (0, 5_000, 0)),
        ("120", None),
        ("120 0", None),
        ("-1 50", None),
        ("120 180 6 7", None),
        ("nan 50", None),
        ("1e999 50", None),
        ("1.200 1500", None),  # mil doscientos o uno con dos: no se adivina
        ("hola que tal", None),
        ("", None),
    ],
)
def test_numbers_are_read_or_refused(text: str, numbers: tuple[int, int, int] | None) -> None:
    assert read_numbers(text) == numbers


def test_reply_has_every_platform_from_best_to_worst() -> None:
    lines = public_reply("120 180 6", CONFIG).splitlines()
    # 180 - comisión - 6 de envío - 3 % de reserva - 120
    assert lines[2:5] == [
        "Vinted: quedan 48,60 € (paga como máximo 168,60 €)",
        "StockX: quedan 27,00 € (paga como máximo 147,00 €)",
        "GOAT (alias): quedan 18,80 € (paga como máximo 138,80 €)",
    ]
    assert "Puedes perder dinero" in lines[-1]


def test_losses_and_impossible_sales_are_said_plainly() -> None:
    text = public_reply("30 8", CONFIG)
    assert "StockX: pierdes" in text and "no compensa ni gratis" in text
    assert "StockX cobra un mínimo" in text


def test_privacy_and_help() -> None:
    assert public_reply("/privacidad", CONFIG) == PRIVACY
    assert public_reply("/start canal", CONFIG) == HELP
    assert public_reply("", CONFIG) == HELP


def test_each_chat_and_the_total_are_limited() -> None:
    limiter = RateLimiter(per_chat=2, total=3)
    assert [limiter.allow("a", NOW) for _ in range(3)] == [True, True, False]
    assert [limiter.allow(chat, NOW) for chat in ("b", "c")] == [True, False]
    assert limiter.allow("a", NOW + timedelta(minutes=1))

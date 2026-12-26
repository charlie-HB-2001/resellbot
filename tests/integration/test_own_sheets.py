from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from app.application.attention import attention_items
from app.application.errors import ApplicationError, ConflictError, RuleViolation
from app.application.notifications import NotificationError
from app.application.own_sheets import (
    Record,
    SheetNumbers,
    SheetTexts,
    create_sheet,
    default_low_sale,
    delete_sheet,
    list_sheets,
    outcome,
    publish_result,
    publish_sheet,
    record,
    record_message,
    review_message,
    review_sheet,
    sheet_message,
)
from app.config import Settings, get_settings
from app.infrastructure.telegram.client import build_channel

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
MADRID = ZoneInfo("Europe/Madrid")
NUMBERS = SheetNumbers(9_000, 0, 13_000, 11_000, 1_200, 600, 0)
TEXTS = SheetTexts(
    model="Modelo Uno",
    sku="AB1234-100",
    sizes="EU 42, EU 43",
    shop="Tienda",
    shop_url="https://tienda.example/par",
    marketplace="StockX",
    risk="Se venden muchos pares",
    exit_plan="Devolverla a la tienda.",
    return_by_at=datetime(2027, 1, 20, 22, 59, tzinfo=UTC),
)


def test_count_matches_the_hand_made_example() -> None:
    result = outcome(NUMBERS)
    # 130 - 15,60 - 6 - 90 y 110 - 13,20 - 6 - 90
    assert (result.profit_minor, result.low_profit_minor) == (1_840, 80)
    assert result.limit_minor == 9_080
    with_costs = outcome(replace(NUMBERS, inbound_minor=80, reserve_basis_points=0))
    assert (with_costs.low_profit_minor, with_costs.limit_minor) == (0, 9_000)
    assert default_low_sale(13_000) == 11_700


def test_message_has_the_whole_answer(session: Session) -> None:
    sheet = create_sheet(session, TEXTS, NUMBERS, NOW)
    message = sheet_message(sheet, MADRID)
    for expected in (
        "👟 Modelo Uno · AB1234-100",
        "Tallas que compensan: EU 42, EU 43",
        "Tienda: Tienda, 90,00 € (visto el 26/12 a las 13:00)",
        "Paga como máximo: 90,80 €",
        "a 130,00 €: te quedan unos 18,40 €",
        "a 110,00 €: 0,80 €",
        "Si no se vende: Devolverla a la tienda. Devolución hasta el 20/01/2027.",
        "Es una estimación. Puedes perder dinero.",
    ):
        assert expected in message
    assert "Publicidad" not in message
    paid = create_sheet(session, replace(TEXTS, is_affiliate=True), NUMBERS, NOW)
    assert "Publicidad: si compras desde este enlace" in sheet_message(paid, MADRID)


@pytest.mark.parametrize(
    ("texts", "numbers"),
    [
        (TEXTS, replace(NUMBERS, shop_minor=9_081)),  # un céntimo más que el máximo
        (TEXTS, replace(NUMBERS, low_sale_minor=13_001)),
        (TEXTS, replace(NUMBERS, shop_minor=0)),
        (replace(TEXTS, model=" "), NUMBERS),
        (replace(TEXTS, risk=""), NUMBERS),
        (replace(TEXTS, sku="x" * 61), NUMBERS),
        (replace(TEXTS, shop_url="javascript:alert(1)"), NUMBERS),
        (replace(TEXTS, return_by_at=NOW - timedelta(days=1)), NUMBERS),
    ],
)
def test_wrong_sheets_are_not_saved(
    session: Session, texts: SheetTexts, numbers: SheetNumbers
) -> None:
    with pytest.raises(ApplicationError):
        create_sheet(session, texts, numbers, NOW)
    assert list_sheets(session) == []


def test_after_a_day_a_sheet_stays_in_the_record(session: Session) -> None:
    first = create_sheet(session, TEXTS, NUMBERS, NOW)
    second = create_sheet(session, TEXTS, NUMBERS, NOW + timedelta(hours=1))
    assert [s.id for s in list_sheets(session)] == [second.id, first.id]
    with pytest.raises(ConflictError):
        delete_sheet(session, first.id, NOW + timedelta(hours=24))
    delete_sheet(session, second.id, NOW + timedelta(hours=24))
    assert [s.id for s in list_sheets(session)] == [first.id]
    with pytest.raises(RuleViolation):
        outcome(replace(NUMBERS, low_sale_minor=0))


def test_review_waits_thirty_days_and_counts_misses(session: Session) -> None:
    hit = create_sheet(session, TEXTS, NUMBERS, NOW)
    miss = create_sheet(session, replace(TEXTS, model="Modelo Dos"), NUMBERS, NOW)
    create_sheet(session, TEXTS, NUMBERS, NOW)
    later = NOW + timedelta(days=30)
    create_sheet(session, replace(TEXTS, return_by_at=None), NUMBERS, later)
    with pytest.raises(ConflictError):
        review_sheet(session, hit.id, 13_000, "Pronto", later - timedelta(seconds=1))
    (item,) = attention_items(session, get_settings(), later)
    assert item.page == "Fichas" and item.text.endswith("falta revisar: 3")

    review_sheet(session, hit.id, 12_000, "Se mantiene", later)
    # Ni gana ni pierde: 109,09 - 13,09 - 6 = 90. Sin dinero de más no es un acierto.
    review_sheet(session, miss.id, 10_909, "Ha bajado", later)
    sheets = list_sheets(session)
    totals = record(sheets, later)
    assert totals == Record(hits=1, reviewed=2, due=1, waiting=1)

    message = review_message(hit, totals, MADRID)
    # 120 - 14,40 - 6 - 90
    assert "Estimé que quedarían 18,40 €. Hoy quedarían 9,60 €." in message
    assert "Resultado: ACIERTO. Motivo: Se mantiene" in message
    assert "Aciertos hasta hoy: 1 de 2." in message
    whole = record_message(sheets, later, MADRID)
    assert "Aciertos: 1 de 2 revisadas" in whole and "Pendientes de revisar: 1." in whole
    assert "FALLO · Modelo Dos (26/12/2026): estimé 18,40 €, quedarían 0,00 €" in whole


def test_a_review_can_only_be_corrected_for_a_day(session: Session) -> None:
    sheet = create_sheet(session, TEXTS, NUMBERS, NOW)
    later = NOW + timedelta(days=31)
    for price, note in ((0, "Motivo"), (12_000, " ")):
        with pytest.raises(RuleViolation):
            review_sheet(session, sheet.id, price, note, later)
    review_sheet(session, sheet.id, 1_200, "Mal escrito", later)
    review_sheet(session, sheet.id, 12_000, "Bien", later + timedelta(hours=23))
    assert sheet.review_sale_minor == 12_000
    with pytest.raises(ConflictError):
        review_sheet(session, sheet.id, 20_000, "Tarde", later + timedelta(hours=24))


def test_record_fits_in_one_telegram_message(session: Session) -> None:
    long = replace(TEXTS, model="x" * 120)
    later = NOW + timedelta(days=30)
    for _ in range(25):
        review_sheet(session, create_sheet(session, long, NUMBERS, NOW).id, 12_000, "Bien", later)
    message = record_message(list_sheets(session), later, MADRID)
    assert "Y otras 5 más antiguas" in message
    assert len(message) < 4_096


class FakeChannel:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fails = False

    def send(self, text: str, buttons: object = ()) -> None:
        if self.fails:
            raise NotificationError("Telegram rechazó el mensaje (HTTP 403)")
        self.sent.append(text)


def test_a_sheet_and_its_result_are_published_once(session: Session) -> None:
    channel = FakeChannel()
    sheet = create_sheet(session, TEXTS, NUMBERS, NOW)
    with pytest.raises(ConflictError):
        publish_result(session, channel, sheet.id, MADRID, NOW)
    publish_sheet(session, channel, sheet.id, MADRID, NOW)
    with pytest.raises(ConflictError):
        publish_sheet(session, channel, sheet.id, MADRID, NOW)
    with pytest.raises(ConflictError):  # lo publicado ya no se puede quitar del historial
        delete_sheet(session, sheet.id, NOW)
    later = NOW + timedelta(days=30)
    review_sheet(session, sheet.id, 5_000, "Ha bajado", later)
    publish_result(session, channel, sheet.id, MADRID, later)
    with pytest.raises(ConflictError):  # ni cambiar el resultado
        review_sheet(session, sheet.id, 20_000, "Mejor", later)
    first, second = channel.sent
    assert first == sheet_message(sheet, MADRID)
    assert "Resultado: FALLO. Motivo: Ha bajado" in second


def test_a_failed_publication_can_be_repeated(session: Session) -> None:
    channel = FakeChannel()
    sheet = create_sheet(session, TEXTS, NUMBERS, NOW)
    channel.fails = True
    with pytest.raises(RuleViolation, match="administrador del canal"):
        publish_sheet(session, channel, sheet.id, MADRID, NOW)
    assert sheet.sent_at is None
    channel.fails = False
    publish_sheet(session, channel, sheet.id, MADRID, NOW)
    assert len(channel.sent) == 1 and sheet.sent_at == NOW


def test_an_old_price_is_not_published(session: Session) -> None:
    channel = FakeChannel()
    sheet = create_sheet(session, TEXTS, NUMBERS, NOW)
    with pytest.raises(ConflictError, match="hace más de un día"):
        publish_sheet(session, channel, sheet.id, MADRID, NOW + timedelta(hours=24))
    assert channel.sent == []


@pytest.mark.parametrize("channel", ["@mi_canal", "-1001234567890"])
def test_channel_needs_a_bot(channel: str) -> None:
    assert build_channel(Settings(telegram_channel_id=channel)) is None
    ready = Settings(telegram_bot_token="1:a", telegram_chat_id="1", telegram_channel_id=channel)
    assert build_channel(ready) is not None


@pytest.mark.parametrize("channel", ["mi_canal", "https://t.me/mi_canal", "12345", "@a b"])
def test_wrong_channels_are_rejected(channel: str) -> None:
    with pytest.raises(ValueError, match="El canal se escribe como"):
        Settings(telegram_channel_id=channel)

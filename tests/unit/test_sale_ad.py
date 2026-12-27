"""Cuánto pedir por lo que se vende y el texto del anuncio."""

import pytest

from app.application.calculator import Platform
from app.application.errors import RuleViolation
from app.application.sale_ad import (
    IN_PERSON,
    AdDetails,
    asking_price,
    profit_of_offer,
    write_ad,
)
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition

CONFIG = AnalysisConfig()  # reserva por devoluciones del 3 %
STOCKX = Platform("StockX", "ES", 1_200, 0)
GOAT = Platform("GOAT", "ES", 1_240, 748)


@pytest.mark.parametrize("platform", [STOCKX, GOAT, IN_PERSON])
@pytest.mark.parametrize("cost", [0, 1, 8_999, 20_999])
def test_asking_price_leaves_what_was_wanted(platform: Platform, cost: int) -> None:
    costs = {"cost_minor": cost, "outbound_shipping_minor": 600, "config": CONFIG}
    price = asking_price(platform, wanted_minor=2_500, **costs)
    assert price.asking_minor % 100 == 0
    assert profit_of_offer(platform, price.asking_minor, **costs) >= 2_500
    assert profit_of_offer(platform, price.asking_minor - 100, **costs) < 2_500
    assert profit_of_offer(platform, price.break_even_minor, **costs) >= 0
    assert profit_of_offer(platform, price.break_even_minor - 1, **costs) < 0


def test_no_price_is_enough_if_the_fee_takes_everything() -> None:
    everything = Platform("Cara", "ES", 9_800, 0)
    assert (
        asking_price(
            everything, cost_minor=1, outbound_shipping_minor=0, wanted_minor=0, config=CONFIG
        )
        is None
    )


def test_ad_says_only_what_the_seller_stated() -> None:
    ad = write_ad(AdDetails("Nike", " Nike  Dunk Low ", "EU 42", Condition.NEW))
    assert ad.title == "Nike Dunk Low, talla EU 42, nuevo"
    assert ad.description.splitlines() == [
        "Nike Dunk Low",
        "Talla: EU 42 (US 8.5 de hombre, UK 7.5)",
        "Estado: Nuevo, sin estrenar.",
        "Sin caja original.",
    ]
    for unstated in ("ticket", "auténtic", "Código"):
        assert unstated not in ad.description


def test_used_ad_needs_its_state() -> None:
    details = {"brand": "Marca", "model": "Modelo", "size": "M", "condition": Condition.USED}
    with pytest.raises(RuleViolation, match="cómo está"):
        write_ad(AdDetails(**details, wear="  "))
    ad = write_ad(
        AdDetails(
            **details,
            wear="Dos usos.",
            sku="AB-1",
            has_box=True,
            has_receipt=True,
            extra="Entrego en Madrid",
        )
    )
    assert ad.title == "Marca Modelo, talla M, usado"
    assert ad.description.splitlines() == [
        "Marca Modelo",
        "Talla: M",
        "Estado: Usado. Dos usos.",
        "Con su caja original.",
        "Tengo el ticket de compra.",
        "Código del modelo: AB-1",
        "",
        "Entrego en Madrid",
    ]


def test_unknown_condition_is_not_guessed() -> None:
    with pytest.raises(RuleViolation, match="nuevo o usado"):
        write_ad(AdDetails("Marca", "Modelo", "M", Condition.UNKNOWN))

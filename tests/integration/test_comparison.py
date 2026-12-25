"""Comparación de precios por talla entre plataformas."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application import fees, market_data, products
from app.application.comparison import PriceKind, compare_platforms, unconverted_sizes
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, ObservationType, SourceType
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

NOW = datetime.now(UTC)
SALE, ASK = ObservationType.COMPLETED_SALE, ObservationType.ASK


@pytest.fixture
def shoe(session: Session) -> Product:
    product = products.create_product(session, brand="Nike", name="Dunk Low")
    for size in ("US 10 M", "US 9.5 M"):
        products.create_variant(session, product.id, size=size, sku="DD1391-100")
    session.refresh(product)
    return product


def _add(
    session: Session,
    variant: Variant,
    source: str,
    price: int,
    kind: ObservationType = SALE,
    *,
    age: timedelta = timedelta(days=1),
    condition: Condition = Condition.NEW,
    currency: str = "EUR",
) -> MarketObservation:
    return market_data.add_manual_observation(
        session,
        variant_id=variant.id,
        source=source,
        observed_at=NOW - age,
        price_minor=price,
        observation_type=kind,
        condition=condition,
        currency=currency,
    )


def _compare(session: Session, product: Product, kind=PriceKind.SALES, **options):
    return compare_platforms(session, product, kind, config=AnalysisConfig(), now=NOW, **options)


def _prices(size) -> dict[str, int]:
    return {name: p.price_minor for name, p in size.prices.items()}


def test_each_size_has_one_price_per_platform(session: Session, shoe: Product) -> None:
    ten, nine = shoe.variants
    for price in (10_000, 12_000, 20_000):
        _add(session, ten, "StockX", price)
    _add(session, ten, "GOAT", 13_000)
    _add(session, nine, "Flight Club", 9_000)

    found = _compare(session, shoe)

    assert found.platforms == ("Flight Club", "GOAT", "StockX")
    assert [s.variant.size for s in found.sizes] == ["US 9.5 M", "US 10 M"]  # por número
    assert _prices(found.sizes[1]) == {"StockX": 12_000, "GOAT": 13_000}  # mediana
    assert found.sizes[1].prices["StockX"].samples == 3
    assert found.sizes[1].best() == ("GOAT",)
    assert found.sizes[1].gap_minor() == 1_000
    # Con una sola plataforma no hay ganadora.
    assert found.sizes[0].best() == ()
    assert found.sizes[0].gap_minor() is None


def test_asks_use_the_cheapest_of_the_last_check(session: Session, shoe: Product) -> None:
    ten = shoe.variants[0]
    _add(session, ten, "StockX", 9_000, ASK, age=timedelta(days=5))  # ya no está
    _add(session, ten, "StockX", 11_000, ASK, age=timedelta(hours=3))
    _add(session, ten, "StockX", 10_500, ASK, age=timedelta(hours=4))
    _add(session, ten, "GOAT", 10_800, ObservationType.ACTIVE_LISTING)
    _add(session, ten, "GOAT", 5_000)  # una venta no es un precio pedido

    size = _compare(session, shoe, PriceKind.ASKS).sizes[0]

    assert _prices(size) == {"StockX": 10_500, "GOAT": 10_800}
    assert size.best(lowest=True) == ("StockX",)


def test_bids_use_the_highest(session: Session, shoe: Product) -> None:
    for price in (8_000, 8_500):
        _add(session, shoe.variants[0], "StockX", price, ObservationType.BID)
    assert _prices(_compare(session, shoe, PriceKind.BIDS).sizes[0]) == {"StockX": 8_500}


def test_what_is_not_comparable_is_counted_and_left_out(session: Session, shoe: Product) -> None:
    ten = shoe.variants[0]
    _add(session, ten, "GOAT", 10_000)
    _add(session, ten, "GOAT", 50_000, currency="USD")
    _add(session, ten, "GOAT", 4_000, condition=Condition.USED)
    _add(session, ten, "GOAT", 30_000, age=timedelta(days=61))
    wrong = _add(session, ten, "GOAT", 99_000)
    market_data.discard_observation(session, wrong.id, "Mal anotado")

    found = _compare(session, shoe)

    assert _prices(found.sizes[0]) == {"GOAT": 10_000}
    assert (found.other_currency, found.other_condition, found.older) == (1, 1, 1)
    used = _compare(session, shoe, condition=Condition.USED)
    assert _prices(used.sizes[0]) == {"GOAT": 4_000}


def test_fees_can_change_the_best_platform(session: Session, shoe: Product) -> None:
    ten = shoe.variants[0]
    _add(session, ten, "StockX", 20_000)
    _add(session, ten, "GOAT", 21_000)
    fees.create_fee_schedule(session, marketplace="stockx", region="EU", fee_basis_points=500)
    size = _compare(session, shoe).sizes[0]
    assert size.best() == ("GOAT",)
    # Sin la tarifa de GOAT no se sabe dónde queda más: no se elige ninguna.
    assert _compare(session, shoe).without_fee == ("GOAT",)
    assert size.best(net=True) == ()

    for region, rate in (("EU", 1_000), ("US", 1_500)):  # cuenta la más alta
        fees.create_fee_schedule(
            session, marketplace="GOAT", region=region, fee_basis_points=rate, fixed_fee_minor=500
        )
    size = _compare(session, shoe).sizes[0]
    assert size.amounts(net=True) == {"StockX": 19_000, "GOAT": 17_350}
    assert size.best(net=True) == ("StockX",)
    assert size.gap_minor(net=True) == 1_650


def test_demo_prices_never_win_against_real_ones(session: Session, shoe: Product) -> None:
    ten = shoe.variants[0]
    demo = _add(session, ten, "Inventada", 90_000)
    _add(session, ten, "GOAT", 10_000)
    _add(session, ten, "StockX", 11_000)
    session.get(Source, demo.source_id).source_type = SourceType.DEMO.value
    session.flush()

    size = _compare(session, shoe).sizes[0]

    assert size.prices["Inventada"].is_demo
    assert size.best() == ("StockX",)


def test_the_same_size_in_eu_and_us_shares_a_row(session: Session, shoe: Product) -> None:
    us = next(v for v in shoe.variants if v.size == "US 10 M")
    eu = products.create_variant(session, shoe.id, size="EU 44", sku="DD1391-100")
    session.refresh(shoe)
    _add(session, us, "GOAT", 10_000)
    _add(session, eu, "GOAT", 10_000)  # la misma venta, guardada para las dos variantes
    _add(session, eu, "StockX", 11_000)

    found = _compare(session, shoe)

    assert len(found.sizes) == 1
    size = found.sizes[0]
    assert (size.variant, size.same_size) == (us, (eu,))
    assert _prices(size) == {"GOAT": 10_000, "StockX": 11_000}
    assert size.prices["GOAT"].samples == 1
    assert not unconverted_sizes(shoe, [size.variant, eu])


def test_doubtful_sizes_stay_apart(session: Session, shoe: Product) -> None:
    us = next(v for v in shoe.variants if v.size == "US 10 M")
    odd = products.create_variant(session, shoe.id, size="EU 44 2/3", sku="DD1391-100")
    other = products.create_variant(session, shoe.id, size="EU 44", sku="OTRO-SKU")
    session.refresh(shoe)
    for variant in (us, odd, other):
        _add(session, variant, "GOAT", 10_000)
    found = _compare(session, shoe)
    assert len(found.sizes) == 3
    assert unconverted_sizes(shoe, [s.variant for s in found.sizes])


def test_stockx_and_goat_go_first_and_the_rest_are_a_backup(
    session: Session, shoe: Product
) -> None:
    ten, nine = shoe.variants
    for price in (10_000, 12_000):
        _add(session, ten, "StockX", price)
    _add(session, ten, "GOAT", 14_000)
    _add(session, ten, "Flight Club", 30_000)
    _add(session, nine, "Flight Club", 20_000)
    by_size = {s.variant: s.reference for s in _compare(session, shoe).sizes}
    assert by_size[ten].price_minor == 12_000  # mediana de las tres ventas de las dos
    assert (by_size[ten].platforms, by_size[ten].is_preferred) == (("GOAT", "StockX"), True)
    assert by_size[nine].price_minor == 20_000
    assert (by_size[nine].platforms, by_size[nine].is_preferred) == (("Flight Club",), False)

    _add(session, ten, "StockX", 16_000, ASK)
    _add(session, ten, "GOAT", 15_000, ASK)
    _add(session, ten, "Flight Club", 9_000, ASK)
    ask = _compare(session, shoe, PriceKind.ASKS).sizes[0].reference
    assert (ask.price_minor, ask.platforms) == (15_000, ("GOAT",))


def test_demo_is_the_last_reference(session: Session, shoe: Product) -> None:
    ten, nine = shoe.variants
    demo = _add(session, ten, "Inventada", 90_000)
    _add(session, nine, "Inventada", 80_000)
    _add(session, ten, "Flight Club", 10_000)
    session.get(Source, demo.source_id).source_type = SourceType.DEMO.value
    session.flush()
    by_size = {s.variant: s.reference.platforms for s in _compare(session, shoe).sizes}
    assert by_size == {ten: ("Flight Club",), nine: ("Inventada",)}

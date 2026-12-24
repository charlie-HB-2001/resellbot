from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.errors import RuleViolation
from app.application.market_data import (
    MAX_REASON,
    DataOrigin,
    DataStatus,
    ImportRowRejected,
    PriceAges,
    data_status,
    discard_observation,
    import_observations,
    latest_observation,
    observation_history,
    price_ages,
    record_observation,
)
from app.application.opportunities import load_price_points
from app.application.pasted_prices import add_pasted_prices
from app.domain.models import Condition, ObservationInput, ObservationType
from app.infrastructure.connectors.manual_csv import parse_observations_csv
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _obs(**changes) -> ObservationInput:
    values = dict(
        brand="Marca",
        product_name="Modelo",
        sku="SKU-1",
        size="EU 42",
        source="Fuente",
        observed_at=datetime(2026, 11, 1, tzinfo=UTC),
        price_minor=15000,
        currency="EUR",
        observation_type=ObservationType.ACTIVE_LISTING,
        condition=Condition.NEW,
        source_reference=None,
    )
    values.update(changes)
    return ObservationInput(**values)


def _import(session: Session, name: str):
    parsed = parse_observations_csv((FIXTURES / name).read_text(), NOW)
    report = import_observations(session, parsed)
    session.commit()
    return report


def test_import_valid_file_creates_records(session: Session) -> None:
    report = _import(session, "observaciones_validas.csv")
    assert report.imported == 3 and report.rejected == []
    assert report.created_products == 1 and report.created_variants == 2
    assert report.created_sources == ["Fuente Prueba"]
    source = session.scalar(select(Source))
    assert source.source_type == "manual_import"
    assert all(not o.is_verified for o in session.scalars(select(MarketObservation)))


def test_import_reports_every_rejected_row(session: Session) -> None:
    report = _import(session, "observaciones_con_errores.csv")
    assert report.imported == 1
    assert sorted(e.row_number for e in report.rejected) == [3, 4, 5, 6, 7, 8]
    duplicate = next(e for e in report.rejected if e.row_number == 8)
    assert "duplicada" in duplicate.reasons[0]
    assert "Rechazadas: 6" in report.summary()


def test_reimporting_same_file_creates_no_duplicates(session: Session) -> None:
    _import(session, "observaciones_validas.csv")
    report = _import(session, "observaciones_validas.csv")
    assert report.imported == 0 and len(report.rejected) == 3
    assert session.scalar(select(func.count(MarketObservation.id))) == 3
    assert session.scalar(select(func.count(Product.id))) == 1


def test_price_change_keeps_history(session: Session) -> None:
    first = record_observation(session, _obs(price_minor=15000))
    record_observation(
        session, _obs(price_minor=16500, observed_at=datetime(2026, 11, 2, tzinfo=UTC))
    )
    session.commit()
    history = observation_history(session, first.variant_id, ObservationType.ACTIVE_LISTING)
    assert [o.price_minor for o in history] == [15000, 16500]
    current = latest_observation(session, first.variant_id, ObservationType.ACTIVE_LISTING)
    assert current.price_minor == 16500


def test_active_listing_and_completed_sale_kept_apart(session: Session) -> None:
    listing = record_observation(session, _obs(price_minor=20000))
    record_observation(
        session,
        _obs(
            price_minor=14000,
            observation_type=ObservationType.COMPLETED_SALE,
            observed_at=datetime(2026, 10, 1, tzinfo=UTC),
        ),
    )
    session.commit()
    sale = latest_observation(session, listing.variant_id, ObservationType.COMPLETED_SALE)
    active = latest_observation(session, listing.variant_id, ObservationType.ACTIVE_LISTING)
    assert (sale.price_minor, active.price_minor) == (14000, 20000)


def test_sku_of_other_product_rejected(session: Session) -> None:
    record_observation(session, _obs())
    with pytest.raises(ImportRowRejected, match="otro producto"):
        record_observation(session, _obs(product_name="Otro modelo"))
    assert session.scalar(select(func.count(Product.id))) == 1


def test_sizes_are_separate_variants(session: Session) -> None:
    record_observation(session, _obs(size="EU 42"))
    record_observation(session, _obs(size="US 9"))
    assert sorted(session.scalars(select(Variant.size))) == ["EU 42", "US 9"]


def test_data_status_tells_apart_demo_manual_and_connector(session: Session) -> None:
    assert data_status(session) == DataStatus(frozenset(), None)
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    first, last = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    for name, kind, success, recorded in (
        ("Ficticia", "demo", first, last),
        ("A mano", "marketplace", None, first),
        ("Automática", "marketplace", first, first),
    ):
        session.add(
            MarketObservation(
                variant=variant,
                source=Source(name=name, source_type=kind, last_success_at=success),
                observed_at=first,
                price_minor=100,
                currency="EUR",
                observation_type="ask",
                condition="new",
                recorded_at=recorded,
            )
        )
    session.commit()
    assert data_status(session) == DataStatus(frozenset(DataOrigin), last)


def test_price_ages_count_demo_prices_apart(session: Session) -> None:
    since = datetime(2026, 1, 10, tzinfo=UTC)
    assert price_ages(session, since) == PriceAges(0, 0, 0)
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    own = Source(name="A mano", source_type="manual_import")
    demo = Source(name="Ficticia", source_type="demo")
    for source, day in ((own, 9), (own, 10), (own, 11), (demo, 9), (demo, 11)):
        session.add(
            MarketObservation(
                variant=variant,
                source=source,
                observed_at=datetime(2026, 1, day, tzinfo=UTC),
                price_minor=100,
                currency="EUR",
                observation_type="ask",
                condition="new",
            )
        )
    session.commit()
    assert price_ages(session, since) == PriceAges(recent=2, older=1, demo=2)


def test_a_discarded_price_stays_but_does_not_count(session: Session) -> None:
    wrong = record_observation(session, _obs(price_minor=150))
    right = record_observation(session, _obs(observed_at=datetime(2026, 10, 1, tzinfo=UTC)))
    since = datetime(2026, 1, 1, tzinfo=UTC)

    def used() -> list[int]:
        points, _ = load_price_points(session, wrong.variant_id, since, NOW)
        return sorted(p.price_minor for p in points)

    discard_observation(session, wrong.id, " Faltaban  dos ceros ")
    assert wrong.discard_reason == "Faltaban dos ceros"
    assert used() == [15000]
    kind = ObservationType.ACTIVE_LISTING
    assert latest_observation(session, wrong.variant_id, kind) is right
    assert observation_history(session, wrong.variant_id, kind) == [right]
    assert price_ages(session, since) == PriceAges(recent=1, older=0, demo=0)
    # Volver a importar el mismo archivo no lo cuela otra vez.
    with pytest.raises(ImportRowRejected, match="descartada"):
        record_observation(session, _obs(price_minor=150))

    discard_observation(session, wrong.id, None)
    assert used() == [150, 15000]
    assert session.scalar(select(func.count(MarketObservation.id))) == 2


@pytest.mark.parametrize("reason", ["  ", "x" * (MAX_REASON + 1)])
def test_discarding_needs_a_reason_that_fits(session: Session, reason: str) -> None:
    wrong = record_observation(session, _obs())
    with pytest.raises(RuleViolation):
        discard_observation(session, wrong.id, reason)
    assert wrong.discard_reason is None


def test_accented_capitals_match_what_is_already_stored(session: Session) -> None:
    for price, brand, source in ((100, "ÉTOILE", "Tienda Ñ"), (200, "Étoile", "TIENDA ñ")):
        record_observation(
            session, _obs(brand=brand, product_name="Año Ñ", source=source, price_minor=price)
        )
    assert session.scalar(select(func.count()).select_from(Product)) == 1
    assert session.scalar(select(func.count()).select_from(Source)) == 1
    assert session.scalar(select(func.count()).select_from(MarketObservation)) == 2


def _paste(session: Session, text: str):
    variant = session.scalar(select(Variant))
    if variant is None:
        variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
        session.add(variant)
        session.flush()
    return add_pasted_prices(
        session,
        text,
        variant_id=variant.id,
        source="Mis ventas",
        observation_type=ObservationType.COMPLETED_SALE,
        condition=Condition.NEW,
        timezone=ZoneInfo("Europe/Madrid"),
        now=NOW,
    )


def test_pasted_prices_are_saved_once(session: Session) -> None:
    first = _paste(session, "01/11/2026 189,50\n\n02/11/2026\t18:30\t1.234,50 €\n3/11/2026;200")
    assert (first.saved, first.repeated) == (3, 0)
    rows = list(session.scalars(select(MarketObservation).order_by(MarketObservation.id)))
    assert [r.price_minor for r in rows] == [18950, 123450, 20000]
    assert rows[1].observed_at == datetime(2026, 11, 2, 17, 30, tzinfo=UTC)
    again = _paste(session, "01/11/2026 189,50\n04/11/2026 210")
    assert (again.saved, again.repeated) == (1, 1)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("189,50", "escribe la fecha"),
        ("11/31/2026 189", "fecha no válida"),
        ("01/01/2030 189", "futuro"),
        ("01/11/2026 1.200", "ambiguo"),
        ("01/11/2026 0", "positivo"),
        ("01/11/2026 189 USD", "no numérico"),
    ],
)
def test_one_wrong_line_saves_nothing(session: Session, line: str, reason: str) -> None:
    with pytest.raises(RuleViolation, match=f"Línea 2: .*{reason}"):
        _paste(session, f"01/11/2026 189\n{line}")
    assert session.scalar(select(func.count()).select_from(MarketObservation)) == 0

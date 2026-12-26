"""De las variantes registradas a las observaciones guardadas, y la reconexión."""

import importlib.util
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.connectors import RunStatus, run_connector, tracked_variants
from app.application.opportunities import load_price_points
from app.application.usage import queries_this_month
from app.config import Settings
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.sources import PACKET_STOCKX
from app.infrastructure.connectors.base import (
    ConnectorError,
    FetchResult,
    FetchScope,
    RateLimitError,
)
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.migrate import upgrade_schema
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant
from app.infrastructure.database.session import create_db_engine, create_session_factory

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


class Marketplace(DemoConnector):
    """Fuente real simulada: devuelve un precio por variante pedida."""

    def __init__(self, verified: bool = True) -> None:
        super().__init__()
        self.verified = verified
        self.scopes: list[FetchScope] = []

    @property
    def info(self):
        return replace(
            super().info,
            key="tienda",
            source_name="StockX",
            source_type=SourceType.MARKETPLACE,
            permission_verified=self.verified,
            min_interval=timedelta(hours=6),
        )

    def fetch(self, scope: FetchScope) -> FetchResult:
        self.scopes.append(scope)
        rows = [
            (
                v.variant_id,
                ObservationInput(
                    brand=v.brand,
                    product_name=v.product_name,
                    sku=v.sku,
                    size=v.size,
                    source="StockX",
                    observed_at=NOW,
                    price_minor=12000,
                    currency="EUR",
                    observation_type=ObservationType.ASK,
                    condition=Condition.NEW,
                    source_reference=None,
                    variant_id=v.variant_id,
                ),
            )
            for v in scope.variants
        ]
        return FetchResult(rows=rows)


def _variant(session: Session, sku: str | None) -> Variant:
    variant = Variant(product=Product(brand="Nike", name=f"Dunk {sku}"), sku=sku, size="EU 42")
    session.add(variant)
    session.commit()
    return variant


def test_only_own_variants_with_sku_are_requested(session: Session) -> None:
    run_connector(session, DemoConnector(clock=lambda: NOW), now=NOW)
    _variant(session, None)
    wanted = _variant(session, "DD1391-100")
    assert [v.variant_id for v in tracked_variants(session)] == [wanted.id]
    connector = Marketplace()
    run = run_connector(session, connector, now=NOW)
    assert run.status is RunStatus.OK and run.report.imported == 1
    saved = session.scalars(
        select(MarketObservation).where(MarketObservation.variant_id == wanted.id)
    )
    assert [(o.observation_type, o.source.name) for o in saved] == [("ask", "StockX")]


def test_source_starts_once_its_terms_are_accepted(session: Session) -> None:
    _variant(session, "DD1391-100")
    assert run_connector(session, Marketplace(False), now=NOW).status is RunStatus.SKIPPED
    assert session.scalar(select(Source)).enabled is False
    assert run_connector(session, Marketplace(), now=NOW).status is RunStatus.OK
    # Si se desactiva después de usarla, sigue desactivada.
    session.scalar(select(Source)).enabled = False
    session.commit()
    later = run_connector(session, Marketplace(), now=NOW + timedelta(days=1))
    assert later.message == "Fuente desactivada"


class NoArchive(Marketplace):
    """Fuente cuyas condiciones prohíben archivar."""

    def __init__(self, moment: datetime) -> None:
        super().__init__()
        self.moment = moment

    @property
    def info(self):
        return replace(super().info, max_retention=timedelta(days=7))

    def fetch(self, scope: FetchScope) -> FetchResult:
        rows = super().fetch(scope).rows
        return FetchResult(rows=[(n, replace(o, observed_at=self.moment)) for n, o in rows])


def test_prices_that_cannot_be_archived_are_replaced(session: Session) -> None:
    variant = _variant(session, "DD1391-100")
    gone = _variant(session, "DD1391-200")
    run_connector(session, DemoConnector(clock=lambda: NOW), now=NOW)
    manual = Source(name="A mano", source_type="manual_import")
    session.add(manual)
    session.flush()
    price = {"price_minor": 9000, "currency": "EUR", "observation_type": "completed_sale"}
    session.add(
        MarketObservation(
            variant_id=variant.id,
            source_id=manual.id,
            observed_at=NOW - timedelta(days=90),
            **price,
        )
    )
    session.commit()
    others = len(session.scalars(select(MarketObservation)).all())

    def saved() -> list[tuple[int, datetime]]:
        rows = session.scalars(
            select(MarketObservation).join(Source).where(Source.name == "StockX")
        )
        return sorted((o.variant_id, o.observed_at) for o in rows)

    assert run_connector(session, NoArchive(NOW), now=NOW).report.expired == 0
    gone.sku = None  # deja de consultarse
    session.commit()
    later = NOW + timedelta(days=1)
    assert run_connector(session, NoArchive(later), now=later).report.expired == 1
    assert saved() == [(variant.id, later), (gone.id, NOW)]
    last = NOW + timedelta(days=8)
    assert run_connector(session, NoArchive(last), now=last).report.expired == 2
    assert saved() == [(variant.id, last)]
    # Los precios de las demás fuentes no se tocan.
    assert len(session.scalars(select(MarketObservation)).all()) == others + 1


def test_prices_expire_even_if_the_source_is_suspended(session: Session) -> None:
    _variant(session, "DD1391-100")
    run_connector(session, NoArchive(NOW), now=NOW)
    source = session.scalar(select(Source).where(Source.name == "StockX"))
    source.suspended_at = NOW
    session.commit()
    soon, late = NOW + timedelta(days=6), NOW + timedelta(days=8)
    assert run_connector(session, NoArchive(soon), now=soon).status is RunStatus.SKIPPED
    assert session.scalar(select(func.count(MarketObservation.id))) == 1
    assert run_connector(session, NoArchive(late), now=late).status is RunStatus.SKIPPED
    assert session.scalar(select(func.count(MarketObservation.id))) == 0


def _script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "connect_stockx.py"
    spec = importlib.util.spec_from_file_location("connect_stockx", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_redirect_must_belong_to_this_request() -> None:
    script = _script()
    assert script.authorization_code("https://e.test/v?code=abc&state=s", "s") == "abc"
    for bad in ("https://e.test/v?code=abc&state=x", "https://e.test/v?state=s", "nada"):
        with pytest.raises(ValueError):
            script.authorization_code(bad, "s")


def test_connecting_again_lifts_the_suspension(db_url: str) -> None:
    upgrade_schema(db_url)
    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as session:
        session.add(Source(name="StockX", source_type="marketplace", suspended_at=NOW))
        session.commit()
        _script()._resume(Settings(database_url=db_url))
        session.expire_all()
        assert session.scalar(select(Source)).suspended_at is None
    engine.dispose()


class Backup(Marketplace):
    @property
    def info(self):
        return replace(super().info, key="respaldo", source_name=PACKET_STOCKX, is_backup=True)

    def fetch(self, scope: FetchScope) -> FetchResult:
        rows = super().fetch(scope).rows
        return FetchResult(
            rows=[(n, replace(o, source=PACKET_STOCKX, price_minor=9000)) for n, o in rows]
        )


def test_backup_only_fills_what_stockx_and_goat_do_not_have(session: Session) -> None:
    covered, missing = _variant(session, "CON-DATO"), _variant(session, "SIN-DATO")
    # Antes de conectar StockX, el respaldo da las dos.
    assert run_connector(session, Backup(), now=NOW).report.imported == 2
    official = Marketplace()
    run_connector(
        session,
        official,
        scope=FetchScope(variants=tracked_variants(session)[:1]),
        now=NOW,
    )
    backup, later = Backup(), NOW + timedelta(hours=7)
    run_connector(session, backup, now=later)
    assert [v.variant_id for v in backup.scopes[0].variants] == [missing.id]

    # El precio que ya había del respaldo deja de contar donde está el de StockX.
    since = NOW - timedelta(days=1)
    points = {
        v: [p.source for p in load_price_points(session, v.id, since, later)[0]]
        for v in (covered, missing)
    }
    assert points == {covered: ["StockX"], missing: [PACKET_STOCKX]}


class PerSizeBackup(Marketplace):
    """Respaldo que pregunta talla a talla, como Packet."""

    error: Exception | None = None

    @property
    def info(self):
        return replace(
            super().info,
            key="respaldo",
            source_name=PACKET_STOCKX,
            by_variant=True,
            is_backup=True,
            min_interval=timedelta(hours=24),
        )

    def fetch(self, scope: FetchScope) -> FetchResult:
        if self.error:
            raise self.error
        result = super().fetch(scope)
        result.rows = [(n, replace(o, source=PACKET_STOCKX)) for n, o in result.rows]
        return result


def test_load_without_products_does_not_spend_the_turn(session: Session) -> None:
    connector = PerSizeBackup()
    empty = run_connector(session, connector, now=NOW)
    assert empty.status is RunStatus.SKIPPED and "SKU" in empty.message
    assert connector.scopes == []
    _variant(session, "DD1391-100")
    assert run_connector(session, connector, now=NOW + timedelta(minutes=1)).status is RunStatus.OK


def test_one_product_can_be_asked_without_waiting_for_the_daily_load(session: Session) -> None:
    first, second = _variant(session, "DD1391-100"), _variant(session, "DD1391-101")
    connector = PerSizeBackup()
    assert run_connector(session, connector, now=NOW).status is RunStatus.OK
    source = session.scalar(select(Source).where(Source.name == PACKET_STOCKX))

    def ask(minutes: int):
        moment = NOW + timedelta(minutes=minutes)
        return run_connector(session, connector, now=moment, product_id=second.product_id)

    connector.scopes.clear()
    assert ask(5).status is RunStatus.OK
    assert [[v.variant_id for v in s.variants] for s in connector.scopes] == [[second.id]]
    assert source.last_success_at == source.last_attempt_at == NOW  # la automática no se retrasa
    assert ask(6).status is RunStatus.OK  # las veces que quiera
    assert run_connector(session, connector, now=NOW + timedelta(minutes=7)).status is (
        RunStatus.SKIPPED
    )
    assert first.product_id != second.product_id


def test_live_price_is_only_asked_by_hand_and_remembers_the_product(session: Session) -> None:
    wanted = _variant(session, "DD1391-100")

    class Live(PerSizeBackup):
        @property
        def info(self):
            return replace(super().info, offers_live=True)

        def fetch(self, scope: FetchScope) -> FetchResult:
            result = super().fetch(scope)
            if scope.live:
                self.paid_live_queries += 1
                result.references = dict.fromkeys((v.sku for v in scope.variants), self.reference)
            return result

    connector = Live()
    for connector.reference in ("abc", None, "abc"):
        run_connector(session, connector, now=NOW, product_id=wanted.product_id, live=True)
    assert [dict(s.references) for s in connector.scopes] == [{}, {"DD1391-100": "abc"}, {}]
    assert queries_this_month(session, "respaldo", NOW, live=True) == 3
    assert queries_this_month(session, "respaldo", NOW) == 0
    run_connector(session, connector, now=NOW, live=True)  # la automática nunca va en directo
    assert [s.live for s in connector.scopes] == [True, True, True, False]


def test_failed_question_by_hand_can_be_repeated(session: Session) -> None:
    wanted = _variant(session, "DD1391-100")
    connector = PerSizeBackup()
    connector.error = ConnectorError("sin red")
    for _ in range(5):
        run = run_connector(session, connector, now=NOW, product_id=wanted.product_id)
        assert (run.status, run.message) == (RunStatus.FAILED, "sin red")
    connector.error = None
    run = run_connector(session, connector, now=NOW, product_id=wanted.product_id)
    assert run.status is RunStatus.OK


def test_rate_limit_replaces_the_daily_wait(session: Session) -> None:
    _variant(session, "DD1391-100")
    connector = PerSizeBackup()
    connector.error = RateLimitError("HTTP 429", retry_after=timedelta(minutes=1))
    assert run_connector(session, connector, now=NOW).status is RunStatus.FAILED
    connector.error = None
    soon, later = NOW + timedelta(seconds=30), NOW + timedelta(minutes=1)
    assert "suspendida" in run_connector(session, connector, now=soon).message
    assert run_connector(session, connector, now=later).status is RunStatus.OK

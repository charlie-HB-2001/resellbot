"""De la respuesta de alias al análisis, y sin duplicar ventas entre cargas."""

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.connectors import RunStatus, run_connector
from app.application.market_data import discard_observation
from app.infrastructure.connectors.goat import GoatConnector
from app.infrastructure.database.models import MarketObservation, Product, Variant

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
DAYS = "".join(
    f'<Cube time="{NOW - timedelta(days=n):%Y-%m-%d}">'
    f'<Cube currency="USD" rate="1.{10 + n}"/></Cube>'
    for n in range(1, 60)
)
RATES = f'<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">{DAYS}</Cube>'


def _connector(now: datetime, sales: list[datetime]) -> GoatConnector:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.ecb.europa.eu":
            return httpx.Response(200, text=RATES)
        if request.url.path.endswith("/catalog"):
            item = {
                "catalog_id": "dunk",
                "sku": "DD1391 100",
                "gender": "men",
                "size_unit": "SIZE_UNIT_US",
                "allowed_sizes": [{"display_name": "9", "value": 9, "us_size_equivalent": 9}],
            }
            return httpx.Response(200, json={"catalog_items": [item]})
        found = [{"purchased_at": s.isoformat(), "price_cents": "15000"} for s in sales]
        return httpx.Response(200, json={"recent_sales": found})

    return GoatConnector(
        "token",
        terms_accepted=True,
        transport=httpx.MockTransport(answer),
        clock=lambda: now,
        sleep=lambda _: None,
    )


def test_repeated_sales_are_saved_once(session: Session) -> None:
    session.add(
        Variant(product=Product(brand="Nike", name="Dunk Low"), sku="DD1391-100", size="US 9 M")
    )
    session.commit()
    sales = [NOW - timedelta(days=n) for n in range(1, 5)]
    run = run_connector(session, _connector(NOW, sales), now=NOW)
    assert run.status is RunStatus.OK and run.report.imported == 4

    # Una venta descartada a mano no vuelve en la carga siguiente.
    discard_observation(session, session.scalar(select(MarketObservation.id)), "mal")
    session.commit()
    later = NOW + timedelta(hours=7)
    run = run_connector(session, _connector(later, [NOW + timedelta(hours=1), *sales]), now=later)
    assert (run.report.imported, run.report.already_saved, run.report.rejected) == (1, 4, [])
    assert "4 ya guardadas" in run.message
    assert session.scalar(select(func.count(MarketObservation.id))) == 5

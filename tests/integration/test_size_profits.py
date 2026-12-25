"""Qué talla deja más con el precio de la tienda."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import fees
from app.application.size_profits import size_names, size_profits
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import SourceType
from app.domain.profitability import AcquisitionCosts
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"


@pytest.fixture
def product(session: Session) -> Product:
    found = Product(brand="Marca", name="Modelo")
    source = Source(name="GOAT", source_type=SourceType.MARKETPLACE)
    now = datetime.now(UTC)
    for size, prices in (("EU 41", (100_00,)), ("EU 42", (200_00, 210_00, 220_00)), ("EU 43", ())):
        variant = Variant(product=found, size=size)
        session.add(variant)
        for number, price in enumerate(prices, 1):
            session.add(
                MarketObservation(
                    variant=variant,
                    source=source,
                    observed_at=now - timedelta(days=number),
                    price_minor=price,
                    currency="EUR",
                    observation_type="completed_sale",
                    condition="new",
                )
            )
    session.commit()
    return found


def test_sizes_go_from_best_to_worst(session: Session, product: Product) -> None:
    def ask():
        return size_profits(
            session,
            product,
            acquisition=AcquisitionCosts(120_00, 5_00),
            outbound_shipping_minor=7_00,
            config=AnalysisConfig(return_reserve_basis_points=300),
            now=datetime.now(UTC),
        )

    assert ask() == []  # sin tarifa no se inventa la comisión
    for name, points in (("Cara", 2000), ("Barata", 1000)):
        fees.create_fee_schedule(session, marketplace=name, region="ES", fee_basis_points=points)
    best, worst = ask()
    assert [v.size for v in best.variants] == ["EU 42"] and best.where == "Barata (ES)"
    # 210 de venta, menos 21 de comisión, 6,30 de reserva, 7 de envío y 125 de compra.
    assert (best.sale_price_minor, best.sales, best.profit_minor) == (210_00, 3, 50_70)
    assert best.max_price_minor == 170_70
    assert worst.profit_minor == -45_00
    assert size_names([best, worst]) == ["EU 42", "EU 41"]
    best.variants[0].sku = "AB1"
    assert size_names([best, best]) == ["EU 42 · AB1"] * 2


def test_from_the_panel(
    session: Session, product: Product, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fees.create_fee_schedule(session, marketplace="Web", region="ES", fee_basis_points=1000)
    session.commit()
    monkeypatch.setenv("DATABASE_URL", db_url)
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    pages = panel._registered_pages.items()
    panel._page_hash = next(key for key, info in pages if info["page_name"] == "Producto")
    panel.run()
    panel.text_input(key="size_outbound").input("7")
    panel.text_input(key=f"size_price_{product.id}").input("120").run()
    assert not panel.exception
    assert "Ganarías con 1 de 2 tallas. La que más deja es EU 42" in panel.success[0].value
    panel.text_input(key=f"size_price_{product.id}").input("500").run()
    assert "no ganarías con ninguna" in panel.warning[0].value
    panel.text_input(key="size_inbound").input("4,50").run()
    panel.button(key="size_buy").click().run()
    assert not panel.exception
    assert panel.text_input(key="purchase_price").value == "500,00"
    assert panel.text_input(key="purchase_inbound").value == "4,50"
    assert panel.selectbox(key="purchase_variant").value == product.variants[1].id

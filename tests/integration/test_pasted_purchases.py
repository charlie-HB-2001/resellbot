"""Alta de golpe de lo que ya se tiene en casa."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application.capital import LimitExceededError
from app.application.errors import RuleViolation
from app.application.pasted_purchases import add_purchases, read_purchases
from app.domain.capital import CapitalLimits
from app.infrastructure.database.models import InventoryLot, Product, Purchase

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"
NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
READING = {
    "system": "EU",
    "timezone": ZoneInfo("Europe/Madrid"),
    "simulation": False,
    "now": NOW,
}
TEXT = (
    "Marca\tNombre\tSKU\tTalla\tPrecio\tFecha\tUnidades\tTienda\n"
    "Nike\tDunk Low\tdd1391-100\t42,5\t1.119,99 €\t15/11/2026\t2\tNike\n"
    "\t\tDD1391-100\t43\t100\n"
    "adidas\tSamba OG\t\t41\t0\n"
)


@pytest.fixture
def panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("DATABASE_URL", db_url)
    found = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    pages = found._registered_pages.items()
    found._page_hash = next(key for key, info in pages if info["page_name"] == "Operaciones")
    return found.run()


def test_the_list_becomes_stock_only_once(session: Session) -> None:
    found = read_purchases(session, "adidas; Samba OG; ; 41; 95,50; ; 3", **READING)
    assert (found.units, found.cost_minor) == (3, 286_50)

    text = TEXT.replace("\t\tDD1391-100", "Nike\tDunk Low\tDD1391-100")
    assert add_purchases(session, text, **READING) == 3
    session.commit()
    first = session.scalars(select(Purchase).order_by(Purchase.id)).first()
    assert (first.variant.size, first.variant.sku) == ("EU 42.5", "DD1391-100")
    assert (first.quantity, first.unit_purchase_price_minor) == (2, 1_119_99)
    assert (first.status, first.retailer) == ("received", "Nike")
    assert first.purchase_at == datetime(2026, 11, 14, 23, tzinfo=UTC)
    assert session.scalar(select(func.sum(InventoryLot.quantity_available))) == 4
    assert session.scalar(select(func.count(Product.id))) == 2

    with pytest.raises(RuleViolation, match="nada nuevo"):
        add_purchases(session, text, **READING)
    # Con el producto guardado basta el SKU, y sin él se reconoce la talla. Dos iguales son dos.
    same = "\nnike; dunk low; ; 43; 90"
    more = f"; ; DD1391-100; 44; 90; 01/12/2026{same}{same}"
    assert add_purchases(session, more, **READING) == 3
    assert add_purchases(session, more + same, **READING) == 1
    dunk = session.scalar(select(Product).where(Product.name == "Dunk Low"))
    assert sorted((v.size, v.sku) for v in dunk.variants) == [
        ("EU 42.5", "DD1391-100"),
        ("EU 43", "DD1391-100"),
        ("EU 44", "DD1391-100"),
    ]
    # Lo simulado y lo real no se mezclan.
    assert read_purchases(session, more, **(READING | {"simulation": True})).units == 3


def test_every_wrong_line_is_explained(session: Session) -> None:
    wrong = (
        "Nike; Dunk; ; 42",
        "Nike; Dunk; ; 42-44; 100",
        "Nike; Dunk; ; 42; ",
        "Nike; Dunk; ; 42; -5",
        "Nike; Dunk; ; 42; 1.200",
        "Nike; Dunk; ; 42; 100; 31/12/2026",
        "Nike; Dunk; ; 42; 100; ; 0",
        "; ; NOEXISTE; 42; 100",
    )
    found = read_purchases(session, "\n".join(wrong), **READING)
    assert [e.split(":")[0] for e in found.errors] == [f"Línea {n}" for n in range(1, 9)]
    with pytest.raises(RuleViolation, match="No se ha guardado nada"):
        add_purchases(session, "\n".join((*wrong, "Nike; Dunk; ; 42; 100")), **READING)
    assert session.scalar(select(func.count(Purchase.id))) == 0


def test_the_budget_is_checked_for_the_whole_list(session: Session) -> None:
    limits = CapitalLimits(total_budget_minor=250_00)
    text = "\n".join(f"Nike; Dunk; ; {size}; 100" for size in (41, 42, 43))
    with pytest.raises(LimitExceededError):
        add_purchases(session, text, **READING, limits=limits)
    session.rollback()
    assert add_purchases(session, text, **READING, limits=limits, ignore_limits=True) == 3


def test_from_the_panel(panel: AppTest, session: Session) -> None:
    panel.text_area(key="purchase_list_text_0").input("Nike; Dunk; ; 42; 100; ; 2").run()
    assert any("Nike Dunk, EU 42" in t.value for t in panel.text)
    panel.button(key="save_purchase_list").click().run()
    assert not panel.exception
    assert panel.success[0].value == "Compras apuntadas: 1. Ya están en tu inventario."
    assert session.scalar(select(func.sum(InventoryLot.quantity_available))) == 2
    panel.text_area(key="purchase_list_text_1").input("Nike; Dunk; 42; 100").run()
    assert "Línea 1" in panel.error[0].value

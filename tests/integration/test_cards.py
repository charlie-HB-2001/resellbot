"""Las listas del modo Sencillo son tarjetas: nombre y talla enteros, y el detalle debajo."""

from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import inventory
from app.dashboard.cards import MAX_CARDS
from app.domain.models import PurchaseStatus
from app.infrastructure.database.models import PriceWatch, Product, Variant


@pytest.fixture
def panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("DATABASE_URL", db_url)
    script = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"
    return AppTest.from_file(str(script), default_timeout=30)


def _go(panel: AppTest, page: str) -> None:
    pages = panel._registered_pages.items()
    panel._page_hash = next(key for key, info in pages if info["page_name"] == page)
    panel.run()
    assert not panel.exception


def _buy(session: Session, count: int) -> list[int]:
    ids = []
    for number in range(count):
        variant = Variant(
            product=Product(brand="Marca", name=f"Un nombre muy largo {number}"),
            size=f"EU {40 + number}",
            sku=f"SKU{number}",
        )
        session.add(variant)
        session.flush()
        bought = inventory.create_purchase(
            session,
            variant_id=variant.id,
            quantity=1,
            unit_purchase_price_minor=10000,
            status=PurchaseStatus.RECEIVED,
            simulation=True,
        )
        ids.append(bought.lots[0].id)
    session.commit()
    return ids


@pytest.mark.parametrize("page", ["Inventario", "Operaciones"])
def test_name_and_size_are_whole_and_there_is_no_table(
    session: Session,
    panel: AppTest,
    page: str,
) -> None:
    _buy(session, 1)
    panel.run()
    _go(panel, page)
    texts = [t.value for t in panel.main.text]
    assert "Marca Un nombre muy largo 0" in texts and "Talla EU 40 · SKU0" in texts
    assert not panel.main.dataframe


def test_detail_opens_and_closes_under_its_card(
    session: Session,
    panel: AppTest,
) -> None:
    first, second = _buy(session, 2)
    panel.run()
    _go(panel, "Inventario")
    panel.button(key=f"lot_open_{second}").click().run()
    assert not panel.exception
    assert panel.button(key="lot_sale")
    assert panel.button(key=f"lot_open_{second}").label == "Cerrar detalle"
    assert panel.button(key=f"lot_open_{first}").label == "Ver detalle"
    panel.button(key=f"lot_open_{second}").click().run()
    assert not [b for b in panel.button if b.key == "lot_sale"]


def test_long_lists_are_cut_but_the_open_one_is_shown(
    session: Session,
    panel: AppTest,
) -> None:
    ids = _buy(session, MAX_CARDS + 3)
    panel.run()

    def shown() -> set[int]:
        keys = [b.key for b in panel.button if b.key and b.key.startswith("lot_open_")]
        return {int(key.rsplit("_", 1)[1]) for key in keys}

    _go(panel, "Inventario")
    assert len(shown()) == MAX_CARDS
    hidden = next(i for i in ids if i not in shown())
    panel.session_state["open_lot"] = hidden
    panel.run()
    assert hidden in shown() and len(shown()) == MAX_CARDS + 1
    panel.button(key="lot_more").click().run()
    assert shown() == set(ids)
    panel.text_input(key="lot_search").input("largo sku7").run()
    assert shown() == {ids[-1]}
    panel.text_input(key="lot_search").input("nada").run()
    assert not shown() and "Ninguna coincide." in [i.value for i in panel.info]


def test_paste_a_list_of_products(session: Session, panel: AppTest) -> None:
    panel.run()
    _go(panel, "Producto")

    def text():
        return next(t for t in panel.text_area if t.key.startswith("products_text"))

    text().input("Nike; Dunk; ; hola").run()
    assert "Línea 1" in panel.error[0].value
    text().input("Nike; Dunk; DD1; 41 42").run()
    assert "Nike Dunk · DD1: nuevas EU 41, EU 42" in [t.value for t in panel.main.text]
    panel.button(key="save_products").click().run()
    assert not panel.exception
    assert panel.success[0].value.endswith("Productos nuevos: 1. Tallas nuevas: 2.")
    assert text().value == ""


def test_watch_a_price_from_the_product_page(session: Session, panel: AppTest) -> None:
    variant = Variant(product=Product(brand="Marca", name="Air"), size="EU 42")
    session.add(variant)
    session.commit()
    panel.run()
    _go(panel, "Producto")

    def save(text: str) -> None:
        panel.text_input(key=f"watch_below_{variant.id}").input(text)
        next(b for b in panel.button if b.form_id == f"watch_{variant.id}").click().run()
        assert not panel.exception

    save("99,50")
    assert session.scalar(select(PriceWatch)).target_minor == 9950
    save("nada")
    assert panel.error
    save("")
    assert session.scalar(select(PriceWatch)) is None

"""Los dos modos del panel y la guía «Cómo funciona»."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import inventory, opportunities
from app.application.first_steps import FirstStep, next_step
from app.application.market_data import add_manual_observation
from app.config import get_settings
from app.dashboard.guide_content import GUIDE, PAGES, RESULT_MEANINGS
from app.domain.models import (
    Condition,
    ObservationType,
    PurchaseStatus,
    Recommendation,
    SaleStatus,
)
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.database.models import (
    FeeSchedule,
    Opportunity,
    Product,
    Sale,
    Variant,
)

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"
PRO_PAGES = {"Lanzamientos", "Backtesting", "Fuentes y sistema"}


@pytest.fixture
def panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("DATABASE_URL", db_url)
    return AppTest.from_file(str(SCRIPT), default_timeout=30)


def _go(panel: AppTest, page: str) -> None:
    registered = panel._registered_pages.items()
    panel._page_hash = next(key for key, info in registered if info["page_name"] == page)
    panel.run()
    assert [t.value for t in panel.title] == [page]
    assert not panel.exception


def _click(panel: AppTest, text: str) -> None:
    next(b for b in panel.button if b.label == text).click().run()
    assert not panel.exception
    assert not panel.error, panel.error[0].value


def _switch(panel: AppTest, mode: str) -> None:
    panel.segmented_control(key="mode_switch").set_value(mode).run()
    assert not panel.exception


def _tabs(panel: AppTest) -> list[str]:
    return [t.label for t in panel.tabs]


def _texts(panel: AppTest) -> str:
    groups = (panel.markdown, panel.text, panel.caption, panel.info, panel.success, panel.error)
    return "\n".join(str(e.value) for group in groups for e in group)


@pytest.fixture
def variant(session: Session) -> Variant:
    found = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(found)
    session.commit()
    return found


def _add_sales(session: Session, variant: Variant, prices: tuple[int, ...]) -> None:
    now = datetime.now(UTC)
    for days, price in enumerate(prices, 1):
        add_manual_observation(
            session,
            variant_id=variant.id,
            source="Mis ventas",
            observed_at=now - timedelta(days=days),
            price_minor=price,
            currency="EUR",
            observation_type=ObservationType.COMPLETED_SALE,
            condition=Condition.NEW,
        )
    session.commit()


def test_first_visit_is_simple_and_the_choice_is_remembered(panel: AppTest, db_url: str) -> None:
    panel.run()
    assert panel.segmented_control(key="mode_switch").value == "simple"
    assert "Resultado financiero" not in [s.value for s in panel.subheader]
    _switch(panel, "pro")
    assert "Resultado financiero" in [s.value for s in panel.subheader]
    again = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert again.segmented_control(key="mode_switch").value == "pro"


@pytest.mark.parametrize("page", [*PAGES, GUIDE])
def test_every_page_opens_in_simple_mode(panel: AppTest, variant: Variant, page: str) -> None:
    panel.run()
    _go(panel, page)
    assert not panel.error
    # Las del modo Pro no salen en el menú, pero un enlace las abre y se explica.
    assert ("página es del modo Pro" in _texts(panel)) == (page in PRO_PAGES)
    assert "SIMULACIÓN" in panel.sidebar.warning[0].value


def test_changing_mode_with_a_pro_tab_open(panel: AppTest, variant: Variant) -> None:
    panel.run()
    _switch(panel, "pro")
    for page, tab, key in (
        ("Producto", "Comparar", "product_tabs"),
        ("Operaciones", "Costes", "operations_tabs"),
    ):
        _go(panel, page)
        panel.session_state[key] = tab
        panel.run()
        assert tab in _tabs(panel)
        _switch(panel, "simple")
        assert tab not in _tabs(panel) and not panel.error
        _switch(panel, "pro")


def test_simple_product_page_shows_only_what_is_needed(panel: AppTest, session: Session) -> None:
    panel.run()
    assert "cámbialo en «Ajustes»" in _texts(panel)
    _go(panel, "Producto")
    assert "cámbialo en «Ajustes»" not in _texts(panel)
    demo = "Cargar datos de esta fuente"
    panel.session_state["product_tabs"] = "Añadir datos"
    panel.run()
    assert demo in [b.label for b in panel.button]
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    assert demo not in [b.label for b in panel.button]
    assert "Región" not in panel.dataframe[0].value.columns
    assert "sin indicar" not in _texts(panel) and "Sin descripción" not in _texts(panel)
    _switch(panel, "pro")
    assert "Región" in panel.dataframe[0].value.columns
    assert "Variantes: 1" in _texts(panel) and "cámbialo en «Ajustes»" in _texts(panel)
    assert demo in [b.label for b in panel.button]


def test_simple_calculator_answers_yes_or_no(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Calculadora")
    panel.text_input(key="quick_sale").input("200")
    panel.selectbox(key="quick_where").select("Otra plataforma").run()
    assert "Falta la comisión" in _texts(panel)
    panel.text_input(key="quick_fee").input("10").run()
    # 200 - 10 % - 3 % de reserva = 174
    assert {m.label: m.value for m in panel.metric} == {"Paga como máximo": "174,00 €"}
    panel.text_input(key="quick_price").input("100").run()
    assert "ganarías" in panel.success[0].value
    assert panel.metric[0].value == "74,00 €"
    panel.text_input(key="quick_price").input("180").run()
    assert "perderías" in panel.error[0].value
    panel.text_input(key="quick_price").input("174").run()
    assert "ni ganas ni pierdes" in panel.warning[0].value


def test_simple_calculator_works_without_setting_anything_up(
    panel: AppTest, session: Session
) -> None:
    panel.run()
    _go(panel, "Calculadora")
    panel.text_input(key="quick_price").input("100")
    panel.text_input(key="quick_sale").input("200").run()
    # StockX: 200 - 12 % - 3 % de reserva = 170
    assert panel.metric[0].value == "70,00 €"
    table = panel.dataframe[0].value.set_index("Dónde")["Te quedaría"]
    assert table["Vinted (ES)"] == "94,00 €"
    assert "leídas en su página el 26/12/2026" in _texts(panel)
    assert "comisión mínima" not in _texts(panel)
    panel.selectbox(key="quick_where").select("Vinted (ES)").run()
    assert panel.metric[0].value == "94,00 €"
    panel.text_input(key="quick_sale").input("40").run()
    assert "StockX cobra una comisión mínima" in _texts(panel)
    assert not session.scalars(select(FeeSchedule)).all()


def test_shared_link_fills_the_calculator_once(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DASHBOARD_URL", "https://ejemplo.com/panel/")
    panel.run()
    panel.query_params.update({"compra": "120", "venta": "180", "envio": "6", "en": "Vinted (ES)"})
    _go(panel, "Calculadora")
    assert panel.metric[0].value == "48,60 €"
    assert panel.code[0].value == (
        "https://ejemplo.com/panel/calculadora?"
        "compra=120&venta=180&gastos=0&envio=6&en=Vinted+%28ES%29"
    )
    # Lo que se cambia después manda sobre el enlace.
    panel.text_input(key="quick_price").input("100").run()
    assert panel.metric[0].value == "68,60 €"


def test_wrong_link_is_explained_and_does_not_break(panel: AppTest) -> None:
    panel.run()
    panel.query_params.update({"compra": "<b>x", "venta": "180", "en": "Nada"})
    _go(panel, "Calculadora")
    assert "Lo que te cuesta" in panel.error[0].value
    assert panel.selectbox(key="quick_where").value == "StockX (ES)"
    assert not panel.code  # en este equipo no hay dirección que compartir


def test_both_modes_calculate_the_same(panel: AppTest, session: Session, variant: Variant) -> None:
    _add_sales(session, variant, (18000, 18500, 19000, 18200))
    panel.run()
    for mode in ("simple", "pro"):
        _switch(panel, mode)
        _go(panel, "Oportunidades")
        for key, value in (("price", "100"), ("inbound", "5"), ("fee", "10"), ("outbound", "7")):
            panel.text_input(key=f"calc_{key}").input(value)
        _click(panel, "Calcular")
    first, second = session.scalars(select(Opportunity).order_by(Opportunity.id))
    assert first.estimated_profit_minor == second.estimated_profit_minor
    assert (first.score, first.recommendation) == (second.score, second.recommendation)


def test_simple_calculation_does_not_invent_missing_costs(
    panel: AppTest, session: Session, variant: Variant
) -> None:
    _add_sales(session, variant, (18000, 18500, 19000))
    panel.run()
    _go(panel, "Oportunidades")
    panel.text_input(key="calc_price").input("100")
    _click(panel, "Calcular")
    assert session.scalar(select(Opportunity)).recommendation == Recommendation.INSUFFICIENT_DATA
    shown = _texts(panel)
    assert RESULT_MEANINGS[Recommendation.INSUFFICIENT_DATA] in shown
    assert "envío de entrada" in shown


def test_simple_detail_gives_the_safest_limit(
    panel: AppTest, session: Session, variant: Variant
) -> None:
    _add_sales(session, variant, (18000, 18500, 19000))
    opportunity = opportunities.calculate_opportunity(
        session,
        variant.id,
        AcquisitionCosts(unit_price_minor=10000, inbound_shipping_minor=0),
        SellingCosts(fee_basis_points=1000, outbound_shipping_minor=700),
        condition=Condition.NEW,
        config=get_settings().analysis,
    )
    session.commit()
    panel.run()
    panel.session_state["open_opportunity"] = opportunity.id
    _go(panel, "Oportunidades")
    limit = opportunities.max_purchase_prices(opportunity)["conservative"]
    euros = f"{limit / 100:.2f}".replace(".", ",")
    assert {m.label: m.value for m in panel.metric}["Paga como máximo"] == f"{euros} €"
    # Coste 100 y envío 7, con 10 % de comisión y 3 % de reserva: se cubre desde 122,99 €.
    assert "3 de 3 ventas fueron a 122,99 € o más" in _texts(panel)
    assert any("data:image/svg+xml" in h.proto.body for h in panel.main.get("html"))
    assert "Puntuación" not in {m.label for m in panel.metric}


def test_next_step_follows_the_whole_journey(
    session: Session, variant: Variant, panel: AppTest
) -> None:
    settings = get_settings()
    assert next_step(session, settings) is FirstStep.PRICES
    _add_sales(session, variant, (18000, 18500))
    assert next_step(session, settings) is FirstStep.PRICES
    panel.run()
    assert "Tu siguiente paso · 2 de 7" in _texts(panel)
    _click(panel, "Anotar precios")
    assert [t.value for t in panel.title] == ["Producto"]
    assert [e.label for e in panel.expander if e.proto.expanded] == ["Pegar varios precios"]
    # Quien ya ha comprado no vuelve atrás, aunque se saltara los pasos anteriores.
    purchase = inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.ORDERED,
        simulation=True,
    )
    session.commit()
    assert next_step(session, settings) is FirstStep.RECEIVE
    _go(panel, "Inventario")
    _click(panel, "Marcar como recibida")
    assert panel.selectbox(key=f"move_purchase_status_{purchase.id}").value == "received"
    _click(panel, "Cambiar estado")
    session.expire_all()
    assert next_step(session, settings) is FirstStep.SALE
    real = settings.model_copy(update={"simulation_mode": False})
    assert next_step(session, real) is FirstStep.PRICES
    now = datetime.now(UTC)
    sale = inventory.create_sale(
        session,
        inventory_lot_id=purchase.lots[0].id,
        quantity=1,
        gross_sale_minor=15000,
        status=SaleStatus.COMPLETED,
        sold_at=now,
        simulation=True,
    )
    session.commit()
    assert next_step(session, settings) is FirstStep.COLLECT
    sale.settled_at = now
    session.commit()
    assert next_step(session, settings) is None
    _go(panel, "Resumen")
    assert "Tu siguiente paso ·" not in _texts(panel)


def test_cancelled_purchase_does_not_count_as_a_step(session: Session, variant: Variant) -> None:
    inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.PLANNED,
        simulation=True,
    ).status = PurchaseStatus.CANCELLED.value
    session.commit()
    assert next_step(session, get_settings()) is FirstStep.PRICES


def test_the_step_is_repeated_on_the_other_pages_in_simple_mode(
    panel: AppTest, variant: Variant
) -> None:
    panel.run()
    for page in ("Producto", "Oportunidades", "Inventario", "Operaciones"):
        _go(panel, page)
        assert "**Paso 2 de 7.** Anota a cuánto se ha vendido" in _texts(panel)
    _click(panel, "Anotar precios")
    assert [t.value for t in panel.title] == ["Producto"]
    _switch(panel, "pro")
    assert "Paso 2 de 7" not in _texts(panel)


def test_from_the_opportunity_to_the_purchase_without_typing_again(
    session: Session, variant: Variant, panel: AppTest
) -> None:
    other = Variant(product=Product(brand="Otra", name="Anterior"), size="EU 40")
    session.add(other)
    _add_sales(session, variant, (18000, 18500, 19000))
    found = opportunities.calculate_opportunity(
        session,
        variant_id=variant.id,
        acquisition=AcquisitionCosts(unit_price_minor=10050, inbound_shipping_minor=500),
        selling=SellingCosts(fee_basis_points=1000, outbound_shipping_minor=700),
    )
    session.commit()
    panel.run()
    panel.session_state["open_opportunity"] = found.id
    _go(panel, "Oportunidades")
    _click(panel, "La he comprado: apuntarla")
    assert [t.value for t in panel.title] == ["Operaciones"]
    assert panel.selectbox(key="purchase_variant").value == variant.id
    assert panel.text_input(key="purchase_price").value == "100,50"
    assert panel.text_input(key="purchase_inbound").value == "5,00"
    assert panel.selectbox(key="purchase_status").value == "ordered"
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    assert "Paso 5 de 7" in _texts(panel)


def test_sale_fee_can_be_a_percentage(session: Session, variant: Variant, panel: AppTest) -> None:
    inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.RECEIVED,
        simulation=True,
    )
    session.commit()
    panel.run()
    _go(panel, "Inventario")
    _click(panel, "Apuntar la venta")
    assert "Lote" not in [s.label for s in panel.selectbox]
    panel.text_input(key="sale_gross").input("189,99")
    panel.text_input(key="sale_fee").input("200 %")
    next(b for b in panel.button if b.label == "Revisar venta").click().run()
    assert "no puede superar el 100 %" in panel.error[0].value
    panel.text_input(key="sale_fee").input("9,5 %")
    _click(panel, "Revisar venta")
    _click(panel, "Guardar venta")
    sale = session.scalar(select(Sale))
    assert (sale.gross_sale_minor, sale.platform_fee_minor) == (18999, 1805)
    # Al venderse por otro importe, el porcentaje se aplica al importe final.
    panel.text_input(key=f"gross_sale_minor_{sale.id}").input("180")
    panel.text_input(key=f"platform_fee_minor_{sale.id}").input("10%")
    _click(panel, "Guardar cambio")
    session.expire_all()
    assert (sale.gross_sale_minor, sale.platform_fee_minor) == (18000, 1800)


def test_first_step_without_products(session: Session) -> None:
    assert next_step(session, get_settings()) is FirstStep.PRODUCT


def test_guide_explains_every_page_and_finds_words(panel: AppTest) -> None:
    panel.run()
    explained = {info["page_name"] for info in panel._registered_pages.values()} - {GUIDE}
    assert explained == set(PAGES)
    _go(panel, GUIDE)
    # 160 - 16 - 7 - 4,80 - 100 - 5
    (example,) = (t.value for t in panel.dataframe if "Concepto" in t.value)
    assert example["Importe"].iloc[-1] == "27,20 €"
    panel.text_input(key="guide_word").input("COMISION").run()
    assert "**Comisión.**" in _texts(panel) and "**SKU.**" not in _texts(panel)
    panel.text_input(key="guide_word").input("xyz").run()
    assert "No está en la lista" in _texts(panel)


def test_simple_stock_and_operations_keep_the_essentials(
    panel: AppTest, session: Session, variant: Variant
) -> None:
    inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=2,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.RECEIVED,
        simulation=True,
    )
    session.commit()
    panel.run()
    _go(panel, "Inventario")
    assert {m.label: m.value for m in panel.metric}["Coste del stock"] == "200,00 €"
    assert "Antigüedad del stock" not in [s.value for s in panel.subheader]
    _go(panel, "Operaciones")
    assert _tabs(panel) == ["Compras", "Ventas", "Corregir"]

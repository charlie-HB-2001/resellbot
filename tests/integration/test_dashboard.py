from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import inventory
from app.infrastructure.database.models import MarketObservation, Opportunity, Product, Variant
from app.infrastructure.database.session import create_db_engine

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"


@pytest.fixture
def panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("DATABASE_URL", db_url)
    return AppTest.from_file(str(SCRIPT), default_timeout=30)


def _click(panel: AppTest, text: str) -> None:
    next(b for b in panel.button if b.label == text).click().run()
    assert not panel.exception
    assert not panel.error, panel.error[0].value


def test_empty_panel_shows_simulation_mode(panel: AppTest) -> None:
    panel.run()
    assert not panel.exception
    assert "Modo simulación" in panel.warning[0].value


def test_new_database_is_created(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vacia.db'}")
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert not panel.exception and not panel.error
    _click(panel, "Cargar datos de esta fuente")


def test_outdated_database_is_explained_and_untouched(tmp_path: Path, monkeypatch) -> None:
    url = f"sqlite:///{tmp_path / 'antigua.db'}"
    engine = create_db_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE products (id INTEGER)"))
    monkeypatch.setenv("DATABASE_URL", url)
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert not panel.exception and "init_db.py" in panel.error[0].value
    assert inspect(engine).get_table_names() == ["products"]
    engine.dispose()


def test_from_demo_data_to_settled_sale(panel: AppTest, session: Session) -> None:
    panel.run()
    _click(panel, "Cargar datos de esta fuente")
    variant_box = panel.selectbox(key="calc_variant")
    demo = next(o for o in variant_box.options if "DEMO-001" in o)
    variant_box.select(demo)

    panel.text_input(key="calc_price").input("ciento veinte")
    next(b for b in panel.button if b.label == "Calcular").click().run()
    assert "Precio de compra" in panel.error[0].value

    panel.text_input(key="calc_price").input("120,00")
    panel.text_input(key="calc_inbound").input("0")
    panel.text_input(key="calc_fee").input("8,5")
    panel.text_input(key="calc_outbound").input("7")
    _click(panel, "Calcular")
    opportunity = session.scalar(select(Opportunity))
    assert opportunity.estimated_acquisition_cost_minor == 12000
    assert any("DATOS FICTICIOS" in t.value for t in panel.text)
    metrics = [m.label for m in panel.metric]
    assert "Beneficio estimado, conservador" in metrics and "Beneficio estimado, base" in metrics
    assert not any("ptimista" in label for label in metrics if label.startswith("Beneficio"))
    assert any("Escenario optimista, no usar" in c.value for c in panel.caption)

    panel.selectbox(key="purchase_variant").select(demo)
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Recibida")
    _click(panel, "Guardar compra")
    panel.text_input(key="sale_gross").input("180")
    _click(panel, "Guardar venta")
    panel.selectbox(key="sale_action_1").select("Completada").run()
    panel.text_input(key="gross_sale_minor_1").input("175,50")
    _click(panel, "Guardar cambio")
    _click(panel, "Guardar cambio")  # la primera opción pasa a ser marcarla como cobrada
    (sale,) = inventory.list_sales(session, simulation=True)
    assert inventory.sale_realized_profit(sale) == 5550
    assert "55.50 EUR" in {m.value for m in panel.metric}


def test_real_purchase_closes_the_opportunity(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIMULATION_MODE", "false")
    panel.run()
    assert "Modo real" in panel.info[0].value
    _click(panel, "Cargar datos de esta fuente")
    demo = next(o for o in panel.selectbox(key="calc_variant").options if "DEMO-001" in o)
    panel.selectbox(key="calc_variant").select(demo)
    costs = {"calc_price": "120", "calc_inbound": "0", "calc_fee": "10", "calc_outbound": "7"}
    for key, value in costs.items():
        panel.text_input(key=key).input(value)
    _click(panel, "Calcular")
    panel.selectbox(key="purchase_variant").select(demo)
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Pedida")
    _click(panel, "Guardar compra")
    assert session.scalar(select(Opportunity)).status == "purchased"
    assert len(inventory.list_purchases(session, simulation=False)) == 1


def test_manual_price_fee_and_insufficient_data(panel: AppTest, session: Session) -> None:
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.commit()
    panel.run()
    panel.text_input(key="obs_source").input("Anotado por mí")
    panel.selectbox(key="obs_type").select("Venta completada")
    panel.text_input(key="obs_price").input("180")
    _click(panel, "Guardar precio")
    observation = session.scalar(select(MarketObservation))
    assert (observation.price_minor, observation.region) == (18000, None)

    panel.text_input(key="fee_marketplace").input("Mercado")
    panel.text_input(key="fee_region").input("ES")
    panel.text_input(key="fee_rate").input("9")
    panel.date_input(key="fee_verified").set_value(date.today())
    _click(panel, "Guardar tarifa")
    schedule = panel.selectbox(key="calc_schedule")
    schedule.select(next(o for o in schedule.options if "Mercado" in o))
    panel.text_input(key="calc_price").input("100")
    panel.text_input(key="calc_outbound").input("5")
    _click(panel, "Calcular")
    opportunity = session.scalar(select(Opportunity))
    assert opportunity.recommendation == "insufficient_data"
    text = " ".join(m.value for m in panel.markdown)
    assert "Datos insuficientes" in text and "Solo hay 1 de las 3" in text
    assert "envío de entrada" in text


def test_backtest_shows_the_small_sample_warning(panel: AppTest) -> None:
    panel.run()
    _click(panel, "Cargar datos de esta fuente")
    box = panel.selectbox(key="bt_variant")
    box.select(next(o for o in box.options if "DEMO-001" in o))
    for key, value in (("price", "120"), ("inbound", "0"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"bt_{key}").input(value)
    _click(panel, "Simular")
    warnings = " ".join(w.value for w in panel.warning)
    assert "FICTICIOS" in warnings and "Muestra insuficiente" in warnings
    assert "Error medio de precio" in {m.label for m in panel.metric}

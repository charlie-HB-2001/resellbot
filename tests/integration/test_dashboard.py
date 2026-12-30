import csv
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, func, inspect, select, text
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import (
    backtesting,
    comparison,
    decisions,
    drops,
    fees,
    flags,
    inventory,
    market_data,
    opportunities,
    own_sheets,
)
from app.application.capital import capital_status
from app.application.deal_sheets import ADIDAS_TERMS_URL, NIKE_TERMS_URL
from app.application.notifications import NotificationError
from app.application.opportunities import OpportunityOrder
from app.config import get_settings
from app.dashboard import access, common, mode
from app.dashboard.views import comparison as comparison_view
from app.dashboard.views.drops import Group, group_of
from app.dashboard.views.inventory import LotOrder
from app.domain.errors import ErrorKind
from app.domain.models import (
    Category,
    Condition,
    HypotheticalDecision,
    ObservationType,
    PurchaseStatus,
    ReleaseStatus,
    SaleStatus,
    SourceType,
)
from app.domain.money import BASE_CURRENCY, Money
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.connectors.base import FetchResult, RowError
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.models import (
    Drop,
    FeeSchedule,
    InventoryLot,
    MarketObservation,
    Opportunity,
    PriceWatch,
    Product,
    Purchase,
    Sale,
    Source,
    TaskRun,
    TaskState,
    Variant,
)
from app.infrastructure.database.session import create_db_engine
from app.infrastructure.telegram.client import TelegramNotifier

PAGES = (
    "Resumen",
    "Fichas",
    "Calculadora",
    "Oportunidades",
    "Producto",
    "Inventario",
    "Operaciones",
    "Vender",
    "Lanzamientos",
    "Tarifas",
    "Ajustes",
    "Backtesting",
    "Fuentes y sistema",
    "Cómo funciona",
)
SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"


@pytest.fixture
def simple_panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    """El panel como lo ve alguien la primera vez, en modo sencillo."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    return AppTest.from_file(str(SCRIPT), default_timeout=30)


@pytest.fixture
def panel(simple_panel: AppTest, session: Session) -> AppTest:
    """El panel en modo Pro, que lo enseña todo."""
    flags.set_flag(session, mode.FLAG, mode.Mode.PRO.value)
    session.commit()
    return simple_panel


def _click(panel: AppTest, text: str) -> None:
    next(b for b in panel.button if b.label == text).click().run()
    assert not panel.exception
    assert not panel.error, panel.error[0].value


def _go(panel: AppTest, page: str) -> None:
    # AppTest.switch_page() solo admite páginas en archivos; las del panel son funciones.
    registered = panel._registered_pages.items()
    panel._page_hash = next(key for key, info in registered if info["page_name"] == page)
    panel.run()
    assert [t.value for t in panel.title] == [page]
    assert not panel.exception


def _badges(panel: AppTest) -> list[str]:
    return [m.value for m in panel.main.markdown if "-badge[" in m.value]


def _links(panel: AppTest) -> list[str]:
    """Sin el enlace a la guía, que está en la cabecera de todas."""
    labels = [link.proto.label for link in panel.main.get("page_link")]
    return [label for label in labels if label != "Abrir «Cómo funciona»"]


def _listed(panel: AppTest) -> list[str]:
    tables = (t.value for t in panel.dataframe)
    return [name for t in tables if "Ventas comparables" in t for name in t["Producto"]]


def test_menu_has_every_page(panel: AppTest) -> None:
    panel.run()
    assert {info["page_name"] for info in panel._registered_pages.values()} == set(PAGES)


@pytest.mark.parametrize("page", PAGES)
def test_every_page_opens_without_data(panel: AppTest, page: str) -> None:
    panel.run()
    _go(panel, page)
    assert not panel.error
    assert "SIMULACIÓN" in panel.sidebar.warning[0].value


def test_empty_panel_shows_simulation_mode(panel: AppTest) -> None:
    panel.run()
    assert not panel.exception
    assert _badges(panel)[:2] == [
        ":yellow-badge[:material/science: **SIMULACIÓN**]",
        ":gray-badge[SIN DATOS]",
    ]
    assert "Precios: sin actualizar" in [c.value for c in panel.caption]


def test_new_database_is_created(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vacia.db'}")
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert not panel.exception and not panel.error
    _go(panel, "Producto")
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
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Oportunidades")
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
    scenarios = next(t.value for t in panel.dataframe if "Escenario" in t.value)
    assert list(scenarios["Escenario"])[-1] == "Optimista (no usar para decidir)"

    _go(panel, "Operaciones")
    panel.selectbox(key="purchase_variant").select(demo)
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Recibida")
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    panel.text_input(key="sale_gross").input("180")
    _click(panel, "Revisar venta")
    _click(panel, "Guardar venta")
    panel.selectbox(key="sale_action_1").select("Completada").run()
    panel.text_input(key="gross_sale_minor_1").input("175,50")
    _click(panel, "Guardar cambio")
    _click(panel, "Guardar cambio")  # la primera opción pasa a ser marcarla como cobrada
    (sale,) = inventory.list_sales(session, simulation=True)
    assert inventory.sale_realized_profit(sale) == 5550
    _go(panel, "Resumen")
    assert "55,50 €" in {m.value for m in panel.metric}


def test_real_purchase_closes_the_opportunity(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SIMULATION_MODE", "false")
    panel.run()
    assert ":blue-badge[MODO REAL]" in _badges(panel) and not panel.sidebar.warning
    assert any("nunca compra ni vende" in c.value for c in panel.caption)
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Oportunidades")
    demo = next(o for o in panel.selectbox(key="calc_variant").options if "DEMO-001" in o)
    panel.selectbox(key="calc_variant").select(demo)
    costs = {"calc_price": "120", "calc_inbound": "0", "calc_fee": "10", "calc_outbound": "7"}
    for key, value in costs.items():
        panel.text_input(key=key).input(value)
    _click(panel, "Calcular")
    _go(panel, "Operaciones")
    panel.selectbox(key="purchase_variant").select(demo)
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Pedida")
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    assert session.scalar(select(Opportunity)).status == "purchased"
    assert len(inventory.list_purchases(session, simulation=False)) == 1


def test_manual_price_fee_and_insufficient_data(panel: AppTest, session: Session) -> None:
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.commit()
    panel.run()
    _go(panel, "Producto")
    panel.text_input(key="obs_source").input("Anotado por mí")
    panel.selectbox(key="obs_type").select("Venta completada")
    panel.text_input(key="obs_price").input("180")
    _click(panel, "Guardar precio")
    observation = session.scalar(select(MarketObservation))
    assert (observation.price_minor, observation.region) == (18000, None)

    _go(panel, "Tarifas")
    panel.text_input(key="fee_marketplace").input("Mercado")
    panel.text_input(key="fee_region").input("ES")
    panel.text_input(key="fee_rate").input("9")
    panel.date_input(key="fee_verified").set_value(date.today())
    _click(panel, "Guardar tarifa")
    _go(panel, "Oportunidades")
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


def test_several_prices_are_pasted_at_once(panel: AppTest, session: Session) -> None:
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    _go(panel, "Producto")
    panel.text_area(key="paste_text_1").input("01/11/2025 180\n02/11/2025 mal")
    panel.text_input(key="paste_source").input("Mis ventas")
    next(b for b in panel.button if b.label == "Guardar precios").click().run()
    assert "ventas completadas o anuncios" in panel.error[0].value
    panel.selectbox(key="paste_type").select("Venta completada")
    next(b for b in panel.button if b.label == "Guardar precios").click().run()
    assert "Línea 2" in panel.error[0].value
    assert session.scalar(select(MarketObservation)) is None
    panel.text_area(key="paste_text_1").input("01/11/2025 180\n02/11/2025 185")
    _click(panel, "Guardar precios")
    assert ": 2." in panel.success[0].value
    assert session.scalar(select(func.count()).select_from(MarketObservation)) == 2
    _go(panel, "Oportunidades")
    assert "Ya tienes precios guardados" in _texts(panel)


def test_calculator_compares_fees_and_saves_nothing(panel: AppTest, session: Session) -> None:
    panel.run()
    _go(panel, "Calculadora")
    panel.text_input(key="quick_sale").input("200").run()
    (table,) = (t.value for t in panel.dataframe if "Marketplace" in t.value)
    assert set(table["Marketplace"]) == {"StockX (ES)", "GOAT (alias) (ES)", "Vinted (ES)"}
    for known in fees.KNOWN_FEES:  # las que el usuario retira no vuelven a salir solas
        fee = fees.create_fee_schedule(
            session, marketplace=known.marketplace, region="ES", fee_basis_points=0
        )
        fees.retire_fee_schedule(session, fee.id)
    session.commit()
    panel.run()
    assert "Falta la comisión" in _texts(panel)
    fees.create_fee_schedule(session, marketplace="Caro", region="ES", fee_basis_points=2000)
    session.commit()
    panel.text_input(key="quick_fee").input("10").run()
    (table,) = (t.value for t in panel.dataframe if "Marketplace" in t.value)
    assert list(table["Marketplace"]) == ["Comisión a mano", "Caro (ES)"]
    # 200 - 10 % - 3 % de reserva = 174, y 174 / 1,2 = 145
    assert table["Beneficio"].iloc[0] == "—"
    assert table["Compra máxima, sin perder"].iloc[0] == "174,00 €"
    assert table["Compra máxima, ROI del 20 %"].iloc[0] == "145,00 €"
    panel.text_input(key="quick_price").input("100").run()
    metrics = {m.label: m.value for m in panel.metric}
    assert (metrics["Beneficio estimado"], metrics["ROI estimado"]) == ("74,00 €", "74,00 %")
    for written, error in (("0", "positivo"), ("mucho", "numérico"), ("1.200", "ambiguo")):
        panel.text_input(key="quick_sale").input(written).run()
        assert not panel.exception and error in panel.error[0].value
    assert session.scalar(select(func.count()).select_from(Opportunity)) == 0


def test_sizes_are_converted_with_the_chart_of_the_brand(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Calculadora")
    panel.selectbox(key="size_value").select("42").run()
    assert panel.dataframe[0].value.to_dict("records") == [
        {"EU": "42", "US de hombre": "8.5", "US de mujer": "10", "UK": "7.5"}
    ]
    panel.selectbox(key="size_brand").select("New Balance").run()
    assert "US de mujer" not in panel.dataframe[0].value
    assert not panel.exception


def test_backtest_shows_the_small_sample_warning(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Backtesting")
    box = panel.selectbox(key="bt_variant")
    box.select(next(o for o in box.options if "DEMO-001" in o))
    for key, value in (("price", "120"), ("inbound", "0"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"bt_{key}").input(value)
    _click(panel, "Simular")
    warnings = " ".join(w.value for w in panel.warning)
    assert "FICTICIOS" in warnings and "Muestra insuficiente" in warnings
    assert "Error medio de precio" in {m.label for m in panel.metric}


def test_source_and_task_errors_are_visible(panel: AppTest, session: Session) -> None:
    now = datetime.now(UTC)
    session.add(
        Source(
            name="Fuente rota",
            source_type="marketplace",
            last_error_at=now,
            last_error_message="HTTP 503",
        )
    )
    session.add(TaskRun(task_key="recalculate", started_at=now, status="failed", message="Fallo X"))
    session.commit()
    panel.run()
    _go(panel, "Fuentes y sistema")
    assert "Fuente rota: HTTP 503" in [e.value for e in panel.error]
    tables = " ".join(frame.value.to_string() for frame in panel.dataframe)
    assert "Con errores" in tables and "Fallo X" in tables


def test_tasks_can_be_run_and_paused(panel: AppTest, session: Session) -> None:
    panel.run()
    _go(panel, "Fuentes y sistema")
    panel.selectbox(key="task").select("Recalcular oportunidades").run()
    _click(panel, "Ejecutar ahora")
    assert "0 oportunidades revisadas" in panel.success[0].value
    _click(panel, "Pausar las tareas no críticas")
    assert _metrics(panel)["Tareas no críticas"] == "En pausa"
    assert panel.button(key="run_task").disabled
    situations = _task_table(panel)["Situación"]
    # Con el worker detenido, las críticas no están en pausa, pero tampoco aparecen como activas.
    assert situations.pop("Pedidos sin actualizar") == ["Solo a mano"]
    assert situations.pop("Copia de seguridad") == ["Solo a mano"]
    assert set(map(tuple, situations.values())) == {("En pausa",)}
    _click(panel, "Reanudar las tareas no críticas")
    assert not panel.button(key="run_task").disabled


def test_backups_are_listed_and_can_be_downloaded(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Fuentes y sistema")
    assert "Todavía no hay ninguna copia automática." in [i.value for i in panel.info]
    panel.selectbox(key="task").select("Copia de seguridad").run()
    if confirm := [c for c in panel.checkbox if "onfirm" in c.label or "task" in (c.key or "")]:
        confirm[0].check().run()
    _click(panel, "Ejecutar ahora")
    assert "Copia verificada" in panel.success[0].value
    (table,) = (t.value for t in panel.dataframe if "Copia" in t.value)
    assert len(table) == 1
    assert [b.proto.label for b in panel.get("download_button")] == ["Descargar la última copia"]


def _task_table(panel: AppTest) -> dict[str, dict[str, object]]:
    table = next(t.value for t in panel.dataframe if "Próximo intento" in t.value)
    return table.set_index("Tarea").to_dict()


def test_limits_correction_and_history(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "10000")
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    _go(panel, "Operaciones")
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Recibida")
    _click(panel, "Revisar compra")
    assert "capital disponible" in panel.main.warning[0].value
    next(b for b in panel.button if b.label == "Guardar compra").click().run()
    assert "capital disponible" in panel.error[0].value
    panel.checkbox(key="purchase_ignore_limits").check()
    _click(panel, "Guardar compra")
    (purchase,) = inventory.list_purchases(session, simulation=True)
    _go(panel, "Resumen")
    assert "Error de integridad" in panel.error[0].value
    _go(panel, "Operaciones")
    prefix = f"fix_purchase_{purchase.id}"
    panel.text_input(key=f"{prefix}_unit_purchase_price_minor").input("90")
    next(b for b in panel.button if b.label == "Revisar corrección").click().run()
    assert "motivo" in panel.error[0].value
    panel.text_input(key=f"{prefix}_reason").input("Precio mal copiado")
    _click(panel, "Revisar corrección")
    assert _reviewed(panel)["Precio por unidad"] == "120,00 € → 90,00 €"
    _click(panel, "Guardar corrección")
    tables = " ".join(frame.value.to_string() for frame in panel.dataframe)
    assert "120,00 € → 90,00 €" in tables and "Precio mal copiado" in tables
    _go(panel, "Resumen")
    assert not panel.error and "10,00 €" in {m.value for m in panel.metric}


def test_filters_and_simulated_decision(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Oportunidades")
    box = panel.selectbox(key="calc_variant")
    box.select(next(o for o in box.options if "DEMO-001" in o))
    for key, value in (("price", "120"), ("inbound", "0"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"calc_{key}").input(value)
    _click(panel, "Calcular")
    _click(panel, "Compraría")
    panel.number_input(key="f_roi").set_value(9000).run()
    assert "Ninguna oportunidad cumple los filtros." in [i.value for i in panel.info]
    panel.number_input(key="f_roi").set_value(1).run()
    assert _listed(panel) == ["DEMO Marca Ficticia Zapatilla Ficticia Uno · EU 42 · DEMO-001"]
    _go(panel, "Backtesting")
    metrics = {m.label: m.value for m in panel.metric}
    assert (metrics["Evaluadas"], metrics["Pendientes"]) == ("0", "1")


def test_link_opens_the_product_sheet(panel: AppTest, session: Session) -> None:
    session.add_all([Product(brand="Otra", name="Uno"), Product(brand="Zeta", name="Dos")])
    session.commit()
    panel.query_params["producto"] = "2"
    panel.run()
    assert not panel.exception
    assert "Producto" in [t.value for t in panel.title]
    assert "Zeta Dos" in [s.value for s in panel.subheader]
    # La página se dibuja entera, incluidos los formularios del final.
    assert "Guardar producto" in [b.label for b in panel.button]
    # Después se puede elegir otro producto y el enlace lo sigue.
    panel.selectbox(key="product").set_value(1).run()
    assert not panel.exception
    assert "Otra Uno" in [s.value for s in panel.subheader]
    assert panel.query_params["producto"] == "1"


def test_unknown_product_in_the_link_is_explained(panel: AppTest, session: Session) -> None:
    session.add(Product(brand="Otra", name="Uno"))
    session.commit()
    panel.query_params["producto"] = "99"
    panel.run()
    assert not panel.exception
    assert "no existe" in panel.main.warning[0].value
    assert "Otra Uno" in panel.main.warning[0].value
    panel.run()
    assert not panel.main.warning


def _add_price(session: Session, variant: Variant, price: int, **values) -> None:
    fields = {
        "source": "Libreta",
        "observed_at": datetime.now(UTC) - timedelta(days=1),
        "observation_type": ObservationType.COMPLETED_SALE,
        "condition": Condition.NEW,
    }
    market_data.add_manual_observation(
        session, variant_id=variant.id, price_minor=price, **(fields | values)
    )


def test_prices_keep_currencies_types_and_variants_apart(panel: AppTest, session: Session) -> None:
    product = Product(brand="Marca", name="Modelo")
    small, big = (Variant(product=product, size=size, sku="SKU-9") for size in ("EU 41", "EU 42"))
    session.add_all([small, big])
    session.flush()
    _add_price(session, big, 10000)
    _add_price(session, big, 15000, observation_type=ObservationType.ASK)
    _add_price(session, big, 9000, observation_type=ObservationType.BID)
    _add_price(session, big, 20000, currency="USD")
    _add_price(session, big, 8000, observed_at=datetime.now(UTC) - timedelta(days=200))
    session.commit()
    panel.query_params["producto"] = str(product.id)
    panel.run()
    assert panel.selectbox(key="product").options == ["Marca Modelo · SKU-9"]
    assert "No hay precios de EU 41" in _texts(panel)

    panel.selectbox(key=f"sheet_variant_{product.id}").select(big.id).run()
    shown = _texts(panel)
    assert "Puntos en EUR: 3 (Venta completada: 2, Precio pedido: 1)" in shown
    assert "Pujas sin dibujar: 1" in shown
    panel.button_group(key="price_period").set_value("90 días").run()
    assert "Puntos en EUR: 2 (Venta completada: 1, Precio pedido: 1)" in _texts(panel)
    panel.button_group(key=f"sheet_currency_{big.id}").set_value("USD").run()
    assert "Puntos en USD: 1 (Venta completada: 1)" in _texts(panel)
    assert not panel.exception


def test_platforms_are_compared_by_size(panel: AppTest, session: Session, monkeypatch) -> None:
    product = Product(brand="Marca", name="Modelo")
    variant = Variant(product=product, size="US 9 M", sku="SKU-9")
    session.add(variant)
    session.flush()
    _add_price(session, variant, 20000, source="StockX")
    _add_price(session, variant, 21000, source="GOAT")
    _add_price(session, variant, 15000, source="StockX", observation_type=ObservationType.ASK)
    fees.create_fee_schedule(session, marketplace="StockX", region="EU", fee_basis_points=0)
    fees.create_fee_schedule(session, marketplace="GOAT", region="EU", fee_basis_points=1000)
    session.commit()
    panel.query_params["producto"] = str(product.id)
    panel.run()

    def row(column: str = "Diferencia") -> dict[str, str]:
        table = next(t.value for t in panel.dataframe if column in t.value)
        return table.iloc[0].to_dict()

    # «Todo» junta tipos distintos, cada uno en su columna y sin decir quién gana.
    assert row("GOAT · ventas") == {
        "Talla": "US 9 M · SKU-9",
        "Referencia": f"{Money(20500, 'EUR')} · ventas GOAT y StockX",
        "GOAT · ventas": str(Money(21000, "EUR")),
        "StockX · ventas": str(Money(20000, "EUR")),
        "StockX · pedido": str(Money(15000, "EUR")),
    }
    panel.button_group(key="compare_kind").set_value(comparison.PriceKind.SALES).run()
    sales = row()
    assert sales["Se vende más caro en"] == "GOAT"
    assert (sales["StockX"], sales["GOAT"], sales["Diferencia"]) == (
        str(Money(20000, "EUR")),
        str(Money(21000, "EUR")),
        str(Money(1000, "EUR")),
    )
    panel.toggle(key="compare_net").set_value(True).run()
    assert row()["Te queda más en"] == "StockX"
    assert row()["GOAT"] == str(Money(18900, "EUR"))
    panel.button_group(key="compare_kind").set_value(comparison.PriceKind.ASKS).run()
    assert row()["Más barato en"] == "—"  # solo StockX tiene precio pedido
    assert "Solo hay precios de StockX" in _texts(panel)
    assert "Ninguna plataforma conectada" in _texts(panel)

    class Shop(DemoConnector):
        @property
        def info(self):
            return replace(super().info, source_name="Tienda", source_type=SourceType.MARKETPLACE)

    monkeypatch.setattr(comparison_view, "build_connectors", lambda _: {"tienda": Shop()})
    panel.run()
    _click(panel, "Consultar Tienda")
    assert "Tienda: " in panel.success[0].value
    # La segunda vez manda el límite de frecuencia de la fuente.
    next(b for b in panel.button if b.label == "Consultar Tienda").click().run()
    assert "Límite de frecuencia" in panel.error[0].value
    assert not panel.exception
    assert not [b for b in panel.button if b.label == "Precio en directo"]

    asked = []

    class LiveShop(Shop):
        @property
        def info(self):
            return replace(
                super().info, source_name="Directo", key="live", by_variant=True, offers_live=True
            )

        def fetch(self, scope):
            asked.append(scope.live)
            return FetchResult(errors=[RowError(1, ("sin precio ahora",))])

    monkeypatch.setattr(comparison_view, "build_connectors", lambda _: {"live": LiveShop()})
    panel.run()
    _click(panel, "Consultar Directo")
    _click(panel, "Precio en directo")
    _click(panel, "Precio en directo")  # sin límite diario
    assert asked == [False, True, True]
    assert "sin precio ahora" in panel.success[0].value


def test_new_product_and_variant_stay_selected(panel: AppTest, session: Session) -> None:
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    _go(panel, "Producto")
    panel.text_input(key="product_brand").input("Zeta")
    panel.text_input(key="product_name").input("Dos")
    _click(panel, "Guardar producto")
    assert "Zeta Dos" in panel.success[0].value
    assert "Zeta Dos" in [s.value for s in panel.subheader]
    assert "no tiene tallas" in _texts(panel)
    assert "Guardar precio" not in [b.label for b in panel.button]
    assert panel.session_state["product_tabs"] == "Añadir datos"
    assert [e.label for e in panel.expander if e.proto.expanded] == ["Añadir una variante"]
    for size in ("EU 40", "EU 41"):
        panel.text_input(key="variant_size").input(size)
        _click(panel, "Guardar variante")
        assert panel.success[0].value == f"Variante guardada en Zeta Dos: {size}."
    assert "Se guarda en: Zeta Dos · EU 41" in [t.value for t in panel.text]
    assert [v.size for v in session.scalars(select(Variant).where(Variant.product_id == 2))] == [
        "EU 40",
        "EU 41",
    ]


def test_product_and_size_are_saved_in_one_step(panel: AppTest, session: Session) -> None:
    panel.run()
    _go(panel, "Producto")
    panel.text_input(key="product_brand").input("Zeta")
    panel.text_input(key="product_name").input("Dos")
    panel.text_input(key="product_sku").input("zd-1")
    next(b for b in panel.button if b.label == "Guardar producto").click().run()
    assert "escribe también la talla" in panel.error[0].value
    panel.text_input(key="product_size").input("42")
    _click(panel, "Guardar producto")
    assert "Zeta Dos, talla EU 42" in panel.success[0].value
    variant = session.scalar(select(Variant))
    assert (variant.size, variant.sku) == ("EU 42", "ZD-1")
    assert [e.label for e in panel.expander if e.proto.expanded] == ["Pegar varios precios"]
    # Otra talla del mismo producto, con la numeración de la caja.
    panel.text_input(key="variant_size").input("9,5")
    panel.selectbox(key="variant_system").select("US M")
    _click(panel, "Guardar variante")
    assert "US 9.5 M" in panel.success[0].value


def test_csv_is_previewed_before_saving(panel: AppTest, session: Session) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    valid = (fixtures / "observaciones_validas.csv").read_bytes()

    def upload(content: bytes) -> dict[str, str]:
        panel.file_uploader[0].upload("precios.csv", content, "text/csv").run()
        assert not panel.exception
        return {m.label: m.value for m in panel.metric if m.label.startswith("Filas")}

    def saved() -> int:
        return session.scalar(select(func.count()).select_from(MarketObservation))

    panel.run()
    _go(panel, "Producto")
    assert upload(valid) == {"Filas válidas": "3", "Filas rechazadas": "0"}
    assert "Todavía no se ha guardado nada" in _texts(panel)
    assert saved() == 0 and session.scalar(select(Product)) is None
    _click(panel, "Importar filas válidas (3)")
    assert "Importadas: 3" in panel.success[0].value
    assert saved() == 3

    # El mismo archivo otra vez: todo son duplicados y no hay nada que importar.
    assert upload(valid) == {"Filas válidas": "0", "Filas rechazadas": "3"}
    assert "import_csv" not in [b.key for b in panel.button]
    rejected = next(t.value for t in panel.dataframe if "Motivo" in t.value)
    assert "duplicada" in rejected["Motivo"][0]

    upload((fixtures / "observaciones_con_errores.csv").read_bytes())
    assert "no se guardarán" in panel.main.warning[0].value
    for content, reason in ((b"a,b\n1,2\n", "faltan columnas"), (b"\x81", "UTF-8")):
        assert upload(content) == {}
        assert reason in panel.error[0].value
    assert saved() == 3


def test_last_product_is_remembered_between_pages(panel: AppTest, session: Session) -> None:
    session.add_all([Product(brand="Otra", name="Uno"), Product(brand="Zeta", name="Dos")])
    session.commit()
    panel.query_params["producto"] = "2"
    panel.run()
    _go(panel, "Inventario")
    panel.query_params.clear()  # es lo que hace el navegador al cambiar de página
    _go(panel, "Producto")
    assert "Zeta Dos" in [s.value for s in panel.subheader]


def test_header_names_the_origin_of_the_data(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Resumen")
    assert ":yellow-badge[DEMO]" in _badges(panel)
    assert "a una fuente real:** ninguna." in _texts(panel)
    assert any(c.value.startswith("Último precio guardado: ") for c in panel.caption)


def test_previous_version_can_be_upgraded_from_the_panel(tmp_path: Path, monkeypatch) -> None:
    url = f"sqlite:///{tmp_path / 'antigua.db'}"
    config = Config(str(SCRIPT.parents[2] / "alembic.ini"))
    config.attributes.update(db_url=url, configure_logger=False)
    command.upgrade(config, "0003")
    monkeypatch.setenv("DATABASE_URL", url)
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert "init_db.py" in panel.error[0].value
    _click(panel, "Copiar y actualizar la base de datos")
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_published_app_upgrades_its_database_alone(tmp_path: Path, monkeypatch) -> None:
    url = f"sqlite:///{tmp_path / 'antigua.db'}"
    config = Config(str(SCRIPT.parents[2] / "alembic.ini"))
    config.attributes.update(db_url=url, configure_logger=False)
    command.upgrade(config, "0003")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(access, "on_community_cloud", lambda: True)
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    assert not panel.exception and not panel.error and panel.metric
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1
    panel.run()
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_password_protects_every_page(panel: AppTest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DASHBOARD_PASSWORD", "una-clave-larga")
    monkeypatch.setattr(access, "FAILURE_DELAY_SECONDS", 0)
    panel.run()
    assert not panel.exception and not panel.title and not panel.metric
    panel.text_input(key="password").input("otra")
    next(b for b in panel.button if b.label == "Entrar").click().run()
    assert "incorrecta" in panel.error[0].value and not panel.title
    panel.text_input(key="password").input("una-clave-larga")
    _click(panel, "Entrar")
    assert [t.value for t in panel.title] == ["Resumen"]


def test_exposed_panel_warns_and_hides_real_data(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access, "is_local_host", lambda _host: False)
    panel.run()
    assert "DASHBOARD_PASSWORD" in panel.main.warning[0].value and panel.metric
    monkeypatch.setenv("SIMULATION_MODE", "false")
    get_settings.cache_clear()
    panel.run()
    assert "DASHBOARD_PASSWORD" in panel.error[0].value
    assert not panel.metric and not panel.title


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("localhost:8501", True),
        ("127.0.0.1:8501", True),
        ("[::1]:8501", True),
        ("[::1]", True),
        ("resellbot.streamlit.app", False),
        ("localhost.example.com", False),
        ("192.168.1.20:8501", False),
    ],
)
def test_local_hosts(host: str, local: bool) -> None:
    assert access.is_local_host(host) is local


@pytest.mark.parametrize(
    ("address", "cloud"),
    [
        ("resellbot.streamlit.app", True),
        ("https://resellbot.streamlit.app/inventario", True),
        ("localhost:8501", False),
        ("http://127.0.0.1:8501", False),
        ("https://example.com/?x=.streamlit.app", False),
        (None, False),
    ],
)
def test_cloud_addresses(address: str | None, cloud: bool) -> None:
    assert access.is_cloud_address(address) is cloud


@pytest.mark.parametrize("simulation", ["true", "false"])
def test_published_app_never_invites_real_data(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch, simulation: str
) -> None:
    monkeypatch.setenv("SIMULATION_MODE", simulation)
    monkeypatch.setattr(access, "is_cloud_address", lambda _address: True)
    panel.run()
    for page in ("Resumen", "Operaciones", "Fuentes y sistema"):
        _go(panel, page)
        assert any("se pierde cuando se reinicia" in w.value for w in panel.main.warning)
        assert not any("cámbialo en «Ajustes»" in c.value for c in panel.caption)
    assert any("no puede funcionar" in c.value for c in panel.caption)


def test_invalid_settings_are_explained_without_secrets(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:token-secreto")
    panel.run()
    shown = " ".join(e.value for e in (*panel.error, *panel.markdown))
    assert not panel.exception
    assert "TELEGRAM_CHAT_ID" in shown and "token-secreto" not in shown


def test_suspended_source_and_blocked_telegram_can_be_resumed(
    panel: AppTest, session: Session
) -> None:
    now = datetime.now(UTC)
    source = Source(
        name="Fuente rota",
        source_type="marketplace",
        last_error_at=now,
        last_error_message="HTTP 403",
        last_error_kind="permission",
        suspended_at=now,
    )
    session.add(source)
    flags.block_telegram(session, "Telegram rechazó el mensaje (HTTP 401)")
    session.commit()
    panel.run()
    _go(panel, "Fuentes y sistema")
    errors = " ".join(e.value for e in panel.error)
    assert "HTTP 401" in errors and "Permiso o autorización: HTTP 403" in errors
    next(b for b in panel.button if b.label == "Volver a usar Telegram").click().run()
    next(b for b in panel.button if b.label == "Reactivar Fuente rota").click().run()
    session.expire_all()
    assert source.suspended_at is None and flags.telegram_block(session) is None


def test_estimated_and_realized_profit_side_by_side(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Producto")
    _click(panel, "Cargar datos de esta fuente")
    _go(panel, "Oportunidades")
    box = panel.selectbox(key="calc_variant")
    demo = next(o for o in box.options if "DEMO-001" in o)
    box.select(demo)
    for key, value in (("price", "120"), ("inbound", "0"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"calc_{key}").input(value)
    _click(panel, "Calcular")
    _go(panel, "Operaciones")
    panel.selectbox(key="purchase_variant").select(demo)
    panel.text_input(key="purchase_price").input("120")
    panel.selectbox(key="purchase_status").select("Recibida")
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    panel.text_input(key="sale_gross").input("130")
    panel.checkbox(key="sale_settled").check()
    next(b for b in panel.button if b.label == "Revisar venta").click().run()
    assert "el estado debe ser «Completada»" in panel.error[0].value
    panel.selectbox(key="sale_status").select("Completada")
    _click(panel, "Revisar venta")
    _click(panel, "Guardar venta")
    metrics = {m.label: m.value for m in panel.metric}
    assert metrics["Beneficio realizado"] == "10,00 €"
    assert metrics["Ventas por debajo de lo estimado"] == "1 de 1"


def _texts(panel: AppTest) -> str:
    main = panel.main
    return "\n".join(e.value for e in (*main.markdown, *main.caption, *main.info))


def test_summary_without_data_offers_only_the_actions_that_work(panel: AppTest) -> None:
    panel.run()
    metrics = {m.label: m.value for m in panel.metric}
    assert metrics["Beneficio realizado"] == "Sin ventas"
    assert metrics["Unidades en stock"] == "0"
    assert {b.label: b.disabled for b in panel.main.button} == {
        "Añadir producto": False,
        "Importar CSV": False,
        "Registrar compra": True,
        "Añadir lanzamiento": True,
    }
    shown = _texts(panel)
    assert "Empieza por añadir un producto" in shown
    assert "**Precios reales:** ninguno todavía." in shown


def test_summary_keeps_currencies_and_unrealized_money_apart(
    panel: AppTest, session: Session
) -> None:
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.flush()
    day = datetime(2026, 1, 1, tzinfo=UTC)
    for currency, price, settled in (
        ("EUR", 15000, day),
        ("USD", 13000, day),
        ("EUR", 11200, None),
    ):
        inventory.create_purchase(
            session,
            variant_id=variant.id,
            quantity=2,
            unit_purchase_price_minor=10000,
            status=PurchaseStatus.RECEIVED,
            purchase_at=day,
            currency=currency,
            simulation=True,
        )
        session.flush()
        inventory.create_sale(
            session,
            inventory_lot_id=max(x.id for x in inventory.list_lots(session, simulation=True)),
            quantity=1,
            gross_sale_minor=price,
            status=SaleStatus.COMPLETED,
            sold_at=day,
            settled_at=settled,
            simulation=True,
        )
    session.commit()
    panel.run()
    metrics = {m.label: m.value for m in panel.metric}
    assert metrics["Beneficio realizado (EUR)"] == metrics["Beneficio (EUR)"] == "50,00 €"
    assert metrics["Beneficio realizado (USD)"] == metrics["Beneficio (USD)"] == "30,00 USD"
    assert metrics["Unidades en stock"] == "3"
    shown = _texts(panel)
    assert "Beneficio cuando se cobre: 12,00 €" in shown
    assert "No incluye lo comprometido en USD." in shown
    assert "NO REALIZADO" in shown and "COBRADO (SIMULADO)" in shown
    assert not any("stimado" in m.label for m in panel.metric)


@pytest.mark.parametrize(
    ("action", "page", "form"),
    [
        ("Añadir producto", "Producto", "Añadir un producto"),
        ("Importar CSV", "Producto", "Importar un CSV"),
        ("Registrar compra", "Operaciones", "Registrar una compra"),
        ("Añadir lanzamiento", "Lanzamientos", "Añadir una fuente"),
    ],
)
def test_quick_actions_open_a_real_form(
    panel: AppTest, session: Session, action: str, page: str, form: str
) -> None:
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    _click(panel, action)
    assert [t.value for t in panel.title] == [page]
    assert [e.label for e in panel.expander if e.proto.expanded] == [form]
    if page == "Producto":
        assert "«Añadir datos»" in panel.info[0].value
        assert panel.session_state["product_tabs"] == "Añadir datos"


def test_summary_lists_only_confirmed_drops(panel: AppTest, session: Session) -> None:
    product = Product(brand="Marca", name="Modelo")
    session.add(product)
    source = drops.create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    session.flush()
    for name, status in (("rumor", ReleaseStatus.RUMOR), ("bueno", ReleaseStatus.CONFIRMED)):
        drops.create_drop(
            session,
            product_id=product.id,
            source_id=source.id,
            release_status=status,
            release_at=datetime(2099, 1, 1 if name == "rumor" else 2, 12, tzinfo=UTC),
        )
    session.commit()
    panel.run()
    (table,) = panel.dataframe
    assert list(table.value["Fecha"]) == ["02/01/2099 13:00"]
    assert "Con fecha pero sin confirmar: 1." in _texts(panel)


def _mark(panel: AppTest, row: int) -> None:
    """Marca una fila de la tabla de oportunidades, como un clic en el navegador."""
    key = next(k for t in panel.dataframe if (k := t.key) and k.startswith("opportunity_"))
    panel.session_state[key] = {"selection": {"rows": [row], "columns": [], "cells": []}}
    panel.run()
    assert not panel.exception


def _opened(panel: AppTest) -> list[str]:
    """Nombre del producto del detalle abierto."""
    return [s.value for s in panel.subheader if s.value != "Calcular oportunidad"]


def _add_opportunities(session: Session) -> None:
    now = datetime.now(UTC)
    for brand, sale, days in (("Alfa", 20000, 2), ("Beta", 30000, 40), ("Gamma", 15000, 5)):
        variant = Variant(product=Product(brand=brand, name="Modelo"), size=f"EU {sale // 1000}")
        source = Source(name=f"Fuente {brand}", source_type="manual_import")
        session.add_all([variant, source])
        session.flush()
        for extra in range(4):
            session.add(
                MarketObservation(
                    variant=variant,
                    source=source,
                    observed_at=now - timedelta(days=days + extra),
                    price_minor=sale,
                    currency="EUR",
                    observation_type="completed_sale",
                    condition="new",
                )
            )
        session.flush()
        opportunities.calculate_opportunity(
            session, variant.id, AcquisitionCosts(10000, 0, 0, 0), SellingCosts(1000, 0, 500, 0)
        )
    session.commit()


def test_opportunities_are_sorted_filtered_and_cleared(panel: AppTest, session: Session) -> None:
    _add_opportunities(session)
    panel.run()
    _go(panel, "Oportunidades")
    panel.checkbox(key="include_closed").check().run()

    def brands() -> list[str]:
        return [name.split()[0] for name in _listed(panel)]

    panel.selectbox(key="order").select(OpportunityOrder.CONSERVATIVE_PROFIT).run()
    assert brands() == ["Beta", "Alfa", "Gamma"]
    panel.selectbox(key="order").select(OpportunityOrder.DATA_AGE).run()
    assert brands() == ["Alfa", "Gamma", "Beta"]

    panel.multiselect(key="f_brand").set_value(["Alfa", "Beta"]).run()
    assert brands() == ["Alfa", "Beta"]
    panel.selectbox(key="f_age").select(30).run()
    assert brands() == ["Alfa"]
    assert "Filtros activos: Marca: Alfa, Beta · Datos de hasta 30 días" in [
        t.value for t in panel.text
    ]
    panel.selectbox(key="f_data").select(True).run()
    assert "Ninguna oportunidad cumple los filtros." in [i.value for i in panel.info]

    _click(panel, "Limpiar filtros")
    assert brands() == ["Alfa", "Gamma", "Beta"]
    assert next(b for b in panel.button if b.label == "Limpiar filtros").disabled
    assert not any(t.value.startswith("Filtros activos") for t in panel.text)


def test_detail_stays_on_the_same_opportunity(panel: AppTest, session: Session) -> None:
    _add_opportunities(session)
    panel.run()
    _go(panel, "Oportunidades")
    panel.checkbox(key="include_closed").check().run()
    panel.selectbox(key="order").select(OpportunityOrder.CONSERVATIVE_PROFIT).run()
    assert _opened(panel) == []
    _mark(panel, 1)
    assert _opened(panel) == ["Alfa Modelo"]
    # Al ordenar y filtrar, Alfa cambia de fila, pero el detalle sigue siendo el suyo.
    panel.selectbox(key="order").select(OpportunityOrder.DATA_AGE).run()
    assert _opened(panel) == ["Alfa Modelo"]
    panel.multiselect(key="f_brand").set_value(["Alfa"]).run()
    assert _opened(panel) == ["Alfa Modelo"]
    _click(panel, "Cerrar detalle")
    assert _opened(panel) == [] and panel.multiselect(key="f_brand").value == ["Alfa"]


def test_status_can_be_changed_and_recovered(panel: AppTest, session: Session) -> None:
    _add_opportunities(session)
    panel.run()
    _go(panel, "Oportunidades")
    panel.multiselect(key="f_brand").set_value(["Beta"]).run()
    _mark(panel, 0)
    # Beta tiene pocas ventas y las últimas son de hace más de 30 días.
    (warning,) = [w.value for w in panel.main.warning]
    assert "Pocas ventas comparables: 4." in warning and "de hace 40 días" in warning
    beta = session.scalar(select(Opportunity).join(Variant).join(Product).filter_by(brand="Beta"))
    _click(panel, "Descartar")
    session.refresh(beta)
    assert beta.status == "dismissed" and _listed(panel) == []
    panel.checkbox(key="include_closed").check().run()
    _mark(panel, 0)
    _click(panel, "Recuperar en seguimiento")
    session.refresh(beta)
    assert beta.status == "watch"
    assert not inventory.list_purchases(session, simulation=True)


def _reviewed(panel: AppTest) -> dict[str, str]:
    (summary,) = (t.value for t in panel.table)
    return dict(zip(summary["Dato"], summary["Valor"], strict=True))


def test_purchase_is_reviewed_before_saving(panel: AppTest, session: Session) -> None:
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    panel.run()
    _go(panel, "Operaciones")
    panel.number_input(key="purchase_quantity").set_value(3)
    panel.text_input(key="purchase_price").input("33")
    panel.text_input(key="purchase_inbound").input("1")
    panel.text_input(key="purchase_retailer").input("Tienda X")
    panel.date_input(key="purchase_day").set_value(date(2026, 1, 15))
    panel.selectbox(key="purchase_status").select("Recibida")
    _click(panel, "Revisar compra")
    facts = _reviewed(panel)
    assert (facts["Coste total"], facts["Modo"]) == ("100,00 €", "SIMULADA")
    assert facts["Coste real por unidad"] == "1 a 33,34 € y 2 a 33,33 €"
    assert facts["Fecha"] == "15/01/2026 12:00"
    assert not inventory.list_purchases(session, simulation=True)

    # Volver conserva lo escrito.
    _click(panel, "Volver a editar")
    assert panel.text_input(key="purchase_price").value == "33"
    assert panel.text_input(key="purchase_retailer").value == "Tienda X"
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    (purchase,) = inventory.list_purchases(session, simulation=True)
    assert inventory.purchase_total_cost(purchase) == 10000
    assert sorted((x.quantity_available, x.unit_cost_basis_minor) for x in purchase.lots) == [
        (1, 3334),
        (2, 3333),
    ]
    # Después de guardar, el formulario queda vacío y otra compra igual es otra compra.
    assert panel.text_input(key="purchase_price").value == ""


def test_status_forms_follow_what_was_just_registered(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    panel.run()
    _go(panel, "Operaciones")
    received = inventory.list_purchases(session, simulation=True)[-1]
    panel.selectbox(key="move_purchase").select(received.id).run()
    panel.text_input(key="purchase_price").input("10")
    _click(panel, "Revisar compra")
    _click(panel, "Guardar compra")
    newest = inventory.list_purchases(session, simulation=True)[0]
    chosen = panel.selectbox(key="move_purchase")
    assert newest.id != received.id and chosen.value == newest.id
    # Con el estado a la vista se distingue la planeada de las ya recibidas.
    assert any(o.startswith(f"{newest.id} · ") and o.endswith("Planeada") for o in chosen.options)
    panel.text_input(key="sale_gross").input("90")
    _click(panel, "Revisar venta")
    _click(panel, "Guardar venta")
    sale = inventory.list_sales(session, simulation=True)[0]
    assert panel.selectbox(key="move_sale").value == sale.id


def _add_lot(session: Session, size: str, days: int, quantity: int, price: int, **values) -> int:
    variant = Variant(product=Product(brand=f"Marca {size[-2:]}", name="Modelo"), size=size)
    session.add(variant)
    session.flush()
    purchase = inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=quantity,
        unit_purchase_price_minor=price,
        purchase_at=datetime.now(UTC) - timedelta(days=days),
        status=PurchaseStatus.RECEIVED,
        simulation=True,
        **values,
    )
    session.flush()
    return purchase.lots[0].id


def _lots(panel: AppTest):
    return next(t.value for t in panel.dataframe if "Lote" in t.value)


@pytest.fixture
def stock(session: Session) -> dict[str, int]:
    lots = {
        "nuevo": _add_lot(session, "EU 40", 30, 1, 9000),
        "viejo": _add_lot(session, "EU 41", 91, 5, 2000),
        "dolares": _add_lot(session, "EU 42", 60, 2, 3000, currency="USD"),
    }
    for quantity, status in ((3, SaleStatus.LISTED), (1, SaleStatus.SOLD_PENDING)):
        inventory.create_sale(
            session,
            inventory_lot_id=lots["viejo"],
            quantity=quantity,
            gross_sale_minor=9000,
            status=status,
            simulation=True,
        )
    session.commit()
    return lots


def test_inventory_matches_the_service_and_keeps_currencies_apart(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    panel.run()
    _go(panel, "Inventario")
    metrics = [(m.label, m.value) for m in panel.metric]
    eur, usd = inventory.inventory_summary(session, simulation=True)
    assert (eur.units_in_stock, eur.stock_cost_minor) == (5, 17000)
    assert metrics == [
        ("Unidades en stock", "5"),
        ("Coste del stock", "170,00 €"),
        ("Coste con más de 90 días", "80,00 €"),
        ("Unidades sin anunciar", "2"),
        ("Ventas sin liquidar", "1"),
        ("Unidades en stock", str(usd.units_in_stock)),
        ("Coste del stock", "60,00 USD"),
        ("Coste con más de 90 días", "0,00 USD"),
        ("Unidades sin anunciar", "2"),
        ("Ventas sin liquidar", "0"),
    ]
    ages = panel.dataframe[0].value
    assert list(ages["Unidades"]) == [1, 2, 0, 4]
    assert list(ages["Coste (EUR)"]) == ["90,00 €", "0,00 €", "0,00 €", "80,00 €"]
    assert list(ages["Coste (USD)"]) == ["0,00 USD", "60,00 USD", "0,00 USD", "0,00 USD"]


def test_inventory_is_sorted_and_filtered_without_changing_it(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    before = inventory.inventory_summary(session, simulation=True)
    panel.run()
    _go(panel, "Inventario")
    new, old, usd = stock["nuevo"], stock["viejo"], stock["dolares"]
    assert list(_lots(panel)["Lote"]) == [old, usd, new]
    order = panel.selectbox(key="lot_order")
    order.set_value("Mayor coste por unidad").run()
    assert list(_lots(panel)["Lote"]) == [new, old, usd]  # cada moneda, por separado
    order.set_value("Más unidades disponibles").run()
    assert list(_lots(panel)["Lote"]) == [old, usd, new]

    panel.selectbox(key="lot_state").set_value("Con unidades anunciadas").run()
    assert list(_lots(panel)["Lote"]) == [old]
    panel.multiselect(key="lot_age").select("0–30 días").run()
    assert "Ningún lote cumple los filtros." in _texts(panel)
    _click(panel, "Limpiar filtros")
    panel.multiselect(key="lot_size").select("EU 42").run()
    assert list(_lots(panel)["Lote"]) == [usd]
    assert "Se muestran 1 de 3 lotes. Unidades: 2. Coste: 60,00 USD." in _texts(panel)
    session.expire_all()
    assert inventory.inventory_summary(session, simulation=True) == before


def _open_lot(panel: AppTest, stock: dict[str, int]) -> None:
    panel.run()
    _go(panel, "Inventario")
    _open_row(panel, f"lot_0_{stock['viejo']}_{stock['dolares']}_{stock['nuevo']}")


def test_lot_detail_tells_listed_from_sold_and_opens_the_operation(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    _open_lot(panel, stock)
    metrics = {m.label: m.value for m in panel.metric}
    assert (metrics["Disponibles"], metrics["De ellas, sin anunciar"]) == ("4", "1")
    assert (metrics["Anunciadas (sin vender)"], metrics["Vendidas"]) == ("3", "1")
    _click(panel, "Registrar anuncio o venta")
    assert [t.value for t in panel.title] == ["Operaciones"]
    assert panel.session_state["operations_tabs"] == "Ventas"
    assert panel.selectbox(key="sale_lot").value == stock["viejo"]
    assert [e.label for e in panel.expander if e.proto.expanded] == [
        "Registrar un anuncio o una venta"
    ]

    _open_lot(panel, stock)
    _click(panel, "Actualizar la venta 1")
    assert panel.selectbox(key="move_sale").value == 1

    _open_lot(panel, stock)
    _click(panel, "Ver ficha del producto")
    assert "Marca 41 Modelo" in [s.value for s in panel.subheader]


def test_lot_detail_shows_the_lowest_price_worth_accepting(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    for name, points in (("Caro", 2000), ("Barato", 1000)):
        fees.create_fee_schedule(session, marketplace=name, region="ES", fee_basis_points=points)
    session.commit()
    _open_lot(panel, stock)
    panel.text_input(key="sell_shipping").input("5").run()
    panel.number_input(key="sell_roi").set_value(50).run()
    assert not panel.exception
    (table,) = (t.value for t in panel.dataframe if "Para no perder dinero" in t.value)
    # 20 € de coste y 5 € de envío entre el 87 % que queda tras la comisión y la reserva.
    assert list(table["Marketplace"]) == ["Barato (ES)", "Caro (ES)"]
    assert list(table["Para no perder dinero"]) == ["28,73 €", "32,46 €"]
    assert table["Para un ROI del 50 %"][0] == "40,23 €"


def test_watch_the_sale_price_from_the_stock(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    variant = session.get(InventoryLot, stock["viejo"]).variant_id
    _open_lot(panel, stock)
    panel.text_input(key=f"lot_watch_above_{variant}").input("150,50")
    _click(panel, "Guardar aviso")
    watch = session.scalar(select(PriceWatch))
    assert (watch.variant_id, watch.direction, watch.target_minor) == (variant, "above", 150_50)
    panel.text_input(key=f"lot_watch_above_{variant}").input("")
    _click(panel, "Guardar aviso")
    assert session.scalar(select(func.count(PriceWatch.id))) == 0


def test_open_lot_survives_filters_order_and_a_page_change(
    panel: AppTest, stock: dict[str, int]
) -> None:
    _open_lot(panel, stock)

    def opened() -> list[str]:
        return [t.value for t in panel.text if t.value.startswith("Lote: ")]

    (detail,) = opened()
    panel.selectbox(key="lot_order").select(LotOrder.UNIT_COST).run()
    assert opened() == [detail]
    panel.selectbox(key="lot_state").select("Con unidades sin anunciar").run()
    assert opened() == [detail]
    _go(panel, "Tarifas")
    _go(panel, "Inventario")
    assert opened() == [detail]
    assert panel.selectbox(key="lot_order").value == LotOrder.UNIT_COST
    assert panel.selectbox(key="lot_state").value == "Con unidades sin anunciar"


def test_filters_survive_a_page_change_and_can_still_be_cleared(
    panel: AppTest, session: Session
) -> None:
    _add_opportunities(session)
    panel.run()
    _go(panel, "Oportunidades")
    panel.multiselect(key="f_brand").set_value(["Alfa"]).run()
    panel.slider(key="f_score").set_value(5).run()
    panel.number_input(key="f_roi").set_value(1).run()
    panel.checkbox(key="include_closed").check().run()
    shown = _listed(panel)
    for other in ("Tarifas", "Inventario", "Oportunidades"):
        _go(panel, other)
    panel.run()
    assert _listed(panel) == shown
    assert panel.multiselect(key="f_brand").value == ["Alfa"]
    assert panel.slider(key="f_score").value == 5
    assert panel.number_input(key="f_roi").value == 1
    assert panel.checkbox(key="include_closed").value
    panel.button(key="clear_filters").click().run()
    assert panel.multiselect(key="f_brand").value == []
    assert panel.slider(key="f_score").value == 0


def test_a_remembered_filter_whose_value_is_gone_is_forgotten(
    panel: AppTest, session: Session
) -> None:
    _add_opportunities(session)
    panel.run()
    _go(panel, "Oportunidades")
    panel.multiselect(key="f_brand").set_value(["Alfa"]).run()
    _go(panel, "Tarifas")
    alfa = session.scalar(select(Product).filter_by(brand="Alfa"))
    alfa.brand = "Gama"
    session.commit()
    _go(panel, "Oportunidades")
    assert panel.multiselect(key="f_brand").value == []
    assert len(_listed(panel)) > 1


def test_inventory_export_has_only_the_filtered_lots(
    panel: AppTest, stock: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    files = []
    monkeypatch.setattr(
        "streamlit.download_button", lambda _label, data, name, *_a, **_k: files.append(data)
    )
    panel.run()
    _go(panel, "Inventario")
    panel.multiselect(key="lot_size").select("EU 42").run()
    header, *rows = csv.DictReader(files[-1].decode("utf-8-sig").splitlines(), delimiter=";").reader
    (row,) = [dict(zip(header, values, strict=True)) for values in rows]
    assert (row["disponibles"], row["coste_del_lote"], row["moneda"]) == ("2", "60,00", "USD")
    assert row["modo"] == "SIMULADA"


def test_ad_is_prepared_from_the_inventory(panel: AppTest, session: Session) -> None:
    variant = Variant(
        product=Product(brand="Nike", name="Dunk Low"), size="EU 42", sku="DD1391-100"
    )
    session.add(variant)
    session.flush()
    inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10_000,
        status=PurchaseStatus.RECEIVED,
        simulation=True,
    )
    session.commit()
    panel.run()
    _go(panel, "Vender")
    assert "Escribe lo que te costó" in _texts(panel) and not panel.code
    panel.text_input(key="ad_extra").input("De otro producto").run()
    panel.session_state["open_lot"] = session.scalars(select(InventoryLot.id)).one()
    _go(panel, "Inventario")
    _click(panel, "Preparar el anuncio")
    assert [t.value for t in panel.title] == ["Vender"]
    assert panel.code[0].value == "Nike Dunk Low, talla EU 42, nuevo"
    assert "EU 42 (US 8.5 de hombre, UK 7.5)" in panel.code[1].value
    assert "De otro producto" not in panel.code[1].value
    # Vinted no cobra: 100 / 0,97 = 103,09; con 20 € de beneficio, 123,71 y se pide 124
    panel.text_input(key="ad_wanted").input("20").run()
    metrics = {m.label: m.value for m in panel.metric}
    assert metrics == {"Pide al menos": "124,00 €", "No bajes de": "103,09 €"}
    panel.text_input(key="ad_offer").input("95").run()
    assert "pierdes dinero" in panel.error[0].value
    panel.text_input(key="ad_offer").input("0").run()
    assert "mayor que cero" in panel.error[0].value
    panel.text_input(key="ad_offer").input("110").run()
    assert "Te quedarían 6,70 €" in panel.success[0].value
    panel.segmented_control(key="ad_condition").set_value(Condition.USED).run()
    assert "cuenta cómo está" in panel.error[0].value
    assert not panel.exception


def test_empty_inventory_leads_to_what_is_missing(panel: AppTest, session: Session) -> None:
    panel.run()
    _go(panel, "Inventario")
    assert _links(panel) == ["Abrir Producto"]
    session.add(Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42"))
    session.commit()
    _go(panel, "Inventario")
    _click(panel, "Registrar compra")
    assert [e.label for e in panel.expander if e.proto.expanded] == ["Registrar una compra"]
    _go(panel, "Inventario")
    _click(panel, "Apuntar lo que ya tengo")
    assert "Apuntar varias compras de una lista" in [
        e.label for e in panel.expander if e.proto.expanded
    ]


def test_closing_an_operation_needs_confirmation(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    panel.run()
    _go(panel, "Operaciones")
    purchase = inventory.list_purchases(session, simulation=True)[-1]
    panel.selectbox(key="move_purchase").select(purchase.id).run()
    assert "Recibida → Devuelta" in _texts(panel)
    assert panel.button(key="move_purchase_button").disabled
    panel.checkbox(key=f"confirm_purchase_{purchase.id}_returned").check().run()
    _click(panel, "Cambiar estado")
    session.expire_all()
    assert purchase.status == PurchaseStatus.RETURNED

    # Cancelar una venta pendiente devuelve su unidad al stock.
    panel.selectbox(key="move_sale").select(2).run()
    panel.selectbox(key="sale_action_2").select("Cancelada").run()
    assert panel.button(key="move_sale_button").disabled
    panel.checkbox(key="confirm_sale_2_cancelled").check().run()
    _click(panel, "Guardar cambio")
    session.expire_all()
    lots = {lot.id: lot for lot in inventory.list_lots(session, simulation=True)}
    assert lots[stock["viejo"]].quantity_available == 5


def _open_row(panel: AppTest, key: str) -> None:
    panel.session_state[key] = {"selection": {"rows": [0], "columns": [], "cells": []}}
    panel.run()
    assert not panel.exception


def test_unsettled_sales_are_apart_and_open_with_their_history(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    panel.run()
    _go(panel, "Operaciones")
    metrics = {m.label: m.value for m in panel.metric}
    assert metrics["Ventas pendientes de cobro"] == "1"
    assert metrics["Resultado si se cobran (EUR)"] == "70,00 €"
    table = next(t.value for t in panel.dataframe if "Cobro" in t.value)
    assert list(table["Cobro"]) == ["Pendiente de cobro", "—"]
    assert list(table["Beneficio realizado"]) == ["—", "—"]

    panel.toggle(key="only_waiting").set_value(True).run()
    _open_row(panel, "sales_0_2")
    assert {m.label: m.value for m in panel.metric}["Beneficio realizado"] == "Todavía no"
    _click(panel, "Actualizar esta venta")
    assert panel.selectbox(key="move_sale").value == 2
    _click(panel, "Guardar cambio")  # la primera opción es completarla
    assert any("sin completar → Completada" in t.value.to_string() for t in panel.dataframe)
    _click(panel, "Corregir un dato")
    assert panel.session_state["operations_tabs"] == "Corregir"
    assert panel.selectbox(key="correct_record").value == ("sale", 2)


def test_listing_does_not_take_stock_nor_accept_a_sale_date(
    panel: AppTest, session: Session, stock: dict[str, int]
) -> None:
    panel.run()
    _go(panel, "Operaciones")
    panel.selectbox(key="sale_lot").select(stock["nuevo"])
    panel.text_input(key="sale_gross").input("120")
    panel.date_input(key="sale_day").set_value(date(2026, 1, 15))
    next(b for b in panel.button if b.label == "Revisar venta").click().run()
    assert "no lleva fecha de venta" in panel.error[0].value
    panel.date_input(key="sale_day").set_value(None)
    _click(panel, "Revisar venta")
    assert _reviewed(panel)["Fecha de venta"] == "no se ha vendido"
    _click(panel, "Guardar venta")
    session.expire_all()
    lots = {lot.id: lot for lot in inventory.list_lots(session, simulation=True)}
    assert lots[stock["nuevo"]].quantity_available == 1
    assert inventory.listed_units(lots[stock["nuevo"]]) == 1


def _add_drops(session: Session) -> dict[str, int]:
    """Un lanzamiento por estado o fecha dudosa, todos con datos ficticios."""
    source = drops.create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    now = datetime.now(UTC)
    cases = {
        "Hoy": (ReleaseStatus.CONFIRMED, now, "https://example.com/hoy"),
        "Luego": (ReleaseStatus.CONFIRMED, now + timedelta(days=20), "http://localhost/x"),
        "Lejos": (ReleaseStatus.CONFIRMED, now + timedelta(days=90), None),
        "Rumor": (ReleaseStatus.RUMOR, now + timedelta(days=1), None),
        "Nada": (ReleaseStatus.EXPECTED, None, None),
        "Viejo": (ReleaseStatus.CONFIRMED, now - timedelta(days=9), None),
        "Anulado": (ReleaseStatus.CANCELLED, now + timedelta(days=2), None),
    }
    ids = {}
    for name, (status, release_at, url) in cases.items():
        product = Product(brand="Rara" if name == "Lejos" else "Marca", name=name)
        session.add(product)
        session.flush()
        drops.create_drop(
            session,
            product_id=product.id,
            source_id=source.id,
            release_status=status,
            release_at=release_at,
            official_url=url,
        )
        ids[name] = product.id
    session.commit()
    return ids


def _headings(panel: AppTest) -> list[str]:
    return [s.value for s in panel.subheader]


def test_drops_agenda_keeps_rumors_and_unknown_dates_apart(
    panel: AppTest, session: Session
) -> None:
    ids = _add_drops(session)
    panel.run()
    _go(panel, "Lanzamientos")
    assert _headings(panel) == [
        "Esta semana (1)",
        "Próximos 30 días (1)",
        "Más adelante (1)",
        "Sin fecha confirmada (2)",
    ]
    assert set(panel.dataframe[0].value["Producto"]) == {"Marca Viejo", "Marca Anulado"}
    names = [m.value for m in panel.main.markdown if m.value.startswith(("**Marca", "**Rara"))]
    assert names == [
        "**Marca Hoy**",
        "**Marca Luego**",
        "**Rara Lejos**",
        "**Marca Rumor**",
        "**Marca Nada**",
    ]
    assert sum("Confirmado" in b for b in _badges(panel)) == 3
    assert "**Fecha desconocida**" in [m.value for m in panel.main.markdown]
    captions = [c.value for c in panel.caption]
    assert captions.count("Fecha sin confirmar") == 1
    # Una dirección local no se ofrece como enlace.
    assert [link.proto.url for link in panel.get("link_button")] == ["https://example.com/hoy"]
    assert "El enlace guardado no es una dirección web válida." in captions
    panel.button(key="sheet_4").click().run()
    assert [t.value for t in panel.title] == ["Producto"]
    assert panel.selectbox(key="product").value == ids["Rumor"]


def test_drops_filters(panel: AppTest, session: Session) -> None:
    _add_drops(session)
    panel.run()
    _go(panel, "Lanzamientos")
    panel.multiselect(key="d_brand").select("Rara").run()
    assert "Más adelante (1)" in _headings(panel) and "Esta semana (0)" in _headings(panel)
    panel.button(key="clear_drop_filters").click().run()
    panel.multiselect(key="d_status").select("rumor").run()
    assert any("Se muestran 1 de 7." in c.value for c in panel.caption)
    panel.button(key="clear_drop_filters").click().run()
    today = datetime.now(get_settings().timezone).date()
    panel.date_input(key="d_range").set_value((today, today + timedelta(days=30))).run()
    assert not panel.exception
    # Quedan fuera lo lejano, lo pasado y lo que no tiene fecha.
    assert any("Se muestran 4 de 7." in c.value for c in panel.caption)
    _go(panel, "Resumen")
    _go(panel, "Lanzamientos")
    assert any("Se muestran 4 de 7." in c.value for c in panel.caption)


def test_new_drop_is_saved_in_utc_with_its_verification(panel: AppTest, session: Session) -> None:
    session.add(Product(brand="Marca", name="Modelo"))
    drops.create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    session.commit()
    panel.run()
    _go(panel, "Lanzamientos")
    panel.selectbox(key="drop_status").select(ReleaseStatus.CONFIRMED)
    panel.time_input(key="drop_hour").set_value(time(9, 30))
    save = next(b for b in panel.button if b.label == "Guardar lanzamiento")
    save.click().run()
    assert "indica también el día" in panel.error[0].value
    assert drops.list_drops(session) == []
    year = datetime.now(UTC).year + 2
    panel.date_input(key="drop_day").set_value(date(year, 7, 1))
    panel.checkbox(key="drop_verified").check()
    _click(panel, "Guardar lanzamiento")
    (drop,) = drops.list_drops(session)
    assert drop.release_at == datetime(year, 7, 1, 7, 30, tzinfo=UTC)
    assert drop.last_verified_at is not None
    assert any(f", 01/07/{year} 09:30**" in m.value for m in panel.main.markdown)


def test_rumor_becomes_a_confirmed_drop_without_a_known_hour(
    panel: AppTest, session: Session
) -> None:
    _add_drops(session)
    rumor = next(d for d in drops.list_drops(session) if d.product.name == "Rumor")
    drops.update_drop(session, rumor.id, {"notes": "Visto en una red social"})
    session.commit()
    panel.run()
    _go(panel, "Lanzamientos")
    prefix = f"edit_drop_{rumor.id}"
    panel.button(key=f"edit_{rumor.id}").click().run()
    assert panel.text_area(key=f"{prefix}_notes").value == "Visto en una red social"
    panel.selectbox(key=f"{prefix}_status").select(ReleaseStatus.CONFIRMED)
    panel.time_input(key=f"{prefix}_hour").set_value(None)
    panel.text_input(key=f"{prefix}_price").input("129,99")
    _click(panel, "Guardar cambios")
    session.expire_all()
    timezone = get_settings().timezone
    assert (rumor.release_status, rumor.retail_price_minor) == ("confirmed", 12999)
    assert not rumor.release_time_known and rumor.notes == "Visto en una red social"
    assert rumor.release_at.astimezone(timezone).time() == time(0)
    day = rumor.release_at.astimezone(timezone)
    assert any(f"{day:%d/%m/%Y}, sin hora**" in m.value for m in panel.main.markdown)


@pytest.mark.parametrize(
    ("status", "release_at", "group"),
    [
        # En Madrid ya es lunes 28, aunque en UTC siga siendo domingo 27.
        ("confirmed", datetime(2026, 12, 27, 23, 30, tzinfo=UTC), Group.NEXT_DAYS),
        ("confirmed", datetime(2026, 12, 27, 22, 30, tzinfo=UTC), Group.THIS_WEEK),
        ("confirmed", datetime(2026, 12, 22, 23, 30, tzinfo=UTC), Group.THIS_WEEK),
        ("confirmed", datetime(2026, 12, 22, 22, 30, tzinfo=UTC), Group.PAST),
        ("confirmed", datetime(2027, 1, 22, 12, tzinfo=UTC), Group.NEXT_DAYS),
        ("confirmed", datetime(2027, 1, 23, 12, tzinfo=UTC), Group.LATER),
        ("confirmed", None, Group.UNCONFIRMED),
        ("rumor", datetime(2026, 12, 24, 12, tzinfo=UTC), Group.UNCONFIRMED),
        ("expected", datetime(2026, 12, 24, 12, tzinfo=UTC), Group.UNCONFIRMED),
        ("rumor", datetime(2026, 12, 1, 12, tzinfo=UTC), Group.PAST),
        ("released", None, Group.PAST),
        ("cancelled", datetime(2026, 12, 24, 12, tzinfo=UTC), Group.PAST),
    ],
)
def test_drop_group_uses_the_local_day(status: str, release_at, group: Group) -> None:
    drop = Drop(release_status=status, release_at=release_at)
    assert group_of(drop, date(2026, 12, 23), ZoneInfo("Europe/Madrid")) is group


def _add_fees(session: Session) -> None:
    """Tarifas ficticias: dos regiones, una antigua, una sin comprobar y otra moneda."""
    now = datetime.now(UTC)
    for marketplace, region, rate, fixed, verified_at, url in (
        ("Mercado", "ES", 2000, 0, now, None),  # sustituida por la siguiente
        ("Mercado", "ES", 900, 50, now - timedelta(days=179), "https://example.com/tarifa"),
        ("Mercado", "FR", 1200, 0, now - timedelta(days=181), "http://localhost/x"),
        ("Tienda", "PT", 800, 0, None, None),
    ):
        fees.create_fee_schedule(
            session,
            marketplace=marketplace,
            region=region,
            fee_basis_points=rate,
            fixed_fee_minor=fixed,
            verified_at=verified_at,
            source_url=url,
        )
    # El formulario solo guarda euros; la tabla admite otras monedas.
    session.add(
        FeeSchedule(
            marketplace="Zoco", region="US", fee_basis_points=1000, currency="USD", verified_at=now
        )
    )
    session.commit()


def _fee_table(panel: AppTest):
    return next(t for t in panel.dataframe if "Comisión fija" in t.value)


def test_old_and_unverified_fees_stand_out(panel: AppTest, session: Session) -> None:
    _add_fees(session)
    panel.run()
    _go(panel, "Tarifas")
    table = _fee_table(panel).value
    assert [state for (state,) in table["Estado"]] == [
        "Al día",
        "Antigua",
        "Sin verificar",
        "Al día",
    ]
    assert list(table["Verificada"])[2] == "Nunca"
    # Una dirección local no se ofrece como enlace.
    assert list(table["Fuente"]) == ["https://example.com/tarifa", "", "", ""]
    warning = next(t.value for t in panel.text if "Sin fecha de comprobación" in t.value)
    assert "más de 180 días: Mercado (FR)." in warning
    assert "Sin fecha de comprobación: Tienda (PT)." in warning


def test_fee_filters(panel: AppTest, session: Session) -> None:
    _add_fees(session)
    panel.run()
    _go(panel, "Tarifas")
    panel.multiselect(key="fees_marketplace").select("Mercado").run()
    assert list(_fee_table(panel).value["Región"]) == ["ES", "FR"]
    panel.multiselect(key="fees_region").select("FR").run()
    assert list(_fee_table(panel).value["Comisión"]) == ["12,00 %"]
    _click(panel, "Limpiar filtros")
    panel.multiselect(key="fees_currency").select("USD").run()
    assert list(_fee_table(panel).value["Marketplace"]) == ["Zoco"]


def test_a_fee_is_retired_from_its_actions(panel: AppTest, session: Session) -> None:
    fee = fees.create_fee_schedule(session, marketplace="Vited", region="ES", fee_basis_points=5)
    session.commit()
    panel.run()
    _go(panel, "Tarifas")
    _open_row(panel, f"fee_0_{fee.id}")
    _click(panel, "Retirar esta tarifa")
    assert "Tarifa retirada: Vited (ES)" in panel.success[0].value
    assert "No hay tarifas guardadas" in _texts(panel)


def test_fee_preview_uses_the_saved_fee_and_saves_nothing(panel: AppTest, session: Session) -> None:
    _add_fees(session)
    tables = (FeeSchedule, Opportunity, Purchase, Sale, InventoryLot)

    def counts() -> list[int]:
        session.rollback()
        return [session.scalar(select(func.count()).select_from(t)) for t in tables]

    before = counts()
    panel.run()
    _go(panel, "Tarifas")

    def shown() -> list[str]:
        return [m.value for m in panel.metric]

    # La vigente de ES (9 % y 0,50), no la sustituida ni la de FR.
    assert shown() == ["100,00 €", "9,50 €", "90,50 €"]
    panel.text_input(key="preview_price_EUR").input("200,10").run()
    assert shown() == ["200,10 €", "18,51 €", "181,59 €"]
    select_fee = panel.selectbox(key="preview_fee")
    select_fee.select(next(f.id for f in fees.list_fee_schedules(session) if f.region == "FR"))
    select_fee.run()
    assert shown()[1] == "24,01 €"
    panel.text_input(key="preview_price_EUR").input("abc").run()
    assert panel.error and not panel.exception and not shown()
    assert counts() == before == [5, 0, 0, 0, 0]


def test_fee_is_updated_without_inventing_the_date(panel: AppTest, session: Session) -> None:
    _add_fees(session)
    panel.run()
    _go(panel, "Tarifas")
    _open_row(panel, _fee_table(panel).key)
    _click(panel, "Actualizar esta tarifa")
    assert panel.text_input(key="fee_rate").value == "9,00"
    assert panel.text_input(key="fee_fixed").value == "0,50"
    assert panel.date_input(key="fee_verified").value is None
    panel.text_input(key="fee_rate").input("9,5")
    _click(panel, "Guardar tarifa")
    session.rollback()
    fee = fees.list_fee_schedules(session)[0]
    assert (fee.marketplace, fee.region, fee.fee_basis_points) == ("Mercado", "ES", 950)
    assert (fee.fixed_fee_minor, fee.verified_at) == (50, None)
    assert session.scalar(select(func.count(FeeSchedule.id))) == 6


def test_fixed_fee_in_another_currency_is_not_copied_as_euros(
    panel: AppTest, session: Session
) -> None:
    _add_fees(session)
    panel.run()
    _go(panel, "Tarifas")
    panel.multiselect(key="fees_currency").select("USD").run()
    _open_row(panel, _fee_table(panel).key)
    _click(panel, "Actualizar esta tarifa")
    assert panel.text_input(key="fee_marketplace").value == "Zoco"
    assert panel.text_input(key="fee_fixed").value == ""


def _sales_history(session: Session, days: int) -> Variant:
    """Una venta ficticia al día, con el precio subiendo un euro cada diez."""
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.flush()
    for ago in range(1, days):
        _add_price(
            session,
            variant,
            18000 + (days - ago) // 10 * 100,
            observed_at=datetime.now(UTC) - timedelta(days=ago),
            observation_type=ObservationType.COMPLETED_SALE,
        )
    session.commit()
    return variant


def test_max_price_is_shown_without_a_purchase_price(panel: AppTest, session: Session) -> None:
    _sales_history(session, 40)
    panel.run()
    _go(panel, "Oportunidades")
    for key, value in (("inbound", "5"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"calc_{key}").input(value)
    _click(panel, "Calcular")
    (opportunity,) = opportunities.list_opportunities(session)
    assert opportunity.recommendation == "insufficient_data"
    assert opportunity.estimated_profit_minor is None
    panel.number_input(key="target_roi").set_value(30).run()
    assert not panel.exception
    (table,) = (t.value for t in panel.dataframe if "Para no perder dinero" in t.value)
    prices = opportunities.max_purchase_prices(opportunity, 3000)
    assert list(table["Para un ROI del 30 %"]) == [str(Money(p, "EUR")) for p in prices.values()]


def _simulate(panel: AppTest, start: int, end: int, step: int) -> None:
    today = datetime.now(get_settings().timezone).date()
    panel.date_input(key="bt_start").set_value(today - timedelta(days=start))
    panel.date_input(key="bt_end").set_value(today - timedelta(days=end))
    panel.number_input(key="bt_step").set_value(step)
    for key, value in (("price", "120"), ("inbound", "0"), ("fee", "10"), ("outbound", "7")):
        panel.text_input(key=f"bt_{key}").input(value)
    _click(panel, "Simular")


def _metrics(panel: AppTest) -> dict[str, str]:
    return {m.label: m.value for m in panel.metric}


def test_backtest_report_matches_the_service(panel: AppTest, session: Session) -> None:
    variant = _sales_history(session, 150)
    panel.run()
    _go(panel, "Backtesting")
    _simulate(panel, start=75, end=10, step=2)
    timezone = get_settings().timezone
    today = datetime.now(timezone).date()

    def midnight(days: int) -> datetime:
        return datetime.combine(today - timedelta(days=days), time(0), tzinfo=timezone)

    report = backtesting.backtest_variant(
        session,
        variant.id,
        AcquisitionCosts(12000),
        SellingCosts(1000, 700),
        start=midnight(75).astimezone(UTC),
        end=midnight(10).astimezone(UTC),
        step_days=2,
    ).report
    expected = report.metrics
    # El plazo de una de ellas puede cumplirse según la hora a la que se ejecuta la prueba.
    pending = sum(not d.horizon_complete for d in report.decisions)
    assert pending in (9, 10)
    shown = _metrics(panel)
    assert shown["Decisiones"] == str(expected.decisions) == "33"
    assert shown["Comparadas"] == str(expected.measured)
    assert shown["Error medio de precio"] == str(
        Money(expected.mean_absolute_error_minor, BASE_CURRENCY)
    )
    counted = ("Comparadas", "Pendientes", "Sin ventas posteriores", "Datos insuficientes")
    assert sum(int(shown[name]) for name in counted) == 33
    assert int(shown["Pendientes"]) == pending
    # Con menos de 30 no se enseña qué porcentaje de estimaciones fue optimista.
    assert "Estimaciones optimistas" not in shown
    assert "Muestra insuficiente" in " ".join(w.value for w in panel.warning)
    assert any("Datos reales" in b for b in _badges(panel))

    pills = next(g for g in panel.button_group if g.key.startswith("bt_show_"))
    pills.set_value(["Pendiente"]).run()
    table = panel.dataframe[0].value
    assert len(table) == pending
    assert all("Se podrá comparar el" in reason for reason in table["Por qué no se compara"])
    # El informe sigue ahí tras filtrar.
    assert _metrics(panel) == shown


def test_backtest_with_enough_decisions_has_no_small_sample_warning(
    panel: AppTest, session: Session
) -> None:
    _sales_history(session, 150)
    panel.run()
    _go(panel, "Backtesting")
    _simulate(panel, start=90, end=31, step=1)
    assert int(_metrics(panel)["Comparadas"]) >= 30
    assert "Estimaciones optimistas" in _metrics(panel)
    assert "Muestra insuficiente" not in " ".join(w.value for w in panel.warning)
    # El informe sigue ahí al recargar la página, que empieza una sesión nueva.
    reloaded = AppTest.from_file(panel._script_path, default_timeout=30)
    reloaded.run()
    _go(reloaded, "Backtesting")
    assert _metrics(reloaded) == _metrics(panel)
    # Un error borra el informe anterior en vez de dejarlo como si fuera el nuevo.
    panel.date_input(key="bt_start").set_value(date.today())
    next(b for b in panel.button if b.label == "Simular").click().run()
    assert panel.error and "Comparadas" not in _metrics(panel)


def _decide(session: Session, variant: Variant, days_ago: int, *, buy: bool, demo: bool) -> None:
    now = datetime.now(UTC) - timedelta(days=days_ago)
    opportunity = opportunities.calculate_opportunity(
        session, variant.id, AcquisitionCosts(12000), SellingCosts(1000, 700), now=now
    )
    opportunity.uses_demo_data = demo
    choice = HypotheticalDecision.BUY if buy else HypotheticalDecision.SKIP
    decisions.record_decision(session, opportunity.id, choice, simulation=True, now=now)


def test_decisions_are_split_by_data_and_explained(panel: AppTest, session: Session) -> None:
    variant = _sales_history(session, 150)
    _decide(session, variant, 60, buy=True, demo=False)
    _decide(session, variant, 50, buy=False, demo=False)
    _decide(session, variant, 5, buy=True, demo=False)
    _decide(session, variant, 40, buy=True, demo=True)
    session.commit()
    panel.run()
    _go(panel, "Backtesting")
    values = [(m.label, m.value) for m in panel.metric]
    real, demo = values[:4], values[4:]
    assert real == [("Evaluadas", "2"), ("Aciertos", "1"), ("Errores", "1"), ("Pendientes", "1")]
    assert demo[0] == ("Evaluadas", "0") and demo[-1] == ("Sin poder comprobar", "1")
    assert sum("Muestra pequeña" in w.value for w in panel.warning) == 2
    assert not any("%" in value for _, value in values)
    reasons = set(panel.dataframe[0].value["Por qué no se puede comprobar"])
    assert "Mezcla de datos reales y ficticios" in reasons
    assert any(r.startswith("Se podrá comprobar el") for r in reasons)
    panel.multiselect(key="bd_data").select("FICTICIOS").run()
    assert len(panel.dataframe[0].value) == 1
    _click(panel, "Limpiar filtros")
    assert len(panel.dataframe[0].value) == 4


SYSTEM = "Fuentes y sistema"
FAKE_TOKEN = "123456:token-inventado-para-pruebas"


@pytest.mark.parametrize(
    ("age", "worker", "situation", "following"),
    [
        (None, "Detenido", "Solo a mano", "Ninguno, worker detenido"),
        # Un worker que se cerró de golpe deja su señal, pero vieja.
        (timedelta(minutes=5), "Detenido", "Solo a mano", "Ninguno, worker detenido"),
        (timedelta(0), "Activo", "Activa", "Sin programar"),
    ],
)
def test_worker_state_comes_from_its_last_signal(
    panel: AppTest,
    session: Session,
    age: timedelta | None,
    worker: str,
    situation: str,
    following: str,
) -> None:
    if age is not None:
        flags.set_flag(session, flags.WORKER, "prueba", datetime.now(UTC) - age)
        session.commit()
    panel.run()
    _go(panel, SYSTEM)
    assert _metrics(panel)["Worker"] == worker
    table = _task_table(panel)
    assert table["Situación"]["Recalcular oportunidades"] == [situation]
    assert table["Próximo intento"]["Recalcular oportunidades"] == following
    assert ("Worker detenido" in " ".join(c.value for c in panel.caption)) == (worker != "Activo")


def test_critical_task_needs_confirmation(panel: AppTest, session: Session) -> None:
    panel.run()
    _go(panel, SYSTEM)
    panel.selectbox(key="task").select("Pedidos sin actualizar").run()
    assert panel.button(key="run_task").disabled and panel.button(key="pause_task").disabled
    panel.main.checkbox[0].check().run()
    _click(panel, "Ejecutar ahora")
    # Cada acción pide su propia confirmación.
    assert panel.button(key="pause_task").disabled
    panel.main.checkbox[0].check().run()
    _click(panel, "Pausar esta tarea")
    session.expire_all()
    assert session.get(TaskState, "stale_orders").paused
    assert _task_table(panel)["Próximo intento"]["Pedidos sin actualizar"] == "Ninguno, en pausa"
    assert panel.button(key="run_task").disabled
    _click(panel, "Reanudar esta tarea")
    session.expire_all()
    assert not session.get(TaskState, "stale_orders").paused


class _UnverifiedConnector(DemoConnector):
    @property
    def info(self):
        return replace(
            super().info,
            key="tienda",
            source_name="Tienda inventada",
            source_type=SourceType.MARKETPLACE,
            permission_verified=False,
        )


def test_unverified_connector_cannot_be_resumed(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "build_connectors", lambda _: {"tienda": _UnverifiedConnector()})
    now = datetime.now(UTC)
    session.add(
        Source(
            name="Tienda inventada",
            source_type="marketplace",
            enabled=False,
            last_error_at=now,
            last_error_message="HTTP 403",
            last_error_kind="permission",
            suspended_at=now,
        )
    )
    session.commit()
    panel.run()
    _go(panel, SYSTEM)
    badges = " ".join(_badges(panel))
    assert "Permiso sin verificar" in badges and "Desactivada" in badges
    assert "Permiso verificado" not in badges
    assert not [b for b in panel.button if b.label.startswith("Reactivar")]
    assert "No se consulta" in " ".join(t.value for t in panel.text)


def _with_telegram(monkeypatch: pytest.MonkeyPatch, error: NotificationError | None = None) -> list:
    """Configura un Telegram falso: ninguna prueba sale a la red."""
    sent = []

    def send(self, text, buttons=()):
        if error is not None:
            raise error
        sent.append(text)

    monkeypatch.setattr(TelegramNotifier, "send", send)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    return sent


def test_telegram_without_configuration(panel: AppTest) -> None:
    panel.run()
    _go(panel, SYSTEM)
    assert _metrics(panel)["Telegram"] == "Sin configurar"
    assert "Enviar mensaje de prueba" not in {b.label for b in panel.button}


def test_telegram_is_only_proven_after_sending(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _with_telegram(monkeypatch)
    panel.run()
    _go(panel, SYSTEM)
    assert _metrics(panel)["Telegram"] == "Sin probar" and not sent
    _click(panel, "Enviar mensaje de prueba")
    assert len(sent) == 1 and "[SIMULACIÓN]" in sent[0]
    assert _metrics(panel)["Telegram"] == "Probado"
    shown = [e.value for kind in ("text", "caption", "markdown") for e in panel.get(kind)]
    assert FAKE_TOKEN not in " ".join(shown)


@pytest.mark.parametrize(
    ("kind", "state"),
    [(ErrorKind.CONNECTION, "Último envío fallido"), (ErrorKind.PERMISSION, "Bloqueado")],
)
def test_failed_telegram_test_is_not_shown_as_working(
    panel: AppTest, monkeypatch: pytest.MonkeyPatch, kind: ErrorKind, state: str
) -> None:
    _with_telegram(monkeypatch, NotificationError("Telegram no responde", kind=kind))
    panel.run()
    _go(panel, SYSTEM)
    panel.button(key="test_telegram").click().run()
    assert panel.error
    panel.run()
    assert _metrics(panel)["Telegram"] == state
    assert ("Volver a usar Telegram" in {b.label for b in panel.button}) == (state == "Bloqueado")


def test_errors_are_grouped_and_say_if_they_continue(panel: AppTest, session: Session) -> None:
    now = datetime.now(UTC)
    session.add_all(
        TaskRun(
            task_key="recalculate",
            started_at=now - timedelta(hours=hours),
            status="failed",
            message="Fallo X",
            error_kind="persistence",
        )
        for hours in (3, 2, 1)
    )
    session.add(TaskRun(task_key="send_alerts", started_at=now, status="timeout"))
    session.add_all(
        [
            TaskState(key="recalculate", last_status="ok", consecutive_failures=0),
            TaskState(key="send_alerts", last_status="timeout", consecutive_failures=1),
        ]
    )
    session.commit()
    panel.run()
    _go(panel, SYSTEM)
    table = next(t.value for t in panel.dataframe if "Qué hacer" in t.value)
    rows = {row["Origen"]: row for row in table.to_dict("records")}
    fixed, failing = (
        rows["Tarea: Recalcular oportunidades"],
        rows["Tarea: Enviar alertas pendientes"],
    )
    assert len(rows) == 2 and fixed["Veces"] == 3
    assert fixed["Situación"] == ["Después funcionó"] and "base de datos" in fixed["Qué hacer"]
    assert failing["Situación"] == ["Sigue fallando"] and failing["Error"] == "Tiempo agotado"


def test_capital_matches_the_service(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "50000")
    monkeypatch.setenv("CAPITAL__RESERVE_MINOR", "10000")
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.flush()
    inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=12000,
        status=PurchaseStatus.ORDERED,
        simulation=True,
    )
    session.commit()
    panel.run()
    _go(panel, SYSTEM)
    status = capital_status(session, get_settings().capital, simulation=True)
    shown = _metrics(panel)
    assert shown["Comprometido"] == str(Money(status.committed_minor, BASE_CURRENCY))
    assert shown["Disponible"] == str(Money(status.available_minor, BASE_CURRENCY)) == "280,00 €"


@pytest.mark.parametrize(
    ("page", "links"),
    [
        ("Oportunidades", ["Abrir Producto"]),
        ("Inventario", ["Abrir Producto"]),
        ("Operaciones", ["Abrir Producto"]),
        ("Lanzamientos", ["Abrir Producto"]),
        ("Backtesting", ["Abrir Producto", "Abrir Oportunidades"]),
    ],
)
def test_empty_pages_link_to_where_the_missing_data_is_added(
    panel: AppTest, page: str, links: list[str]
) -> None:
    panel.run()
    _go(panel, page)
    assert panel.info and not panel.error
    assert _links(panel) == links


@pytest.fixture
def exported(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict[str, str]]]:
    """Lo último que se descargaría con cada botón."""
    files: dict[str, list[dict[str, str]]] = {}

    def capture(label: str, data, *_args, **_options) -> None:
        if isinstance(data, bytes):
            files[label] = list(
                csv.DictReader(data.decode("utf-8-sig").splitlines(), delimiter=";")
            )

    monkeypatch.setattr("streamlit.download_button", capture)
    return files


def test_opportunities_export_follows_the_filters_and_marks_demo(
    panel: AppTest, session: Session, exported: dict[str, list[dict[str, str]]]
) -> None:
    for cost in (12000, 13000):
        variant = _sales_history(session, 40)
        opportunity = opportunities.calculate_opportunity(
            session, variant.id, AcquisitionCosts(cost), SellingCosts(1000, 700)
        )
        variant.product.brand = "Real"
    variant.product.brand, opportunity.uses_demo_data = "DEMO", True
    session.commit()
    panel.run()
    _go(panel, "Oportunidades")
    rows = exported["Descargar estas oportunidades (CSV)"]
    assert {row["datos"] for row in rows} == {"DEMO (ficticio)", "Reales"}
    panel.selectbox(key="f_data").select(True).run()
    (row,) = exported["Descargar estas oportunidades (CSV)"]
    assert (row["marca"], row["datos"], row["moneda"]) == ("DEMO", "DEMO (ficticio)", "EUR")
    assert row["coste_estimado"] == "130,00"
    assert (
        float(row["roi_base_porcentaje"].replace(",", "."))
        == opportunity.estimated_roi_basis_points / 100
    )


def test_product_and_variant_are_corrected(panel: AppTest, session: Session) -> None:
    variant = _sales_history(session, 3)
    product = variant.product
    panel.run()
    _go(panel, "Producto")
    key = f"edit_product_{product.id}"
    assert panel.text_input(key=f"{key}_name").value == "Modelo"
    panel.text_input(key=f"{key}_name").input("Modelo Bueno")
    panel.selectbox(key=f"{key}_category").select(Category.SNEAKERS)
    _click(panel, "Guardar cambios del producto")
    panel.text_input(key=f"edit_variant_{variant.id}_size").input("EU 43")
    _click(panel, "Guardar cambios de la variante")
    session.expire_all()
    assert (product.name, product.category, variant.size) == ("Modelo Bueno", "sneakers", "EU 43")
    assert len(variant.observations) == 2
    assert "Marca Modelo Bueno" in [s.value for s in panel.subheader]


def test_a_wrong_price_is_discarded_and_recovered(panel: AppTest, session: Session) -> None:
    variant = _sales_history(session, 3)
    for days in (3, 4):
        _add_price(
            session,
            variant,
            20000,
            observed_at=datetime.now(UTC) - timedelta(days=days),
            observation_type=ObservationType.COMPLETED_SALE,
        )
    wrong = market_data.add_manual_observation(
        session,
        variant_id=variant.id,
        source="Fuente",
        observed_at=datetime.now(UTC) - timedelta(minutes=5),
        price_minor=99900,
        observation_type=ObservationType.COMPLETED_SALE,
        condition=Condition.NEW,
    )
    opportunities.calculate_opportunity(
        session, variant.id, AcquisitionCosts(12000), SellingCosts(1000, 700)
    )
    session.commit()

    def estimate() -> int:
        session.expire_all()
        (found,) = opportunities.list_opportunities(session)
        return found.estimated_sale_price_minor

    before = estimate()
    panel.run()
    _go(panel, "Producto")
    # El precio más reciente es la primera fila.
    key = next(k for t in panel.dataframe if (k := t.key) and k.startswith("observation_"))
    _open_row(panel, key)
    next(b for b in panel.button if b.label == "Descartar este precio").click().run()
    assert "El motivo" in panel.error[0].value
    panel.text_input(key=f"discard_reason_{wrong.id}").input("Lleva un cero de más")
    _click(panel, "Descartar este precio")
    assert (before, estimate()) == (20000, 19000)
    session.refresh(wrong)
    assert wrong.discard_reason == "Lleva un cero de más"
    states = next(t.value["Estado"] for t in panel.dataframe if "Enlace original" in t.value)
    assert list(states).count("Descartado") == 1
    _click(panel, "Recuperar este precio")
    session.refresh(wrong)
    assert wrong.discard_reason is None and estimate() == before


def test_months_are_listed_and_exported(
    panel: AppTest,
    session: Session,
    stock: dict[str, int],
    exported: dict[str, list[dict[str, str]]],
) -> None:
    lot = next(x for x in inventory.list_lots(session, simulation=True) if x.quantity_available > 1)
    now = datetime.now(UTC)
    for days in (0, 40):
        inventory.create_sale(
            session,
            inventory_lot_id=lot.id,
            quantity=1,
            gross_sale_minor=lot.unit_cost_basis_minor + 1000,
            status=SaleStatus.COMPLETED,
            sold_at=now - timedelta(days=days),
            settled_at=now - timedelta(days=days),
            simulation=True,
        )
    session.commit()
    panel.run()
    _go(panel, "Operaciones")
    (table,) = (t.value for t in panel.dataframe if "Coste de las unidades" in t.value)
    assert table["Mes"].iloc[0] == f"{now.astimezone(get_settings().timezone):%m/%Y}"
    assert table["Beneficio realizado"].iloc[0] == "10,00 €"
    panel.segmented_control(key="results_group").set_value("product").run()
    (groups,) = (t.value for t in panel.dataframe if "Días hasta vender" in t.value)
    assert "Producto" in groups.columns and "€" in groups["Beneficio realizado"].iloc[0]
    rows = exported["Descargar los meses (CSV)"]
    assert len(rows) == len(table) >= 2
    assert (rows[0]["beneficio_realizado"], rows[0]["modo"]) == ("10,00", "SIMULADA")


def test_operations_export_has_amounts_and_no_references(
    panel: AppTest,
    session: Session,
    stock: dict[str, int],
    exported: dict[str, list[dict[str, str]]],
) -> None:
    purchase = inventory.list_purchases(session, simulation=True)[0]
    purchase.order_reference, purchase.retailer = "PEDIDO-PRIVADO", "=HYPERLINK(1)"
    session.commit()
    panel.run()
    _go(panel, "Operaciones")
    purchases = exported["Descargar las compras (CSV)"]
    sales = exported["Descargar estas ventas (CSV)"]
    assert "PEDIDO-PRIVADO" not in str(exported)
    assert {row["modo"] for row in (*purchases, *sales)} == {"SIMULADA"}
    saved = {str(p.id): p for p in inventory.list_purchases(session, simulation=True)}
    assert len(purchases) == len(saved) == 3 and len(sales) == 2
    for row in purchases:
        expected = Money(inventory.purchase_total_cost(saved[row["compra"]]), row["moneda"])
        assert row["coste_total"] == str(expected.to_decimal()).replace(".", ",")
    # Un texto que parece una fórmula no se ejecuta al abrir el archivo.
    assert "'=HYPERLINK(1)" in {row["tienda"] for row in purchases}
    panel.toggle(key="only_waiting").set_value(True).run()
    (row,) = exported["Descargar estas ventas (CSV)"]
    assert (row["importe"], row["beneficio_realizado"]) == ("90,00", "")


def test_variant_prices_can_be_exported(
    panel: AppTest, session: Session, exported: dict[str, list[dict[str, str]]]
) -> None:
    _sales_history(session, 6)
    panel.run()
    _go(panel, "Producto")
    rows = exported["Descargar estos precios (CSV)"]
    assert len(rows) == 5
    assert {(r["precio"], r["moneda"], r["origen"]) for r in rows} == {
        ("180,00", "EUR", "Entrada manual")
    }
    assert all(datetime.fromisoformat(r["fecha"]).utcoffset() is not None for r in rows)
    # Sin enlace, la celda queda vacía en vez de decir «None».
    table = next(t.value for t in panel.dataframe if "Enlace original" in t.value)
    assert set(table["Enlace original"]) == {""}


def test_an_operation_opens_its_product(panel: AppTest, stock: dict[str, int]) -> None:
    panel.run()
    _go(panel, "Operaciones")
    _open_row(panel, "sales_0_2_1")
    _click(panel, "Ver ficha del producto")
    assert [t.value for t in panel.title] == ["Producto"]
    assert "Marca 41 Modelo" in [s.value for s in panel.subheader]


def test_example_sheets_show_the_answer_and_say_they_are_examples(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Fichas")
    assert "Son ejemplos, no avisos de hoy" in panel.info[0].value
    assert len(panel.subheader) == 7
    assert {"Compensa", "Muy justo", "No compensa"} <= {
        value for table in panel.dataframe for value in table.value["Resultado"]
    }


def test_resale_ban_is_shown_above_both_tabs(panel: AppTest, session: Session) -> None:
    def notice() -> str:
        assert not panel.exception
        # Fuera de las pestañas: se ve en las dos.
        assert not any("prohíben" in w.value for tab in panel.tabs for w in tab.warning)
        (found,) = (w.value for w in panel.warning if "prohíben" in w.value)
        return found

    panel.run()
    _go(panel, "Fichas")
    assert [tab.label for tab in panel.tabs][:2] == ["Ejemplos", "Tus fichas"]
    text = notice()
    assert f"[Nike]({NIKE_TERMS_URL})" in text and f"[adidas]({ADIDAS_TERMS_URL})" in text
    assert "29/12/2026" in text
    panel.selectbox(key="sheet_size").set_value("EU 45")
    panel.text_input(key="sheet_budget").set_value("5").run()
    assert notice() == text
    own_sheets.create_sheet(
        session,
        own_sheets.SheetTexts(
            "Modelo Uno", None, "EU 42", "Tienda", "https://t.example", "StockX", "Baja", "Nada"
        ),
        own_sheets.SheetNumbers(9_000, 0, 13_000, 12_000, 1_200, 800, 0),
    )
    session.commit()
    panel.run()
    assert panel.code and notice() == text


def _fill_sheet(panel: AppTest, price: str) -> None:
    values = {
        "Modelo": "Modelo Uno",
        "Tienda": "Tienda",
        "Enlace a la tienda": "https://tienda.example/par",
        "Tallas que compensan": "EU 42",
        "Precio en la tienda": price,
        "Se vende a": "150",
        "Riesgo principal": "Hay muchos pares",
        "Qué hacer si no se vende": "Devolverla",
    }
    for field in panel.text_input:
        if field.label in values:
            field.set_value(values[field.label])
    panel.run()


def test_own_sheet_gives_a_message_ready_to_publish(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Fichas")
    _fill_sheet(panel, "140")
    save = next(b for b in panel.button if b.label == "Guardar ficha")
    assert save.disabled and any("No la recomiendes" in w.value for w in panel.warning)
    _fill_sheet(panel, "90")
    _click(panel, "Guardar ficha")
    # 150 - 10 % = 135; menos 12 %, 3 % de reserva y 8 de envío = 106,75
    assert "Paga como máximo: 106,75 €" in panel.code[0].value
    assert next(f for f in panel.text_input if f.label == "Modelo").value == ""
    _click(panel, "Sí, borrarla")
    assert not panel.code


def test_a_sheet_is_reviewed_after_thirty_days(panel: AppTest, session: Session) -> None:
    sheet = own_sheets.create_sheet(
        session,
        own_sheets.SheetTexts(
            "Modelo Uno", None, "EU 42", "Tienda", "https://t.example", "StockX", "Baja", "Nada"
        ),
        own_sheets.SheetNumbers(9_000, 0, 13_000, 11_000, 1_200, 600, 0),
        datetime.now(UTC) - timedelta(days=31),
    )
    session.commit()
    panel.run()
    _go(panel, "Fichas")
    assert _metrics(panel)["Aciertos"] == "Aún ninguno"
    panel.text_input(key=f"review_price_{sheet.id}").set_value("100")
    panel.text_input(key=f"review_note_{sheet.id}").set_value("Ha bajado")
    _click(panel, "Guardar revisión")
    assert _metrics(panel)["Aciertos"] == "0 de 1"
    assert any("Fallo" in badge for badge in _badges(panel))
    assert any("Resultado: FALLO. Motivo: Ha bajado" in c.value for c in panel.code)


def test_publishing_asks_first_and_is_hidden_in_the_public_app(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = []
    monkeypatch.setattr(TelegramNotifier, "send", lambda self, text, buttons=(): sent.append(text))
    own_sheets.create_sheet(
        session,
        own_sheets.SheetTexts(
            "Modelo Uno", None, "EU 42", "Tienda", "https://t.example", "StockX", "Baja", "Nada"
        ),
        own_sheets.SheetNumbers(9_000, 0, 13_000, 11_000, 1_200, 600, 0),
    )
    session.commit()
    panel.run()
    _go(panel, "Fichas")
    assert "Sí, publicar" not in [b.label for b in panel.button]
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "@mi_canal")
    get_settings.cache_clear()
    monkeypatch.setattr(access, "on_community_cloud", lambda: True)
    panel.run()
    assert "Sí, publicar" not in [b.label for b in panel.button]
    monkeypatch.setattr(access, "on_community_cloud", lambda: False)
    panel.run()
    assert sent == []
    _click(panel, "Sí, publicar")
    assert len(sent) == 1 and "Modelo Uno" in sent[0]
    assert not {"Sí, publicar", "Sí, borrarla"} & {b.label for b in panel.button}


def test_examples_are_filtered_by_size_and_budget(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Fichas")
    panel.selectbox(key="sheet_size").set_value("EU 45")
    panel.text_input(key="sheet_budget").set_value("210").run()
    assert not panel.exception
    assert len(panel.subheader) == 3  # Gamma Blue, Aqua y Panda
    assert all(len(table.value) == 1 for table in panel.dataframe)
    panel.text_input(key="sheet_budget").set_value("5").run()
    assert "Ningún ejemplo" in panel.info[1].value


def test_example_sheet_opens_the_calculator_with_its_numbers(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Fichas")
    panel.button(key="calc_CT8012-047").click().run()
    assert not panel.exception and [t.value for t in panel.title] == ["Calculadora"]
    assert panel.text_input(key="quick_price").value == "209,99"
    # La misma cuenta que la ficha: StockX, 8 € de envío y la reserva por devoluciones.
    (table,) = (t.value for t in panel.dataframe if "Marketplace" in t.value)
    assert table.set_index("Marketplace")["Beneficio"]["StockX (ES)"] == "68,92 €"


def test_known_fees_are_added_with_one_click(panel: AppTest) -> None:
    panel.run()
    _go(panel, "Tarifas")
    _click(panel, "Añadir estas tarifas")
    assert panel.success[0].value == "Tarifas añadidas: 3."
    assert "Añadir estas tarifas" not in [b.label for b in panel.button]
    _go(panel, "Calculadora")
    panel.text_input(key="quick_price").set_value("100")
    panel.text_input(key="quick_sale").set_value("150").run()
    assert not panel.exception
    assert any(
        {"StockX (ES)", "Vinted (ES)"} <= set(map(str, table.value.iloc[:, 0]))
        for table in panel.dataframe
    )

"""Panel local. Presenta datos y llama a los casos de uso; no contiene fórmulas.

Ejecutar desde la raíz del proyecto: ``streamlit run app/dashboard/streamlit_app.py``
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

import streamlit as st
from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.orm import Session, sessionmaker
from streamlit.navigation.page import StreamlitPage

import app

# Tras una actualización, Streamlit puede conservar en memoria módulos de la versión anterior y
# fallar con un ImportError al mezclarlos. Si el código del disco ha cambiado, se carga entero.
# La versión en memoria puede ser anterior a ``is_current``: también hay que renovarla.
if not getattr(app, "is_current", bool)():
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        del sys.modules[name]

from app.config import get_settings
from app.dashboard.access import is_allowed, on_community_cloud
from app.dashboard.backups import finish_pending_backup
from app.dashboard.common import SCROLL_TO, Page, scroll_to_target
from app.dashboard.components import restore_remembered
from app.dashboard.first_steps import show_step_reminder
from app.dashboard.guide_content import GUIDE
from app.dashboard.header import show_data_status, show_header
from app.dashboard.mode import Mode, current_mode, show_switch
from app.dashboard.style import LOGO, apply_style
from app.dashboard.updates import show_update_notice
from app.dashboard.views import (
    backtest,
    calculator,
    deal_sheets,
    drops,
    fees,
    guide,
    inventory,
    operations,
    opportunities,
    overview,
    product,
    sell,
    settings_page,
    system,
)
from app.infrastructure.database.backup import BackupError
from app.infrastructure.database.migrate import (
    backup_and_upgrade,
    can_upgrade,
    create_schema_if_empty,
    is_up_to_date,
    upgrade_if_needed,
)
from app.infrastructure.database.session import create_db_engine, create_session_factory
from app.infrastructure.logging import configure_logging

HOME = "Resumen"
PRODUCT = "Producto"
SETTINGS = "Ajustes"
STEP_PAGES = {PRODUCT, "Oportunidades", "Inventario", "Operaciones"}


@dataclass(frozen=True, slots=True)
class View:
    title: str
    url_path: str
    icon: str
    purpose: str
    render: Callable[[Page], None]
    pro_only: bool = False  # en el modo sencillo no sale en el menú, pero se puede abrir

    @property
    def picture(self) -> str:
        """La zapatilla de fondo de la página, en ``static/zapatillas``."""
        return f"{self.url_path or 'resumen'}.png"


SECTIONS = {
    "Inicio": (
        View(
            "Resumen", "", "home", "Tu capital, lo ganado y lo que pide atención.", overview.render
        ),
    ),
    "Mercado": (
        View(
            "Fichas",
            "fichas",
            "style",
            "Pares con la cuenta hecha: ejemplos conocidos y los que prepares tú.",
            deal_sheets.render,
        ),
        View(
            "Calculadora",
            "calculadora",
            "calculate",
            "Comprueba al momento si una compra saldría a cuenta.",
            calculator.render,
        ),
        View(
            "Oportunidades",
            "oportunidades",
            "search_insights",
            "Compara productos y decide cuáles merece la pena revisar.",
            opportunities.render,
        ),
        View(
            PRODUCT,
            "producto",
            "sell",
            "Tallas, histórico de precios y entrada de datos.",
            product.render,
        ),
        View(
            "Lanzamientos",
            "lanzamientos",
            "rocket_launch",
            "Fechas de salida, con su fuente y su grado de confirmación.",
            drops.render,
            pro_only=True,
        ),
    ),
    "Cartera": (
        View(
            "Inventario",
            "inventario",
            "inventory_2",
            "Lo que tienes en stock, cuánto costó y desde cuándo.",
            inventory.render,
        ),
        View(
            "Operaciones",
            "operaciones",
            "receipt_long",
            "Anota y corrige tus compras, ventas y devoluciones.",
            operations.render,
        ),
        View(
            "Vender",
            "vender",
            "storefront",
            "Cuánto pedir, qué oferta aceptar y el anuncio listo para copiar.",
            sell.render,
        ),
    ),
    "Análisis": (
        View(
            "Backtesting",
            "backtesting",
            "history",
            "Comprueba cuánto se habrían equivocado las estimaciones.",
            backtest.render,
            pro_only=True,
        ),
    ),
    "Configuración": (
        View(
            "Tarifas", "tarifas", "percent", "Comisiones de cada marketplace y región.", fees.render
        ),
        View(
            SETTINGS,
            "ajustes",
            "tune",
            "Conexiones, avisos y presupuesto, sin tocar archivos.",
            settings_page.render,
        ),
        View(
            "Fuentes y sistema",
            "sistema",
            "settings",
            "Tareas, fuentes de datos, errores y límites de capital.",
            system.render,
            pro_only=True,
        ),
    ),
    "Ayuda": (
        View(
            GUIDE,
            "guia",
            "menu_book",
            "Qué hace ResellBot, por dónde empezar y qué significa cada cosa.",
            guide.render,
        ),
    ),
}


@st.cache_resource
def _session_factory(database_url: str) -> sessionmaker[Session]:
    engine = create_db_engine(database_url)
    create_schema_if_empty(engine, database_url)
    return create_session_factory(engine)


def _stop_if_outdated(session: Session, database_url: str) -> None:
    if on_community_cloud():
        # Allí no hay consola ni datos que cuidar: que una actualización no deje el panel parado.
        upgrade_if_needed(session.get_bind(), database_url)
    inspector = inspect(session.get_bind())
    if is_up_to_date(inspector):
        return
    st.error("La base de datos no está al día. Ejecuta: python scripts/init_db.py")
    if can_upgrade(inspector):
        st.caption("También puedes hacerlo aquí. Antes se guarda una copia de seguridad.")
        if st.button("Copiar y actualizar la base de datos", key="upgrade"):
            try:
                backup_and_upgrade(database_url)
            except BackupError as exc:
                st.error(str(exc))
                st.stop()
            st.session_state["flash"] = "Base de datos actualizada."
            st.rerun()
    st.stop()


def _show_invalid_settings(exc: ValidationError) -> None:
    st.error("La configuración no es válida. Corrígela en .env y reinicia el panel.")
    for error in exc.errors(include_input=False, include_url=False, include_context=False):
        name = "__".join(str(part) for part in error["loc"]).upper()
        st.markdown(f"- {name + ': ' if name else ''}{error['msg']}")


def _pages(views: dict[str, tuple[str, View]], *, simple: bool) -> dict[str, StreamlitPage]:
    return {
        title: st.Page(
            view.render,
            title=title,
            icon=f":material/{view.icon}:",
            url_path=view.url_path,
            default=not view.url_path,
            visibility="hidden" if simple and view.pro_only else "visible",
        )
        for title, (_, view) in views.items()
    }


def _menu(pages: dict[str, StreamlitPage]) -> dict[str, list[StreamlitPage]]:
    return {section: [pages[v.title] for v in group] for section, group in SECTIONS.items()}


def main() -> None:
    try:
        settings = get_settings()
    except ValidationError as exc:
        _show_invalid_settings(exc)
        return
    configure_logging(settings)
    prefix = "[SIMULACIÓN] " if settings.simulation_mode else ""
    st.set_page_config(page_title=f"{prefix}ResellBot", layout="wide")
    apply_style()
    views = {view.title: (section, view) for section, group in SECTIONS.items() for view in group}
    if not is_allowed(settings):
        # Registra las direcciones para que, tras la contraseña, se abra la página pedida.
        st.navigation(_menu(_pages(views, simple=False)), position="hidden")
        return
    sessions = _session_factory(settings.database_url)
    simple = current_mode(sessions) is Mode.SIMPLE
    pages = _pages(views, simple=simple)
    restore_remembered()
    st.logo(LOGO, size="large")
    chosen = st.navigation(_menu(pages), expanded=True)
    # Un enlace de Telegram (/?producto=3) abre directamente la ficha, solo al entrar.
    linked = st.query_params.get("producto")
    if not st.session_state.get("entered"):
        st.session_state["entered"] = True
        if linked and chosen is not pages[PRODUCT]:
            st.switch_page(pages[PRODUCT], query_params={"producto": linked})
    section, view = views[chosen.title]
    st.set_page_config(page_title=f"{prefix}{view.title} · ResellBot")
    if settings.simulation_mode:
        st.sidebar.warning("**SIMULACIÓN**")
    show_switch(sessions, section, view.title, pages)
    if chosen is not pages[SETTINGS]:
        show_update_notice(settings, pages[SETTINGS])
    finish_pending_backup(settings)
    status = show_header(
        view.title,
        view.purpose,
        view.picture,
        simulation=settings.simulation_mode,
        cloud=on_community_cloud(),
        brief=simple and view.title != HOME,
    )
    if simple and view.pro_only:
        st.info("Esta página es del modo Pro: tiene más detalle y no sale en el menú sencillo.")
    with sessions() as session:
        _stop_if_outdated(session, settings.database_url)
        show_data_status(status, session, settings.timezone)
        notice = st.empty()
        if flash := st.session_state.pop("flash", None):
            notice.success(flash)
            if simple:
                st.session_state.setdefault(SCROLL_TO, "step_reminder")
            # El aviso de arriba no se ve si el formulario estaba más abajo.
            st.toast(flash.splitlines()[0], icon=":material/check:")
        elif hint := st.session_state.pop("hint", None):
            notice.info(hint)
        page = Page(session, settings, sessions, pages, simple)
        if simple and view.title in STEP_PAGES:
            show_step_reminder(page)
        view.render(page)
        scroll_to_target()


main()

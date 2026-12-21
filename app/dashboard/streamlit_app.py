"""Panel local. Presenta datos y llama a los casos de uso; no contiene fórmulas.

Ejecutar desde la raíz del proyecto: ``streamlit run app/dashboard/streamlit_app.py``
"""

from __future__ import annotations

import streamlit as st
from sqlalchemy import inspect
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.dashboard.common import Page
from app.dashboard.views import (
    backtest,
    drops,
    fees,
    inventory,
    operations,
    opportunities,
    overview,
    product,
    system,
)
from app.infrastructure.database.backup import BackupError
from app.infrastructure.database.migrate import (
    backup_and_upgrade,
    can_upgrade,
    create_schema_if_empty,
    is_up_to_date,
)
from app.infrastructure.database.session import create_db_engine, create_session_factory
from app.infrastructure.logging import configure_logging

PAGES = {
    "Resumen": overview.render,
    "Oportunidades": opportunities.render,
    "Producto": product.render,
    "Inventario": inventory.render,
    "Operaciones": operations.render,
    "Lanzamientos": drops.render,
    "Tarifas": fees.render,
    "Backtesting": backtest.render,
    "Fuentes y sistema": system.render,
}
# Fija en pantalla aunque se desplace la página.
SIMULATION_BADGE = """
<div style="position:fixed;bottom:16px;right:16px;z-index:1000;background:#fbb315;color:#191919;
font-weight:700;padding:6px 14px;border-radius:6px;letter-spacing:.05em">SIMULACIÓN</div>
"""


@st.cache_resource
def _session_factory(database_url: str) -> sessionmaker[Session]:
    engine = create_db_engine(database_url)
    create_schema_if_empty(engine, database_url)
    return create_session_factory(engine)


def _stop_if_outdated(session: Session, database_url: str) -> None:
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


def _show_mode(simulation: bool) -> None:
    if simulation:
        st.html(SIMULATION_BADGE)
        st.warning(
            "**SIMULACIÓN**: lo que registres se guarda como simulado, aparte de lo real. "
            "Para registrar operaciones reales, pon SIMULATION_MODE=false y reinicia."
        )
    else:
        st.info("Modo real: registras compras y ventas tuyas. ResellBot nunca compra ni vende.")


def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    title = "[SIMULACIÓN] ResellBot" if settings.simulation_mode else "ResellBot"
    st.set_page_config(page_title=title, layout="wide")
    # Un enlace de Telegram (?producto=3) abre directamente la ficha.
    if "page" not in st.session_state and "producto" in st.query_params:
        st.session_state["page"] = "Producto"
    st.sidebar.title("ResellBot")
    chosen = st.sidebar.radio("Página", list(PAGES), key="page")
    if settings.simulation_mode:
        st.sidebar.warning("**SIMULACIÓN**")
    st.title(chosen)
    _show_mode(settings.simulation_mode)
    sessions = _session_factory(settings.database_url)
    with sessions() as session:
        _stop_if_outdated(session, settings.database_url)
        notice = st.empty()
        if flash := st.session_state.pop("flash", None):
            notice.success(flash)
        PAGES[chosen](Page(session, settings, sessions))


main()

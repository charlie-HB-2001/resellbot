"""Piezas compartidas por las páginas del panel."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from uuid import uuid4

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from streamlit.delta_generator import DeltaGenerator
from streamlit.navigation.page import StreamlitPage

from app.application import opportunities, products
from app.application.errors import PERSISTENCE_MESSAGE, ApplicationError
from app.application.tasks import TaskServices
from app.config import Settings
from app.domain.errors import ErrorKind
from app.domain.models import Recommendation
from app.infrastructure.connectors.base import ConnectorError
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.models import Opportunity, Variant
from app.infrastructure.telegram.client import build_notifier

logger = logging.getLogger(__name__)

SCROLL_TO = "scroll_to"  # clave del bloque que debe quedar a la vista
LAST_VARIANT = "last_variant"  # la última talla mirada o calculada

# Numeraciones para una talla escrita solo con su número. Primero, la de aquí.
SIZE_SYSTEMS = {
    "EU": "EU (la española)",
    "US M": "US de hombre",
    "US W": "US de mujer",
    "UK": "UK",
}


@dataclass(frozen=True, slots=True)
class Page:
    """Lo que necesita cada página para mostrarse."""

    session: Session
    settings: Settings
    sessions: sessionmaker[Session]
    pages: Mapping[str, StreamlitPage]
    simple: bool  # modo sencillo: solo lo esencial de cada página

    def services(self) -> TaskServices:
        return TaskServices(
            self.settings, build_notifier(self.settings), build_connectors(self.settings)
        )


def submit(session: Session, action: Callable[[], str], form: str | None = None) -> None:
    """Ejecuta una acción del usuario: confirma y avisa, o muestra el error.

    ``form`` renueva su clave de idempotencia y olvida su borrador al terminar bien.
    """
    try:
        message = action()
        session.commit()
    except (ApplicationError, ConnectorError, ValueError) as exc:
        session.rollback()
        st.error(str(exc))
        return
    except SQLAlchemyError as exc:
        session.rollback()
        logger.error(
            "Error de base de datos",
            exc_info=exc,
            extra={"error_kind": ErrorKind.PERSISTENCE.value},
        )
        st.error(PERSISTENCE_MESSAGE)
        return
    if form is not None:
        st.session_state.pop(f"idempotency_{form}", None)
        st.session_state.pop(draft_key(form), None)
    st.session_state["flash"] = message
    st.rerun()


def open_form(page: Page, title: str, form: str | None = None, hint: str | None = None) -> None:
    """Lleva a otra página con su formulario ``form`` ya desplegado."""
    if form is not None:
        st.session_state[form] = True
        st.session_state[SCROLL_TO] = form
    if hint is not None:
        st.session_state["hint"] = hint
    st.switch_page(page.pages[title])


def scroll_to_target() -> None:
    """Lleva a lo recién abierto o calculado: en el móvil suele quedar fuera de lo que se ve."""
    if target := st.session_state.pop(SCROLL_TO, None):
        # La clave es un nombre fijo del código, nunca un texto del usuario. Se insiste un poco
        # porque la página todavía se está dibujando.
        st.html(
            f"""<script>
            for (const wait of [150, 500, 1000]) setTimeout(() => {{
              document.querySelector(".st-key-{target}")?.scrollIntoView({{block: "start"}});
            }}, wait);
            </script>""",
            unsafe_allow_javascript=True,
        )


def form_expander(title: str, key: str) -> DeltaGenerator:
    """Desplegable que ``open_form`` puede abrir desde otra página."""
    return st.expander(title, key=key, on_change="rerun")


def draft_key(form: str) -> str:
    """Dónde se guarda lo que un formulario tiene pendiente de revisar."""
    return f"draft_{form}"


def idempotency_key(form: str) -> str:
    """Clave del formulario abierto: un doble clic no registra dos operaciones."""
    return st.session_state.setdefault(f"idempotency_{form}", uuid4().hex)


def texts[T](options: Iterable[T], to_text: Callable[[T], str]) -> Callable[[T], str]:
    """Textos de una lista desplegable, calculados mientras la sesión está abierta.

    Streamlit puede volver a pedirlos cuando la sesión de base de datos ya se cerró.
    """
    return {option: to_text(option) for option in options}.__getitem__


def load_variants(session: Session) -> dict[int, Variant]:
    return {v.id: v for product in products.list_products(session) for v in product.variants}


def variant_select(variants: dict[int, Variant], key: str, name: str = "Variante") -> int | None:
    # Se propone la que se estaba mirando, para no buscarla otra vez en cada página.
    if key not in st.session_state and st.session_state.get(LAST_VARIANT) in variants:
        st.session_state[key] = st.session_state[LAST_VARIANT]
    return st.selectbox(
        name,
        list(variants),
        format_func=texts(variants, lambda i: products.variant_label(variants[i])),
        key=key,
    )


def recommendation_text(opportunity: Opportunity) -> str:
    if opportunity.recommendation is None:
        return "Sin recomendación"
    return opportunities.RECOMMENDATION_LABELS[Recommendation(opportunity.recommendation)]

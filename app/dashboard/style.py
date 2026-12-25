"""La estética del panel: lo que el tema de ``.streamlit/config.toml`` no alcanza.

Las reglas de ``panel.css`` se apoyan en las claves (``key``) de los contenedores y en los
``data-testid`` de Streamlit. Si una versión nueva cambia alguno, se pierde el adorno, no la
función.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

HERE = Path(__file__).parent
LOGO = HERE / "static" / "logo.svg"  # Streamlit sirve esa carpeta en app/static


def apply_style() -> None:
    st.html(HERE / "panel.css")

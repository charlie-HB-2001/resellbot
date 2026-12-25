"""Hacer, descargar y restaurar copias de seguridad desde el panel de este equipo."""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path

import streamlit as st

from app.dashboard.common import Page
from app.dashboard.formatting import local_time
from app.infrastructure.database.backup import (
    BackupError,
    daily_backup,
    list_backups,
    list_daily_backups,
    sqlite_path_from_url,
)
from app.infrastructure.database.migrate import restore_live

RESTORED = "backups_restored"


def show_backups(page: Page) -> None:
    try:
        path = sqlite_path_from_url(page.settings.database_url)
    except BackupError as exc:
        st.info(str(exc))
        return
    st.write(
        "Se hace una copia al día en este equipo. Si el disco se estropea se pierden también: "
        "descarga una de vez en cuando y guárdala en otro sitio."
    )
    row = st.container(horizontal=True)
    if row.button("Hacer una copia ahora", icon=":material/save:", key="backup_now"):
        _back_up(page, path)
    if found := list_daily_backups(path):
        row.download_button(
            "Descargar la última",
            found[0].read_bytes,  # se lee al pulsar, no en cada visita
            found[0].name,
            "application/vnd.sqlite3",
            icon=":material/download:",
            on_click="ignore",
            key="download_backup",
        )
        st.caption(f"La última es del {_date(page, found[0])}.")
    _restore(page, path)


def _date(page: Page, backup: Path) -> str:
    return local_time(datetime.fromtimestamp(backup.stat().st_mtime, UTC), page.settings.timezone)


def _back_up(page: Page, path: Path) -> None:
    unarchivable = [
        c.info.source_name
        for c in page.services().connectors.values()
        if c.info.max_retention is not None
    ]
    try:
        daily_backup(path, keep=page.settings.backup_keep, unarchivable_sources=unarchivable)
    except (BackupError, OSError) as exc:
        st.error(f"No se ha podido hacer la copia: {exc}")
        return
    st.session_state["flash"] = "Copia hecha y comprobada."
    st.rerun()


def _restore(page: Page, path: Path) -> None:
    version = st.session_state.get(RESTORED, 0)
    with st.expander("Restaurar una copia", key="restore_expander"):
        st.write(
            "Vuelves a como estaba todo el día de la copia. Lo que has apuntado después "
            "desaparece del panel, aunque antes se guarda una copia por si quieres volver."
        )
        saved = list_backups(path)
        chosen = st.selectbox(
            "Copia de este equipo",
            saved,
            index=None,
            format_func=lambda copy: f"{_date(page, copy)} · {copy.name}",
            placeholder="Elige una" if saved else "Todavía no hay ninguna",
            key=f"restore_copy_{version}",
        )
        uploaded = st.file_uploader(
            "O un archivo que descargaste", type=["db"], key=f"restore_file_{version}"
        )
        st.caption(
            "Las claves y los ajustes no van en la copia: se quedan como están. Las copias diarias "
            "no llevan los precios de StockX: vuelven con la siguiente consulta."
        )
        sure = st.checkbox(
            "Entiendo que se sustituye lo que hay ahora", key=f"restore_sure_{version}"
        )
        ready = sure and (chosen is not None or uploaded is not None)
        if not st.button("Restaurar", key="restore", disabled=not ready):
            return
        # La base no se puede sustituir mientras esta misma página la está leyendo.
        page.session.close()
        try:
            if uploaded is not None:
                previous = _restore_upload(uploaded.getvalue(), page.settings.database_url)
            else:
                previous = restore_live(chosen, page.settings.database_url)
        except BackupError as exc:
            st.error(str(exc))
            return
        except OSError as exc:
            st.error(f"No se ha podido leer o escribir la copia ({type(exc).__name__}).")
            return
        st.session_state[RESTORED] = version + 1
        st.session_state["flash"] = f"Copia restaurada. Lo que había antes está en {previous.name}."
        st.rerun()


def _restore_upload(content: bytes, database_url: str) -> Path:
    with tempfile.TemporaryDirectory(prefix="resellbot-", ignore_cleanup_errors=True) as folder:
        file = Path(folder) / "copia.db"
        file.write_bytes(content)
        return restore_live(file, database_url)

"""Hacer, descargar y restaurar copias de seguridad desde el panel de este equipo."""

from __future__ import annotations

import logging
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import streamlit as st

from app.application.backups import finish_backup, make_backup
from app.application.settings_editor import save_settings
from app.config import Settings
from app.dashboard.access import settings_locked
from app.dashboard.common import Page, submit
from app.dashboard.formatting import local_time
from app.infrastructure.database.backup import (
    BackupError,
    copies_in_folder,
    list_backups,
    list_daily_backups,
    sqlite_path_from_url,
)
from app.infrastructure.database.migrate import restore_live

RESTORED = "backups_restored"
NEXT_COPY = "backup_folder_next"
COPY_EVERY = timedelta(minutes=10)
logger = logging.getLogger(__name__)


def finish_pending_backup(settings: Settings) -> None:
    """De vez en cuando, con el panel abierto. Si falla se ve en «Ajustes > Copias»."""
    now = datetime.now(UTC)
    if settings.backup_folder is None or now < st.session_state.get(NEXT_COPY, now):
        return
    st.session_state[NEXT_COPY] = now + COPY_EVERY
    if settings_locked(settings):
        return
    try:
        finish_backup(settings)
    except (BackupError, OSError) as exc:
        logger.warning("Copia sin llevar a la otra carpeta", extra={"error": type(exc).__name__})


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
        _back_up(page)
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
    _other_folder(page, found[0] if found else None)
    _restore(page, path)


def _date(page: Page, backup: Path) -> str:
    return local_time(datetime.fromtimestamp(backup.stat().st_mtime, UTC), page.settings.timezone)


def _back_up(page: Page) -> None:
    try:
        made = make_backup(page.settings, page.services().connectors.values())
    except (BackupError, OSError, sqlite3.Error) as exc:
        reason = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
        st.error(f"No se ha podido hacer la copia: {reason}")
        return
    if made.folder_error is not None:
        st.warning(f"Copia hecha solo en este equipo. {made.folder_error}.")
        return
    st.session_state["flash"] = "Copia hecha y comprobada."
    st.rerun()


def _other_folder(page: Page, latest: Path | None) -> None:
    """Una segunda carpeta: si se estropea el disco, las copias de aquí no sirven."""
    current = page.settings.backup_folder
    with st.form("backup_folder"):
        folder = st.text_input(
            "Guardar cada copia también en esta carpeta",
            current or "",
            key="set_backup_folder",
            placeholder=r"C:\Users\tu nombre\OneDrive\Copias ResellBot",
            help="Una de OneDrive o de otro disco. Tiene que existir ya. Vacío: solo aquí. Lleva "
            "tus compras y ventas, pero no tus claves. En Windows se lleva al abrir el panel.",
        ).strip()
        if st.form_submit_button("Guardar carpeta"):

            def save() -> str:
                if folder and not Path(folder).is_dir():
                    raise ValueError(f"No existe la carpeta {folder}. Créala antes.")
                save_settings({"BACKUP_FOLDER": folder})
                return (
                    "Carpeta guardada. Haz una copia ahora para comprobarla."
                    if folder
                    else "Las copias se guardan solo en este equipo."
                )

            submit(page.session, save)
    if current is None or latest is None:
        return
    try:
        copies = copies_in_folder(Path(current), latest.name) if Path(current).is_dir() else []
        if copies:
            st.caption(f"En esa carpeta, la última es del {_date(page, copies[0])}.")
        else:
            st.warning("En esa carpeta no hay ninguna copia. Comprueba que existe y haz una.")
    except OSError as exc:
        st.warning(f"No se puede leer esa carpeta ({type(exc).__name__}).")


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

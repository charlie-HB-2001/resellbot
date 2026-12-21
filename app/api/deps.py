"""Dependencias compartidas por las rutas."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.application.alerts import Notifier
from app.config import Settings


def get_session(request: Request) -> Iterator[Session]:
    """Sesión por petición; lo que la ruta no confirme con ``commit`` se descarta."""
    with request.app.state.session_factory() as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_notifier(request: Request) -> Notifier | None:
    return request.app.state.notifier


def get_simulation(request: Request) -> bool:
    return request.app.state.settings.simulation_mode


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
NotifierDep = Annotated[Notifier | None, Depends(get_notifier)]
SimulationDep = Annotated[bool, Depends(get_simulation)]

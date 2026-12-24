from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta

from fastapi import APIRouter

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas import ConnectorRunOut
from app.application.connectors import run_connector
from app.application.errors import NotFoundError
from app.infrastructure.connectors.registry import build_connectors

router = APIRouter(prefix="/connectors", tags=["conectores"])


@router.get("")
def list_connectors(settings: SettingsDep) -> list[dict[str, object]]:
    listed = []
    for key, connector in build_connectors(settings).items():
        info, availability = connector.info, connector.availability()
        listed.append(
            {
                "key": key,
                "source_name": info.source_name,
                "source_type": info.source_type.value,
                "access_method": info.access_method,
                "permission_verified": info.permission_verified,
                "permission_note": info.permission_note,
                "min_interval_seconds": int(info.min_interval.total_seconds()),
                "policy": asdict(info.policy),
                "available": availability.available,
                "reason": availability.reason,
            }
        )
    return listed


@router.post("/{key}/run", response_model=ConnectorRunOut)
def run(key: str, session: SessionDep, settings: SettingsDep):
    connector = build_connectors(settings).get(key)
    if connector is None:
        raise NotFoundError(f"No existe el conector {key!r}")
    minutes = settings.connector_intervals_minutes.get(key)
    interval = timedelta(minutes=minutes) if minutes else None
    return run_connector(session, connector, interval=interval)

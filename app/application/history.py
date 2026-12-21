"""Historial de compras y ventas: solo se añade, nunca se edita."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.models import ChangeKind, RecordType
from app.infrastructure.database.models import OperationChange


def _plain(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def record_change(
    session: Session,
    record_type: RecordType,
    record_id: int,
    kind: ChangeKind,
    *,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    reason: str | None = None,
) -> OperationChange | None:
    """Anota solo los campos que cambian; sin cambios ni motivo no anota nada."""
    before, after = before or {}, after or {}
    changes = {
        name: [_plain(before.get(name)), _plain(value)]
        for name, value in after.items()
        if before.get(name) != value
    }
    if not changes and not (reason and kind is ChangeKind.LIMIT_OVERRIDE):
        return None
    change = OperationChange(
        record_type=record_type.value,
        record_id=record_id,
        kind=kind.value,
        changes=json.dumps(changes, ensure_ascii=False),
        reason=reason,
    )
    session.add(change)
    session.flush()
    return change


def list_changes(
    session: Session, record_type: RecordType, record_id: int
) -> list[OperationChange]:
    """Cambios de un registro, del más reciente al más antiguo."""
    return list(
        session.scalars(
            select(OperationChange)
            .where(
                OperationChange.record_type == RecordType(record_type).value,
                OperationChange.record_id == record_id,
            )
            .order_by(OperationChange.id.desc())
        )
    )

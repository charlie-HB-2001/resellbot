from __future__ import annotations

from fastapi import APIRouter
from pydantic import AwareDatetime

from app.api.deps import SessionDep
from app.api.schemas import DropCreate, DropOut, DropUpdate, SourceCreate, SourceOut
from app.application import connectors, drops
from app.domain.models import ReleaseStatus, is_confirmed_release
from app.infrastructure.database.models import Drop

router = APIRouter(tags=["lanzamientos"])


def _drop_out(drop: Drop) -> DropOut:
    columns = {name: getattr(drop, name) for name in DropOut.model_fields if name != "is_confirmed"}
    return DropOut(**columns, is_confirmed=is_confirmed_release(ReleaseStatus(drop.release_status)))


@router.get("/sources", response_model=list[SourceOut])
def list_sources(session: SessionDep):
    return drops.list_sources(session)


@router.post("/sources", response_model=SourceOut, status_code=201)
def create_source(body: SourceCreate, session: SessionDep):
    source = drops.create_source(session, **body.model_dump())
    session.commit()
    return source


@router.post("/sources/{source_id}/resume", response_model=SourceOut)
def resume_source(source_id: int, session: SessionDep):
    """Reactiva una fuente suspendida por errores."""
    source = connectors.resume_source(session, source_id)
    session.commit()
    return source


@router.get("/drops")
def list_drops(
    session: SessionDep, confirmed_only: bool = False, release_from: AwareDatetime | None = None
) -> list[DropOut]:
    found = drops.list_drops(session, confirmed_only=confirmed_only, release_from=release_from)
    return [_drop_out(drop) for drop in found]


@router.post("/drops", status_code=201)
def create_drop(body: DropCreate, session: SessionDep) -> DropOut:
    drop = drops.create_drop(session, **body.model_dump())
    session.commit()
    return _drop_out(drop)


@router.patch("/drops/{drop_id}")
def update_drop(drop_id: int, body: DropUpdate, session: SessionDep) -> DropOut:
    drop = drops.update_drop(session, drop_id, body.model_dump(exclude_unset=True))
    session.commit()
    return _drop_out(drop)

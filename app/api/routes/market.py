from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep
from app.api.schemas import FeeScheduleCreate, FeeScheduleOut, ObservationCreate, ObservationOut
from app.application import fees, market_data

router = APIRouter(tags=["mercado"])


@router.post("/observations", response_model=ObservationOut, status_code=201)
def add_observation(body: ObservationCreate, session: SessionDep):
    """Añade un precio observado a mano. Un anuncio no es una venta."""
    observation = market_data.add_manual_observation(session, **body.model_dump())
    session.commit()
    return observation


@router.get("/fees", response_model=list[FeeScheduleOut])
def list_fees(session: SessionDep):
    """Tarifa vigente de cada marketplace y región."""
    return fees.list_fee_schedules(session)


@router.post("/fees", response_model=FeeScheduleOut, status_code=201)
def create_fee(body: FeeScheduleCreate, session: SessionDep):
    """Añade una tarifa; la anterior del mismo marketplace y región se conserva."""
    fee = fees.create_fee_schedule(session, **body.model_dump())
    session.commit()
    return fee

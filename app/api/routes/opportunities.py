from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import NotifierDep, SessionDep, SettingsDep
from app.api.schemas import (
    BacktestDecisionOut,
    BacktestIn,
    BacktestMetricsOut,
    BacktestOut,
    OpportunityCalculate,
    OpportunityCalculated,
    OpportunityOut,
    OpportunityStatusUpdate,
)
from app.application import alerts, backtesting, opportunities
from app.domain.profitability import AcquisitionCosts, SellingCosts

router = APIRouter(prefix="/opportunities", tags=["oportunidades"])


@router.get("", response_model=list[OpportunityOut])
def list_opportunities(
    session: SessionDep,
    include_closed: bool = False,
    min_score: Annotated[int, Query(ge=0, le=100)] = 0,
):
    return opportunities.list_opportunities(
        session, include_closed=include_closed, min_score=min_score
    )


def _costs(body: OpportunityCalculate) -> tuple[AcquisitionCosts, SellingCosts]:
    return (
        AcquisitionCosts(
            unit_price_minor=body.purchase_price_minor,
            inbound_shipping_minor=body.inbound_shipping_minor,
            taxes_minor=body.taxes_minor,
            other_costs_minor=body.other_acquisition_costs_minor,
        ),
        SellingCosts(
            fee_basis_points=body.fee_basis_points,
            fixed_fee_minor=body.fixed_fee_minor,
            outbound_shipping_minor=body.outbound_shipping_minor,
            other_costs_minor=body.other_selling_costs_minor,
        ),
    )


@router.post("/calculate", status_code=201)
def calculate(
    body: OpportunityCalculate, session: SessionDep, settings: SettingsDep, notifier: NotifierDep
) -> OpportunityCalculated:
    """Calcula y guarda una estimación; avisa por Telegram si supera el umbral."""
    opportunity = opportunities.calculate_opportunity(
        session,
        body.variant_id,
        *_costs(body),
        condition=body.condition,
        region=body.region,
        fee_schedule_id=body.fee_schedule_id,
        config=settings.analysis,
    )
    session.commit()
    outcome = alerts.alert_opportunity(
        session,
        opportunity,
        notifier,
        min_score=settings.alert_min_score,
        simulation=settings.simulation_mode,
    )
    return OpportunityCalculated(
        opportunity=OpportunityOut.model_validate(opportunity), alert=outcome.value
    )


@router.post("/backtest")
def backtest(body: BacktestIn, session: SessionDep, settings: SettingsDep) -> BacktestOut:
    """Simula decisiones pasadas y las compara con ventas posteriores. No guarda nada."""
    result = backtesting.backtest_variant(
        session,
        body.variant_id,
        *_costs(body),
        start=body.start,
        end=body.end,
        step_days=body.step_days,
        horizon_days=body.horizon_days,
        condition=body.condition,
        region=body.region,
        fee_schedule_id=body.fee_schedule_id,
        only_recorded=body.only_recorded,
        config=settings.analysis,
    )
    return BacktestOut(
        warning=backtesting.BACKTEST_WARNING,
        uses_demo_data=result.uses_demo_data,
        metrics=BacktestMetricsOut.model_validate(result.report.metrics),
        decisions=[BacktestDecisionOut.model_validate(d) for d in result.report.decisions],
    )


@router.post("/alerts")
def send_pending_alerts(
    session: SessionDep, settings: SettingsDep, notifier: NotifierDep
) -> dict[str, int]:
    """Reintenta las alertas pendientes. Solo envía mensajes informativos."""
    counts = alerts.send_pending_alerts(
        session,
        notifier,
        min_score=settings.alert_min_score,
        simulation=settings.simulation_mode,
    )
    return {outcome.value: count for outcome, count in counts.items()}


@router.get("/{opportunity_id}", response_model=OpportunityOut)
def get_opportunity(opportunity_id: int, session: SessionDep):
    return opportunities.get_opportunity(session, opportunity_id)


@router.patch("/{opportunity_id}", response_model=OpportunityOut)
def set_status(opportunity_id: int, body: OpportunityStatusUpdate, session: SessionDep):
    opportunity = opportunities.set_opportunity_status(session, opportunity_id, body.status)
    session.commit()
    return opportunity

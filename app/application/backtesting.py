"""Caso de uso de backtesting. Solo lee: no guarda oportunidades ni envía alertas."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.application.errors import RuleViolation
from app.application.opportunities import load_price_points, lookback, prepare_request
from app.application.products import get_variant
from app.domain.analysis_config import AnalysisConfig
from app.domain.backtesting import BacktestReport, run_backtest
from app.domain.models import Condition
from app.domain.profitability import AcquisitionCosts, SellingCosts

MAX_DECISIONS = 200
BACKTEST_WARNING = (
    "Simulación con datos pasados: no demuestra que el sistema sea rentable. Las fechas "
    "cercanas comparten datos y los costes se suponen constantes."
)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    report: BacktestReport
    uses_demo_data: bool


def backtest_variant(
    session: Session,
    variant_id: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    *,
    start: datetime,
    end: datetime,
    step_days: int = 7,
    horizon_days: int = 30,
    condition: Condition = Condition.NEW,
    region: str | None = None,
    fee_schedule_id: int | None = None,
    only_recorded: bool = False,
    config: AnalysisConfig | None = None,
    now: datetime | None = None,
) -> BacktestResult:
    """Repite el análisis de una variante cada ``step_days`` entre dos fechas."""
    now = now or datetime.now(UTC)
    if start.tzinfo is None or end.tzinfo is None:
        raise RuleViolation("Las fechas deben incluir zona horaria")
    if start > end:
        raise RuleViolation("La fecha inicial es posterior a la final")
    if end > now:
        raise RuleViolation("La fecha final no puede estar en el futuro")
    if step_days < 1 or horizon_days < 1:
        raise RuleViolation("El intervalo y el horizonte deben ser de al menos 1 día")
    count = (end - start) // timedelta(days=step_days) + 1
    if count > MAX_DECISIONS:
        raise RuleViolation(f"Demasiadas fechas ({count}); el máximo es {MAX_DECISIONS}")
    variant = get_variant(session, variant_id)
    request, _ = prepare_request(
        session,
        variant,
        acquisition,
        selling,
        condition=condition,
        region=region,
        fee_schedule_id=fee_schedule_id,
        config=config or AnalysisConfig(),
    )
    points, is_demo = load_price_points(session, variant.id, start - lookback(request.config), now)
    report = run_backtest(
        points,
        request,
        [start + timedelta(days=step_days * i) for i in range(count)],
        horizon=timedelta(days=horizon_days),
        now=now,
        only_recorded=only_recorded,
    )
    return BacktestResult(report, is_demo)

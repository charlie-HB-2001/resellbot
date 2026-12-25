"""Casos de uso de oportunidades: reunir datos, analizar y guardar.

Las fórmulas viven en el dominio (``analysis`` y los módulos que usa). Aquí se
eligen las observaciones y se guarda todo lo necesario para repetir el cálculo.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.application.errors import ConflictError, RuleViolation, get_or_fail
from app.application.fees import get_current_fee, list_fee_schedules
from app.application.products import get_variant
from app.domain.analysis import Analysis, AnalysisRequest, analyze
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import (
    Condition,
    ObservationType,
    OpportunityStatus,
    Recommendation,
    SourceType,
)
from app.domain.money import BASE_CURRENCY, Money
from app.domain.pricing import (
    LISTING_TYPES,
    PRICE_TYPES,
    PriceBasis,
    PricePoint,
    normalize_region,
    select_comparables,
)
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitEstimate,
    Scenario,
    SellingCosts,
    max_unit_price,
    min_sale_price,
)
from app.domain.scoring import CALCULATION_VERSION, percent, summarize_shortfalls
from app.domain.sources import without_replaced_backups
from app.infrastructure.database.models import (
    FeeSchedule,
    MarketObservation,
    Opportunity,
    Source,
    Variant,
)

OPEN_STATUSES = (OpportunityStatus.WATCH.value, OpportunityStatus.REVIEW.value)
ESTIMATE_WARNING = "Estimación, no beneficio realizado: precios y costes pueden variar."
# Las ventas anteriores a la ventana no se usan, pero se avisa de que existen.
LOOKBACK_DAYS = 365
STATUS_BY_RECOMMENDATION = {
    Recommendation.REVIEW: OpportunityStatus.REVIEW,
    Recommendation.WATCH: OpportunityStatus.WATCH,
    Recommendation.INSUFFICIENT_DATA: OpportunityStatus.WATCH,
    Recommendation.DISCARD: OpportunityStatus.DISMISSED,
}
RECOMMENDATION_LABELS = {
    Recommendation.REVIEW: "Revisar",
    Recommendation.WATCH: "Vigilar",
    Recommendation.DISCARD: "Descartar",
    Recommendation.INSUFFICIENT_DATA: "Datos insuficientes",
}
SCENARIO_LABELS = {
    Scenario.CONSERVATIVE: "Conservador",
    Scenario.BASE: "Base",
    Scenario.OPTIMISTIC: "Optimista (no usar para decidir)",
}


@dataclass(frozen=True, slots=True)
class FeeOrigin:
    """De dónde sale la comisión aplicada."""

    marketplace: str | None = None
    region: str | None = None
    verified_at: datetime | None = None


def _optional_date(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _saved_point(observation: dict[str, Any]) -> PricePoint:
    return PricePoint(
        price_minor=observation["price_minor"],
        observed_at=datetime.fromisoformat(observation["observed_at"]),
        observation_type=ObservationType(observation["type"]),
        currency=observation["currency"],
        condition=Condition(observation["condition"]),
        region=observation["region"],
        source=observation["source"],
    )


def evaluate_inputs(inputs: dict[str, Any]) -> Analysis:
    """Calcula solo a partir de las entradas guardadas; mismo dato, mismo resultado."""
    if inputs["version"] != CALCULATION_VERSION:
        raise RuleViolation(f"Cálculo hecho con otra versión de fórmula: {inputs['version']}")
    points = [_saved_point(o) for o in inputs["observations"]]
    request = AnalysisRequest(
        acquisition=AcquisitionCosts(**inputs["acquisition"]),
        selling=SellingCosts(**inputs["selling"]),
        condition=Condition(inputs["condition"]),
        region=inputs["region"],
        fee_verified_at=_optional_date(inputs["fee"]["verified_at"]),
        config=AnalysisConfig(**inputs["config"]),
    )
    return analyze(points, request, datetime.fromisoformat(inputs["as_of"]))


def _result(analysis: Analysis) -> dict[str, Any]:
    price = analysis.price
    return {
        "scenarios": {name.value: asdict(s) for name, s in analysis.scenarios.items()},
        "price": None
        if price is None
        else asdict(price) | {"spread_basis_points": price.spread_basis_points},
        "components": [asdict(c) for c in analysis.components],
        "summary": summarize_shortfalls(analysis.components),
        "reasons": list(analysis.reasons),
        "risks": [asdict(r) for r in analysis.risks],
        "excluded": {
            "other_currency": analysis.comparables.other_currency,
            "other_condition": analysis.comparables.other_condition,
            "other_region": analysis.comparables.other_region,
        },
    }


def _money(minor: int | None) -> str:
    return "desconocido" if minor is None else str(Money(minor, BASE_CURRENCY))


def _explain_price(analysis: Analysis) -> list[str]:
    price = analysis.price
    if price is None:
        return ["Venta estimada: desconocida."]
    if price.basis is PriceBasis.ASKING_PRICES:
        return [
            f"Precio de referencia: {_money(price.base_minor)}, el anuncio más barato de "
            f"{price.sample_size} en {price.window_days} días. No es una venta."
        ]
    lines = [
        f"Venta estimada: {_money(price.base_minor)} — mediana de {price.sample_size} ventas "
        f"completadas en {price.window_days} días; la última, de hace {price.latest_age_days} días."
    ]
    if price.q1_minor is not None:
        lines.append(
            f"Rango intercuartílico: de {_money(price.q1_minor)} a {_money(price.q3_minor)}."
        )
    else:
        lines.append("Rango intercuartílico: datos insuficientes.")
    return lines


def _explain_fee(inputs: dict[str, Any], base: ProfitEstimate | None) -> str:
    origin, basis_points = inputs["fee"], inputs["selling"]["fee_basis_points"]
    if basis_points is None:
        return "Comisión: desconocida."
    where = "introducida a mano"
    if origin["marketplace"]:
        where = f"tarifa de {origin['marketplace']} ({origin['region']})"
    verified = _optional_date(origin["verified_at"])
    checked = f"verificada el {verified:%d/%m/%Y}" if verified else "sin verificar"
    amount = f"{_money(base.fees_minor)}, " if base else ""
    return f"Comisión: {amount}{percent(basis_points)} más fijo; {where}, {checked}."


def _explain(analysis: Analysis, inputs: dict[str, Any], is_demo: bool) -> str:
    base = analysis.scenarios.get(Scenario.BASE)
    lines = ["DATOS FICTICIOS de demostración."] if is_demo else []
    lines.append(ESTIMATE_WARNING)
    lines.append(f"Resultado: {RECOMMENDATION_LABELS[analysis.recommendation]}.")
    lines += [f"- {reason}" for reason in analysis.reasons]
    lines += _explain_price(analysis)
    cost = AcquisitionCosts(**inputs["acquisition"]).total_minor
    lines.append(f"Coste de adquisición: {_money(cost)}.")
    lines.append(_explain_fee(inputs, base))
    if base:
        lines.append(
            f"Envío: {_money(base.shipping_minor)}; otros: {_money(base.other_costs_minor)}; "
            f"reserva por devoluciones: {_money(base.return_reserve_minor)}."
        )
    for name, scenario in analysis.scenarios.items():
        roi = scenario.roi_basis_points
        lines.append(
            f"{SCENARIO_LABELS[name]}: venta {_money(scenario.sale_price_minor)}, beneficio "
            f"estimado {_money(scenario.profit_minor)}, "
            f"ROI {'no calculable' if roi is None else percent(roi)}."
        )
    if analysis.score is None:
        lines.append(f"Sin puntuación: faltan datos (fórmula {inputs['version']}).")
    else:
        lines.append(f"Puntuación {analysis.score}/100 (fórmula {inputs['version']}):")
        lines += [
            f"- {c.name}: {c.points}/{c.max_points} ({c.reason})" for c in analysis.components
        ]
        if base.profit_minor <= 0:
            lines.append("- Se queda en 0 porque no hay beneficio estimado.")
        if summary := summarize_shortfalls(analysis.components):
            lines.append(summary)
    if excluded := analysis.comparables.excluded:
        lines.append(
            f"Se excluyen {excluded} observaciones de otra moneda, condición o región, o de "
            "condición desconocida."
        )
    lines.append("Riesgos:")
    lines += [f"- {risk.message}" for risk in analysis.risks]
    return "\n".join(lines)


def _market_observations(
    session: Session, variant_id: int, since: datetime, until: datetime
) -> tuple[list[tuple[MarketObservation, str]], bool]:
    """Observaciones con el nombre de su fuente, y si son de demostración."""
    rows = session.execute(
        select(MarketObservation, Source.name, Source.source_type)
        .join(Source)
        .where(
            MarketObservation.variant_id == variant_id,
            MarketObservation.observed_at >= since,
            MarketObservation.observed_at <= until,
            MarketObservation.observation_type.in_([t.value for t in PRICE_TYPES]),
            MarketObservation.discard_reason.is_(None),
        )
        .order_by(MarketObservation.observed_at, MarketObservation.id)
    ).all()
    # Los datos ficticios nunca se mezclan con los reales.
    real = [(obs, name) for obs, name, kind in rows if kind != SourceType.DEMO.value]
    is_demo = bool(rows) and not real
    real = without_replaced_backups(real, lambda row: row[1])
    return real or [(obs, name) for obs, name, _ in rows], is_demo


def load_price_points(
    session: Session, variant_id: int, since: datetime, until: datetime
) -> tuple[list[PricePoint], bool]:
    rows, is_demo = _market_observations(session, variant_id, since, until)
    points = [
        PricePoint(
            price_minor=obs.price_minor,
            observed_at=obs.observed_at,
            observation_type=ObservationType(obs.observation_type),
            currency=obs.currency,
            condition=Condition(obs.condition),
            region=obs.region,
            source=name,
            recorded_at=obs.recorded_at,
        )
        for obs, name in rows
    ]
    return points, is_demo


def lookback(config: AnalysisConfig) -> timedelta:
    return timedelta(days=max(LOOKBACK_DAYS, config.sales_window_days, config.listings_window_days))


def prepare_request(
    session: Session,
    variant: Variant,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    *,
    condition: Condition,
    region: str | None,
    fee_schedule_id: int | None,
    config: AnalysisConfig,
) -> tuple[AnalysisRequest, FeeOrigin]:
    """Completa la petición con la tarifa elegida y la región de la variante."""
    if acquisition.quantity != 1:
        raise RuleViolation("Las oportunidades se calculan por unidad")
    origin = FeeOrigin()
    if fee_schedule_id is not None:
        if selling.fee_basis_points is not None or selling.fixed_fee_minor:
            raise RuleViolation("Elige una tarifa guardada o escribe la comisión, no ambas")
        fee = get_current_fee(session, fee_schedule_id)
        if fee.currency != BASE_CURRENCY:
            raise RuleViolation(f"La tarifa está en {fee.currency}, no en {BASE_CURRENCY}")
        selling = replace(
            selling, fee_basis_points=fee.fee_basis_points, fixed_fee_minor=fee.fixed_fee_minor
        )
        origin = FeeOrigin(fee.marketplace, fee.region, fee.verified_at)
    request = AnalysisRequest(
        acquisition=acquisition,
        selling=selling,
        condition=Condition(condition),
        region=normalize_region(region) or normalize_region(variant.region),
        fee_verified_at=origin.verified_at,
        config=config,
    )
    return request, origin


def _build_inputs(
    request: AnalysisRequest,
    origin: FeeOrigin,
    observations: Sequence[tuple[MarketObservation, str]],
    now: datetime,
) -> dict[str, Any]:
    return {
        "version": CALCULATION_VERSION,
        "as_of": now.isoformat(),
        "currency": BASE_CURRENCY,
        "condition": request.condition.value,
        "region": request.region,
        "acquisition": asdict(request.acquisition),
        "selling": asdict(request.selling),
        "fee": {
            "marketplace": origin.marketplace,
            "region": origin.region,
            "verified_at": origin.verified_at.isoformat() if origin.verified_at else None,
        },
        "config": asdict(request.config),
        "observations": [
            {
                "id": obs.id,
                "type": obs.observation_type,
                "price_minor": obs.price_minor,
                "currency": obs.currency,
                "condition": obs.condition,
                "region": obs.region,
                "source": source,
                "observed_at": obs.observed_at.isoformat(),
            }
            for obs, source in observations
        ],
    }


@dataclass(frozen=True, slots=True)
class _Calculation:
    variant: Variant
    request: AnalysisRequest
    inputs: dict[str, Any]
    analysis: Analysis
    is_demo: bool


def _calculate(
    session: Session,
    variant_id: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    now: datetime,
    *,
    condition: Condition,
    region: str | None,
    fee_schedule_id: int | None,
    config: AnalysisConfig | None,
) -> _Calculation:
    variant = get_variant(session, variant_id)
    request, origin = prepare_request(
        session,
        variant,
        acquisition,
        selling,
        condition=condition,
        region=region,
        fee_schedule_id=fee_schedule_id,
        config=config or AnalysisConfig(),
    )
    observations, is_demo = _market_observations(
        session, variant.id, now - lookback(request.config), now
    )
    inputs = _build_inputs(request, origin, observations, now)
    return _Calculation(variant, request, inputs, evaluate_inputs(inputs), is_demo)


def calculate_opportunity(
    session: Session,
    variant_id: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    condition: Condition = Condition.NEW,
    now: datetime | None = None,
    *,
    region: str | None = None,
    fee_schedule_id: int | None = None,
    config: AnalysisConfig | None = None,
) -> Opportunity:
    """Analiza una compra en EUR y guarda el resultado. El llamador hace ``commit``.

    "Datos insuficientes" es un resultado válido y también se guarda. Las
    oportunidades abiertas anteriores de la misma variante pasan a ``expired``.
    """
    now = now or datetime.now(UTC)
    calculation = _calculate(
        session,
        variant_id,
        acquisition,
        selling,
        now,
        condition=condition,
        region=region,
        fee_schedule_id=fee_schedule_id,
        config=config,
    )
    return _save(session, calculation, now)


def _save(session: Session, calculation: _Calculation, now: datetime) -> Opportunity:
    variant, request, inputs = calculation.variant, calculation.request, calculation.inputs
    analysis, is_demo = calculation.analysis, calculation.is_demo
    base = analysis.scenarios.get(Scenario.BASE)
    session.execute(
        update(Opportunity)
        .where(Opportunity.variant_id == variant.id, Opportunity.status.in_(OPEN_STATUSES))
        .values(status=OpportunityStatus.EXPIRED.value)
    )
    opportunity = Opportunity(
        variant=variant,
        calculated_at=now,
        currency=BASE_CURRENCY,
        estimated_sale_price_minor=base.sale_price_minor if base else None,
        estimated_fees_minor=base.fees_minor if base else None,
        estimated_shipping_minor=request.selling.outbound_shipping_minor,
        estimated_other_costs_minor=request.selling.other_costs_minor,
        estimated_return_reserve_minor=base.return_reserve_minor if base else None,
        estimated_acquisition_cost_minor=request.acquisition.total_minor,
        estimated_profit_minor=base.profit_minor if base else None,
        estimated_roi_basis_points=base.roi_basis_points if base else None,
        score=analysis.score,
        confidence=analysis.confidence.value,
        status=STATUS_BY_RECOMMENDATION[analysis.recommendation].value,
        recommendation=analysis.recommendation.value,
        calculation_version=CALCULATION_VERSION,
        explanation=_explain(analysis, inputs, is_demo),
        calculation_inputs=json.dumps(inputs),
        calculation_result=json.dumps(_result(analysis)),
        uses_demo_data=is_demo,
    )
    session.add(opportunity)
    session.flush()
    return opportunity


def recalculate_opportunity(
    session: Session,
    opportunity: Opportunity,
    config: AnalysisConfig | None = None,
    now: datetime | None = None,
) -> Opportunity | None:
    """Repite un cálculo con los mismos costes y los datos de hoy.

    Aplica la tarifa vigente si el original usaba una guardada. Si el resultado no
    cambia devuelve ``None`` y conserva el cálculo anterior.
    """
    now = now or datetime.now(UTC)
    inputs = json.loads(opportunity.calculation_inputs or "{}")
    if inputs.get("version") != CALCULATION_VERSION:
        return None
    selling, fee_id = SellingCosts(**inputs["selling"]), None
    origin = inputs["fee"]
    if origin["marketplace"]:
        fee_id = next(
            (
                fee.id
                for fee in list_fee_schedules(session)
                if fee.marketplace.lower() == origin["marketplace"].lower()
                and fee.region == origin["region"]
            ),
            None,
        )
        if fee_id is not None:
            selling = replace(selling, fee_basis_points=None, fixed_fee_minor=0)
    calculation = _calculate(
        session,
        opportunity.variant_id,
        AcquisitionCosts(**inputs["acquisition"]),
        selling,
        now,
        condition=Condition(inputs["condition"]),
        region=inputs["region"],
        fee_schedule_id=fee_id,
        config=config,
    )
    analysis = calculation.analysis
    base = analysis.scenarios.get(Scenario.BASE)
    unchanged = (
        opportunity.recommendation == analysis.recommendation.value
        and opportunity.score == analysis.score
        and opportunity.confidence == analysis.confidence.value
        and opportunity.estimated_sale_price_minor == (base.sale_price_minor if base else None)
        and opportunity.estimated_profit_minor == (base.profit_minor if base else None)
        and opportunity.uses_demo_data == calculation.is_demo
    )
    # Lo que el motor ya descartó solo interesa si ahora dice otra cosa.
    still_discarded = (
        opportunity.status == OpportunityStatus.DISMISSED
        and analysis.recommendation is Recommendation.DISCARD
    )
    return None if unchanged or still_discarded else _save(session, calculation, now)


def recalculable_ids(session: Session, variant_id: int | None = None) -> list[int]:
    """Las abiertas y, si es lo último de su variante, las que descartó el propio motor.

    Así vuelven a aparecer cuando suben los precios. Las que descartaste tú no se tocan.
    """
    latest = select(func.max(Opportunity.id)).group_by(Opportunity.variant_id)
    query = select(Opportunity.id).where(
        or_(
            Opportunity.status.in_(OPEN_STATUSES),
            and_(
                Opportunity.status == OpportunityStatus.DISMISSED.value,
                Opportunity.recommendation == Recommendation.DISCARD.value,
                Opportunity.id.in_(latest),
            ),
        )
    )
    if variant_id is not None:
        query = query.where(Opportunity.variant_id == variant_id)
    return list(session.scalars(query.order_by(Opportunity.id)))


def recalculate_variant(
    session: Session, variant_id: int, config: AnalysisConfig, now: datetime | None = None
) -> int:
    """Repite los cálculos vigentes de una variante. Devuelve cuántos han cambiado."""
    found = [get_opportunity(session, i) for i in recalculable_ids(session, variant_id)]
    return sum(recalculate_opportunity(session, o, config, now) is not None for o in found)


def get_opportunity(session: Session, opportunity_id: int) -> Opportunity:
    return get_or_fail(session, Opportunity, opportunity_id, "una oportunidad")


def list_opportunities(
    session: Session,
    *,
    include_closed: bool = False,
    include_demo: bool = True,
    min_score: int = 0,
) -> list[Opportunity]:
    """De mayor a menor puntuación (sin puntuar, al final); por defecto, solo las abiertas."""
    query = select(Opportunity).options(joinedload(Opportunity.variant).joinedload(Variant.product))
    if not include_closed:
        query = query.where(Opportunity.status.in_(OPEN_STATUSES))
    if not include_demo:
        query = query.where(Opportunity.uses_demo_data.is_(False))
    if min_score:
        query = query.where(Opportunity.score >= min_score)
    return list(
        session.scalars(
            query.order_by(Opportunity.score.desc().nulls_last(), Opportunity.calculated_at.desc())
        )
    )


def set_opportunity_status(
    session: Session, opportunity_id: int, status: OpportunityStatus
) -> Opportunity:
    """Cambia el estado a mano. ``purchased`` solo se alcanza registrando la compra."""
    opportunity = get_opportunity(session, opportunity_id)
    status = OpportunityStatus(status)
    if status is OpportunityStatus.PURCHASED:
        raise RuleViolation("Registra la compra para marcar la oportunidad como comprada")
    if opportunity.status in (OpportunityStatus.PURCHASED.value, OpportunityStatus.EXPIRED.value):
        raise ConflictError(f"La oportunidad ya está cerrada ({opportunity.status})")
    opportunity.status = status.value
    session.flush()
    return opportunity


@dataclass(frozen=True, slots=True)
class OpportunityFilter:
    """Filtros combinables. ``None`` o vacío = sin filtrar.

    Un cálculo que no tiene el dato filtrado (p. ej. sin ROI) queda fuera.
    """

    brands: frozenset[str] = frozenset()
    categories: frozenset[str | None] = frozenset()
    sizes: frozenset[str] = frozenset()
    confidences: frozenset[str] = frozenset()
    min_score: int | None = None
    min_roi_basis_points: int | None = None
    max_data_age_days: int | None = None
    uses_demo_data: bool | None = None

    def matches(self, opportunity: Opportunity, now: datetime) -> bool:
        product = opportunity.variant.product
        age = data_age_days(opportunity, now)
        return (
            (not self.brands or product.brand in self.brands)
            and (not self.categories or product.category in self.categories)
            and (not self.sizes or opportunity.variant.size in self.sizes)
            and (not self.confidences or opportunity.confidence in self.confidences)
            and self.uses_demo_data in (None, opportunity.uses_demo_data)
            and _at_least(opportunity.score, self.min_score)
            and _at_least(opportunity.estimated_roi_basis_points, self.min_roi_basis_points)
            and (self.max_data_age_days is None or (age or 0) <= self.max_data_age_days)
            and (self.max_data_age_days is None or age is not None)
        )


def _at_least(value: int | None, minimum: int | None) -> bool:
    return minimum is None or (value is not None and value >= minimum)


def data_age_days(opportunity: Opportunity, now: datetime) -> int | None:
    """Días desde el dato más reciente usado; ``None`` si no se usó ninguno."""
    analysis = opportunity.analysis
    if not analysis or not analysis["price"]:
        return None
    return analysis["price"]["latest_age_days"] + max((now - opportunity.calculated_at).days, 0)


# --- Lectura de un cálculo guardado ------------------------------------------


def conservative_profit(opportunity: Opportunity) -> int | None:
    analysis = opportunity.analysis
    if not analysis or not analysis["scenarios"]:
        return None
    return analysis["scenarios"][Scenario.CONSERVATIVE]["profit_minor"]


def max_purchase_prices(
    opportunity: Opportunity, roi_basis_points: int = 0
) -> dict[Scenario, int | None]:
    """Precio máximo de compra en los escenarios que sirven para decidir (no el optimista).

    Vacío si el precio no sale de ventas completadas: un anuncio no dice cuánto se paga.
    """
    if not comparable_sales(opportunity):
        return {}
    acquisition = AcquisitionCosts(**json.loads(opportunity.calculation_inputs)["acquisition"])
    saved = opportunity.analysis["scenarios"]
    return {
        name: max_unit_price(ProfitEstimate(**saved[name]), acquisition, roi_basis_points)
        for name in (Scenario.CONSERVATIVE, Scenario.BASE)
    }


@dataclass(frozen=True, slots=True)
class SalesSpread:
    """Las ventas comparables repartidas en tramos iguales de precio, de menor a mayor."""

    lowest_minor: int
    highest_minor: int
    counts: tuple[int, ...]  # ventas en cada tramo
    winning: tuple[bool, ...]  # si vendiendo en ese tramo no se pierde dinero
    sales: int
    winning_sales: int
    break_even_minor: int  # desde qué precio de venta no se pierde


def sales_spread(opportunity: Opportunity, buckets: int) -> SalesSpread | None:
    """A cuánto se vendió y con qué ventas se habrían cubierto los costes del escenario base.

    ``None`` si faltan ventas completadas o algún coste.
    """
    if not comparable_sales(opportunity):
        return None
    inputs = json.loads(opportunity.calculation_inputs)
    cost = AcquisitionCosts(**inputs["acquisition"]).total_minor
    if cost is None:
        return None
    limit = min_sale_price(
        cost,
        SellingCosts(**inputs["selling"]),
        return_reserve_basis_points=inputs["config"]["return_reserve_basis_points"],
    )
    if limit is None:
        return None
    prices = [o["price_minor"] for o in split_observations(opportunity)[0]]
    # El límite entra en el dibujo aunque todas las ventas queden al mismo lado.
    lowest, highest = min(*prices, limit), max(*prices, limit)
    width = max(highest - lowest, 1)

    def bucket(price: int) -> int:
        return min((price - lowest) * buckets // width, buckets - 1)

    counts = Counter(map(bucket, prices))
    return SalesSpread(
        lowest,
        highest,
        tuple(counts[i] for i in range(buckets)),
        tuple(i >= bucket(limit) for i in range(buckets)),
        len(prices),
        sum(price >= limit for price in prices),
        limit,
    )


@dataclass(frozen=True, slots=True)
class MarketplaceOption:
    """La misma compra y las mismas ventas, con la comisión de otro marketplace."""

    fee: FeeSchedule
    conservative: ProfitEstimate
    base: ProfitEstimate
    max_unit_price_minor: int | None  # para no perder en el escenario conservador


def marketplace_options(session: Session, opportunity: Opportunity) -> list[MarketplaceOption]:
    """Repite el cálculo guardado con cada tarifa vigente en su moneda, de mejor a peor.

    Supone que se vende al mismo precio en todos: solo cambia la comisión.
    """
    if not comparable_sales(opportunity):
        return []
    inputs = json.loads(opportunity.calculation_inputs)
    if inputs["version"] != CALCULATION_VERSION:
        return []
    acquisition = AcquisitionCosts(**inputs["acquisition"])
    options = []
    for fee in list_fee_schedules(session):
        if fee.currency != opportunity.currency:
            continue
        own = {"fee_basis_points": fee.fee_basis_points, "fixed_fee_minor": fee.fixed_fee_minor}
        scenarios = evaluate_inputs(inputs | {"selling": inputs["selling"] | own}).scenarios
        conservative = scenarios[Scenario.CONSERVATIVE]
        options.append(
            MarketplaceOption(
                fee,
                conservative,
                scenarios[Scenario.BASE],
                max_unit_price(conservative, acquisition),
            )
        )
    # La comisión decide el orden también cuando no se conoce el precio de compra.
    return sorted(options, key=lambda o: o.base.fees_minor)


def comparable_sales(opportunity: Opportunity) -> int:
    """Ventas completadas que fijan el precio. Un anuncio no es una venta: cuenta 0."""
    analysis = opportunity.analysis
    price = analysis["price"] if analysis else None
    return price["sample_size"] if price and price["basis"] == PriceBasis.COMPLETED_SALES else 0


def split_observations(
    opportunity: Opportunity,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Observaciones guardadas en el cálculo: las que fijan el precio y las demás.

    Repite la selección del motor con las entradas guardadas, no con los datos de hoy.
    """
    inputs = json.loads(opportunity.calculation_inputs or "{}")
    observations = inputs.get("observations", [])
    analysis = opportunity.analysis
    price = analysis["price"] if analysis else None
    if price is None:
        return [], observations
    is_sale = price["basis"] == PriceBasis.COMPLETED_SALES
    types = {ObservationType.COMPLETED_SALE} if is_sale else LISTING_TYPES
    until = datetime.fromisoformat(inputs["as_of"])
    since = until - timedelta(days=price["window_days"])
    used, others = [], []
    for observation in observations:
        point = _saved_point(observation)
        comparable = select_comparables(
            [point], Condition(inputs["condition"]), inputs["region"]
        ).points
        fits = (
            comparable and point.observation_type in types and since <= point.observed_at <= until
        )
        (used if fits else others).append(observation)
    return used, others


def data_warnings(opportunity: Opportunity, now: datetime) -> list[str]:
    """Avisos de pocas ventas o datos anticuados, con los umbrales de ese cálculo."""
    analysis = opportunity.analysis
    if analysis is None:
        return []
    warnings = [r["message"] for r in analysis["risks"] if r["code"] == "few_sales"]
    config = AnalysisConfig(**json.loads(opportunity.calculation_inputs or "{}")["config"])
    age = data_age_days(opportunity, now)
    if age is not None and age > config.medium_confidence_days:
        warnings.append(f"Datos anticuados: el más reciente es de hace {age} días.")
    return warnings


class OpportunityOrder(StrEnum):
    SCORE = "score"
    CONSERVATIVE_PROFIT = "conservative_profit"
    ROI = "roi"
    COMPARABLE_SALES = "comparable_sales"
    DATA_AGE = "data_age"


def sort_opportunities(
    found: Sequence[Opportunity], order: OpportunityOrder, now: datetime
) -> list[Opportunity]:
    """De mejor a peor en el criterio elegido; las que no tienen el dato, al final."""

    def value(opportunity: Opportunity) -> int | None:
        match order:
            case OpportunityOrder.SCORE:
                return opportunity.score
            case OpportunityOrder.CONSERVATIVE_PROFIT:
                return conservative_profit(opportunity)
            case OpportunityOrder.ROI:
                return opportunity.estimated_roi_basis_points
            case OpportunityOrder.COMPARABLE_SALES:
                return comparable_sales(opportunity)
            case OpportunityOrder.DATA_AGE:
                age = data_age_days(opportunity, now)
                return None if age is None else -age  # primero, los datos más recientes

    values = {o.id: value(o) for o in found}
    known = [o for o in found if values[o.id] is not None]
    unknown = [o for o in found if values[o.id] is None]
    return sorted(known, key=lambda o: values[o.id], reverse=True) + unknown

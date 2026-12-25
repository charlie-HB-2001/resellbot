"""Contratos de entrada y salida de la API.

Los importes son enteros en céntimos (``*_minor``) y las fechas exigen zona
horaria. Los campos desconocidos se rechazan para detectar erratas.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domain.models import (
    Category,
    Condition,
    ObservationType,
    OpportunityStatus,
    PurchaseStatus,
    ReleaseStatus,
    SaleStatus,
    SourceType,
)
from app.domain.money import BASE_CURRENCY, MAX_AMOUNT_MINOR

Amount = Annotated[int, Field(strict=True, ge=0, le=MAX_AMOUNT_MINOR)]
BasisPoints = Annotated[int, Field(strict=True, ge=0, le=10_000, description="850 = 8,5 %")]
Quantity = Annotated[int, Field(strict=True, ge=1, le=10_000)]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProductCreate(In):
    brand: str = Field(max_length=100)
    name: str = Field(max_length=200)
    category: Category | None = None
    description: str | None = None


class ProductUpdate(In):
    brand: str | None = Field(default=None, max_length=100)
    name: str | None = Field(default=None, max_length=200)
    category: Category | None = None
    description: str | None = None


class VariantCreate(In):
    size: str = Field(max_length=32)
    sku: str | None = Field(default=None, max_length=64)
    colorway: str | None = Field(default=None, max_length=100)
    region: str | None = Field(default=None, max_length=32)


class VariantOut(Out):
    id: int
    product_id: int
    size: str
    sku: str | None
    colorway: str | None
    region: str | None


class ProductOut(Out):
    id: int
    brand: str
    name: str
    category: str | None
    description: str | None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    variants: list[VariantOut]


class SourceCreate(In):
    name: str = Field(max_length=100)
    source_type: SourceType
    access_method: str | None = Field(default=None, max_length=200)
    terms_url: str | None = Field(default=None, max_length=500)


class SourceOut(Out):
    id: int
    name: str
    source_type: str
    access_method: str | None
    terms_url: str | None
    enabled: bool
    last_success_at: AwareDatetime | None
    last_error_at: AwareDatetime | None
    last_error_message: str | None
    last_error_kind: str | None
    consecutive_failures: int
    suspended_at: AwareDatetime | None
    suspended_until: AwareDatetime | None = Field(
        description="null con suspended_at: suspendida hasta reactivarla"
    )


class DropCreate(In):
    product_id: int
    source_id: int
    release_at: AwareDatetime | None = None
    release_time_known: bool = Field(
        default=True, description="false: solo se conoce el día; release_at es su medianoche local"
    )
    release_status: ReleaseStatus = ReleaseStatus.RUMOR
    retail_price_minor: Amount | None = None
    currency: str = BASE_CURRENCY
    official_url: str | None = Field(default=None, max_length=500)
    last_verified_at: AwareDatetime | None = None
    notes: str | None = None


class DropUpdate(In):
    source_id: int | None = None
    release_at: AwareDatetime | None = None
    release_time_known: bool | None = None
    release_status: ReleaseStatus | None = None
    retail_price_minor: Amount | None = None
    currency: str | None = None
    official_url: str | None = Field(default=None, max_length=500)
    last_verified_at: AwareDatetime | None = None
    notes: str | None = None


class DropOut(Out):
    id: int
    product_id: int
    source_id: int
    release_at: AwareDatetime | None
    release_time_known: bool
    release_status: str
    is_confirmed: bool
    retail_price_minor: int | None
    currency: str
    official_url: str | None
    last_verified_at: AwareDatetime | None
    notes: str | None


class OpportunityCalculate(In):
    """Un coste ``null`` u omitido es desconocido, no 0: da datos insuficientes.

    La comisión sale de ``fee_schedule_id`` o se escribe en ``fee_basis_points``.
    """

    variant_id: int
    condition: Condition = Condition.NEW
    region: str | None = Field(default=None, max_length=32)
    purchase_price_minor: Amount | None = None
    inbound_shipping_minor: Amount | None = None
    taxes_minor: Amount = 0
    other_acquisition_costs_minor: Amount = 0
    fee_schedule_id: int | None = None
    fee_basis_points: BasisPoints | None = None
    fixed_fee_minor: Amount = 0
    outbound_shipping_minor: Amount | None = None
    other_selling_costs_minor: Amount = 0


class BacktestIn(OpportunityCalculate):
    start: AwareDatetime
    end: AwareDatetime
    step_days: int = Field(default=7, ge=1, le=365)
    horizon_days: int = Field(default=30, ge=1, le=365)
    only_recorded: bool = Field(
        default=False, description="Usar solo datos que ya estaban guardados en cada fecha"
    )


class BacktestDecisionOut(Out):
    as_of: AwareDatetime
    recommendation: str
    score: int | None
    estimated_price_minor: int | None
    estimated_profit_minor: int | None
    later_sales: int
    horizon_complete: bool
    actual_price_minor: int | None
    actual_profit_minor: int | None


class BacktestMetricsOut(Out):
    decisions: int
    insufficient: int
    measured: int
    mean_absolute_error_minor: int | None
    mean_absolute_error_basis_points: int | None
    optimistic_basis_points: int | None
    mean_estimated_profit_minor: int | None
    mean_actual_profit_minor: int | None
    reviewed: int
    reviewed_with_loss: int
    small_sample: bool


class BacktestOut(BaseModel):
    warning: str
    uses_demo_data: bool
    metrics: BacktestMetricsOut
    decisions: list[BacktestDecisionOut]


class FeeScheduleCreate(In):
    marketplace: str = Field(max_length=100)
    region: str = Field(max_length=32)
    fee_basis_points: BasisPoints
    fixed_fee_minor: Amount = 0
    verified_at: AwareDatetime | None = None
    source_url: str | None = Field(default=None, max_length=500)


class FeeScheduleOut(Out):
    id: int
    marketplace: str
    region: str
    fee_basis_points: int
    fixed_fee_minor: int
    currency: str
    verified_at: AwareDatetime | None
    source_url: str | None


class ObservationCreate(In):
    variant_id: int
    source: str = Field(max_length=100)
    observed_at: AwareDatetime
    price_minor: Amount
    currency: str = BASE_CURRENCY
    observation_type: ObservationType
    condition: Condition = Condition.UNKNOWN
    region: str | None = Field(default=None, max_length=32)
    sample_size: Quantity | None = None
    source_reference: str | None = Field(default=None, max_length=500)


class ObservationOut(Out):
    id: int
    variant_id: int
    source_id: int
    observed_at: AwareDatetime
    recorded_at: AwareDatetime | None
    price_minor: int
    currency: str
    observation_type: str
    condition: str
    region: str | None
    quantity_or_sample_size: int | None
    source_reference: str | None
    is_verified: bool


class OpportunityStatusUpdate(In):
    status: OpportunityStatus


class OpportunityOut(Out):
    id: int
    variant_id: int
    calculated_at: AwareDatetime
    currency: str
    estimated_sale_price_minor: int | None
    estimated_fees_minor: int | None
    estimated_shipping_minor: int | None
    estimated_other_costs_minor: int | None
    estimated_return_reserve_minor: int | None
    estimated_acquisition_cost_minor: int | None
    estimated_profit_minor: int | None
    estimated_roi_basis_points: int | None
    score: int | None
    confidence: str | None
    recommendation: str | None
    status: str
    calculation_version: str
    explanation: str | None
    analysis: dict[str, Any] | None = Field(
        description="Escenarios, subpuntuaciones, motivos y riesgos"
    )
    uses_demo_data: bool
    alerted_at: AwareDatetime | None


class OpportunityCalculated(BaseModel):
    opportunity: OpportunityOut
    alert: str


class PurchaseCreate(In):
    variant_id: int
    quantity: Quantity
    unit_purchase_price_minor: Amount
    currency: str = BASE_CURRENCY
    status: PurchaseStatus = PurchaseStatus.PLANNED
    purchase_at: AwareDatetime | None = None
    return_by_at: AwareDatetime | None = None
    retailer: str | None = Field(default=None, max_length=100)
    order_reference: str | None = Field(default=None, max_length=100)
    inbound_shipping_minor: Amount = 0
    taxes_minor: Amount = 0
    other_costs_minor: Amount = 0
    condition: Condition = Condition.NEW
    opportunity_id: int | None = None
    ignore_limits: bool = Field(
        default=False, description="Registrar aunque supere un límite de capital"
    )
    idempotency_key: str | None = Field(
        default=None, max_length=64, description="Repetir la misma clave no crea otra compra"
    )


class PurchaseStatusUpdate(In):
    status: PurchaseStatus
    condition: Condition = Condition.NEW
    ignore_limits: bool = False


class PurchaseCorrection(In):
    reason: str = Field(max_length=500)
    quantity: Quantity | None = None
    unit_purchase_price_minor: Amount | None = None
    inbound_shipping_minor: Amount | None = None
    taxes_minor: Amount | None = None
    other_costs_minor: Amount | None = None
    purchase_at: AwareDatetime | None = None
    return_by_at: AwareDatetime | None = None
    retailer: str | None = Field(default=None, max_length=100)
    order_reference: str | None = Field(default=None, max_length=100)


class PurchaseOut(Out):
    id: int
    variant_id: int
    quantity: int
    unit_purchase_price_minor: int
    currency: str
    purchase_at: AwareDatetime | None
    return_by_at: AwareDatetime | None
    retailer: str | None
    order_reference: str | None
    inbound_shipping_minor: int
    taxes_minor: int
    other_costs_minor: int
    status: str
    is_simulated: bool
    opportunity_id: int | None
    limit_warnings: list[str] = Field(
        default=[], description="Avisos de límites de la operación recién hecha"
    )


class LotOut(Out):
    id: int
    purchase_id: int
    variant_id: int
    quantity_acquired: int
    quantity_available: int
    unit_cost_basis_minor: int
    currency: str
    condition: str


class SaleCreate(In):
    """Los importes son totales de la venta, no por unidad."""

    inventory_lot_id: int
    quantity: Quantity
    gross_sale_minor: Amount
    status: SaleStatus = SaleStatus.LISTED
    platform_fee_minor: Amount = 0
    outbound_shipping_minor: Amount = 0
    other_costs_minor: Amount = 0
    sold_at: AwareDatetime | None = None
    settled_at: AwareDatetime | None = None
    marketplace: str | None = Field(default=None, max_length=100)
    sale_reference: str | None = Field(default=None, max_length=100)
    idempotency_key: str | None = Field(
        default=None, max_length=64, description="Repetir la misma clave no crea otra venta"
    )


class SaleCorrection(In):
    reason: str = Field(max_length=500)
    gross_sale_minor: Amount | None = None
    platform_fee_minor: Amount | None = None
    outbound_shipping_minor: Amount | None = None
    refund_minor: Amount | None = None
    other_costs_minor: Amount | None = None
    sold_at: AwareDatetime | None = None
    settled_at: AwareDatetime | None = None
    marketplace: str | None = Field(default=None, max_length=100)
    sale_reference: str | None = Field(default=None, max_length=100)


class SaleUpdate(In):
    status: SaleStatus | None = None
    gross_sale_minor: Amount | None = None
    platform_fee_minor: Amount | None = None
    outbound_shipping_minor: Amount | None = None
    refund_minor: Amount | None = None
    other_costs_minor: Amount | None = None
    sold_at: AwareDatetime | None = None
    settled_at: AwareDatetime | None = None
    marketplace: str | None = Field(default=None, max_length=100)
    sale_reference: str | None = Field(default=None, max_length=100)
    restock: bool = False


class SaleOut(Out):
    id: int
    inventory_lot_id: int
    quantity: int
    gross_sale_minor: int
    platform_fee_minor: int
    outbound_shipping_minor: int
    refund_minor: int
    other_costs_minor: int
    currency: str
    sold_at: AwareDatetime | None
    settled_at: AwareDatetime | None
    status: str
    marketplace: str | None
    sale_reference: str | None
    realized_profit_minor: int | None = Field(
        default=None, description="Solo si la venta está completada y liquidada"
    )


class SaleResultOut(Out):
    """Totales de la venta: lo estimado al comprar y lo que pasó."""

    sale_id: int
    estimated_sale_minor: int
    actual_sale_minor: int
    estimated_cost_minor: int
    actual_cost_minor: int
    estimated_profit_minor: int
    realized_profit_minor: int
    difference_minor: int = Field(description="Negativo si se ganó menos de lo estimado")
    uses_demo_data: bool


class ResultsOut(BaseModel):
    simulation_mode: bool
    currency: str | None
    estimated_profit_minor: int
    realized_profit_minor: int
    difference_minor: int
    below_estimate: int
    without_estimate: int = Field(description="Ventas cobradas sin estimación comparable")
    refunded: int
    results: list[SaleResultOut]


class CurrencySummaryOut(Out):
    currency: str
    units_in_stock: int
    stock_cost_minor: int
    realized_revenue_minor: int
    realized_profit_minor: int
    unsettled_sales: int
    refunded_net_minor: int


class InventorySummaryOut(BaseModel):
    simulation_mode: bool
    totals: list[CurrencySummaryOut]


class ConnectorRunOut(Out):
    key: str
    status: str
    message: str
    error_kind: str | None


class OperationChangeOut(BaseModel):
    changed_at: AwareDatetime
    kind: str
    changes: dict[str, list[Any]] = Field(description="Campo: [valor anterior, valor nuevo]")
    reason: str | None


class CapitalOut(BaseModel):
    simulation_mode: bool
    currency: str = BASE_CURRENCY
    total_budget_minor: int | None
    reserve_minor: int
    committed_minor: int
    available_minor: int | None = Field(description="null si no hay presupuesto configurado")
    other_currencies: list[str] = Field(description="Monedas comprometidas que no se suman")
    integrity_error: str | None


class TaskOut(BaseModel):
    key: str
    title: str
    critical: bool
    paused: bool
    last_started_at: AwareDatetime | None
    last_finished_at: AwareDatetime | None
    last_status: str | None
    last_message: str | None
    next_run_at: AwareDatetime | None


class SystemOut(BaseModel):
    simulation_mode: bool
    scheduler_running: bool
    paused: bool
    telegram_blocked: str | None = Field(
        description="Motivo por el que Telegram rechaza la credencial"
    )
    tasks: list[TaskOut]


class TaskOutcomeOut(Out):
    status: str
    message: str
    error_kind: str | None


class PausedIn(In):
    paused: bool

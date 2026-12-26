"""Modelos de persistencia (tablas) de ResellBot.

Principios aplicados (ver docs/03_DATOS_Y_MODELOS.md):

- Dinero en unidades menores enteras (``*_minor``) junto a su moneda ISO 4217.
- Fechas en UTC (``UTCDateTime`` rechaza fechas sin zona horaria).
- Los valores de enumeración se validan con restricciones CHECK.
- Las claves foráneas usan ``RESTRICT``: no hay borrados en cascada que
  destruyan historial. Compras, lotes y ventas no se borran nunca desde el
  ORM; se cancelan cambiando su estado.
- Lo desconocido se guarda como ``NULL``; nunca se inventa.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    event,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.domain.models import (
    Category,
    ChangeKind,
    Condition,
    Confidence,
    HypotheticalDecision,
    NotificationStatus,
    ObservationType,
    OpportunityStatus,
    PurchaseStatus,
    Recommendation,
    RecordType,
    ReleaseStatus,
    SaleStatus,
    SourceType,
    TaskStatus,
    WatchDirection,
)
from app.infrastructure.database.base import Base, UTCDateTime, enum_values, utc_now

_CURRENCY_CHECK = "length({col}) = 3 AND {col} = upper({col})"


def _currency_check(column: str, name: str) -> CheckConstraint:
    return CheckConstraint(_CURRENCY_CHECK.format(col=column), name=name)


def _fk(target: str) -> ForeignKey:
    return ForeignKey(target, ondelete="RESTRICT")


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            f"category IS NULL OR category IN ({enum_values(Category)})", name="category_valid"
        ),
        CheckConstraint("length(trim(brand)) > 0", name="brand_not_empty"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_empty"),
        Index("ix_products_brand_name", "brand", "name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brand: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(200))
    # NULL = categoría desconocida (no se inventa).
    category: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, onupdate=utc_now)

    variants: Mapped[list[Variant]] = relationship(back_populates="product", passive_deletes="all")
    drops: Mapped[list[Drop]] = relationship(back_populates="product", passive_deletes="all")


class Variant(Base):
    """Talla/color concretos de un producto.

    ``size`` conserva el sistema de tallaje (``"EU 42"``); no se asume
    equivalencia entre EU, US y UK.
    """

    __tablename__ = "variants"
    __table_args__ = (
        CheckConstraint("length(trim(size)) > 0", name="size_not_empty"),
        Index("ix_variants_sku", "sku"),
        Index("ix_variants_product_size", "product_id", "size"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(_fk("products.id"))
    sku: Mapped[str | None] = mapped_column(String(64))
    size: Mapped[str] = mapped_column(String(32))
    colorway: Mapped[str | None] = mapped_column(String(100))
    region: Mapped[str | None] = mapped_column(String(32))
    external_id: Mapped[str | None] = mapped_column(String(128))

    product: Mapped[Product] = relationship(back_populates="variants")
    observations: Mapped[list[MarketObservation]] = relationship(
        back_populates="variant", passive_deletes="all"
    )
    opportunities: Mapped[list[Opportunity]] = relationship(
        back_populates="variant", passive_deletes="all"
    )
    purchases: Mapped[list[Purchase]] = relationship(
        back_populates="variant", passive_deletes="all"
    )


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint(f"source_type IN ({enum_values(SourceType)})", name="source_type_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    source_type: Mapped[str] = mapped_column(String(20))
    access_method: Mapped[str | None] = mapped_column(String(200))
    terms_url: Mapped[str | None] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error_message: Mapped[str | None] = mapped_column(Text)
    last_error_kind: Mapped[str | None] = mapped_column(String(20))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Suspendida por errores. Sin ``suspended_until`` hay que reactivarla a mano.
    suspended_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    suspended_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Última consulta, con o sin éxito: es la que cuenta para el límite de frecuencia.
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Drop(Base):
    """Lanzamiento de un producto. Un rumor nunca es un lanzamiento confirmado."""

    __tablename__ = "drops"
    __table_args__ = (
        CheckConstraint(
            f"release_status IN ({enum_values(ReleaseStatus)})", name="release_status_valid"
        ),
        CheckConstraint(
            "retail_price_minor IS NULL OR retail_price_minor >= 0",
            name="retail_price_non_negative",
        ),
        _currency_check("currency", "currency_iso"),
        Index("ix_drops_release_at", "release_at"),
        Index("ix_drops_release_status", "release_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(_fk("products.id"), index=True)
    source_id: Mapped[int] = mapped_column(_fk("sources.id"), index=True)
    # Sin hora conocida, es la medianoche local con la que empieza ese día.
    release_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    release_time_known: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    release_status: Mapped[str] = mapped_column(String(20), default=ReleaseStatus.RUMOR.value)
    retail_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    official_url: Mapped[str | None] = mapped_column(String(500))
    last_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str | None] = mapped_column(Text)

    product: Mapped[Product] = relationship(back_populates="drops")
    source: Mapped[Source] = relationship()


class MarketObservation(Base):
    """Un precio observado en una fuente en un momento dado.

    Las observaciones solo se añaden: un precio nuevo es una fila nueva, de modo
    que el historial se conserva. Una mal anotada se descarta, no se borra.
    ``observation_type`` distingue anuncios activos de ventas completadas.
    """

    __tablename__ = "market_observations"
    __table_args__ = (
        CheckConstraint("price_minor > 0", name="price_positive"),
        _currency_check("currency", "currency_iso"),
        CheckConstraint(
            f"observation_type IN ({enum_values(ObservationType)})",
            name="observation_type_valid",
        ),
        CheckConstraint(f"condition IN ({enum_values(Condition)})", name="condition_valid"),
        CheckConstraint(
            "quantity_or_sample_size IS NULL OR quantity_or_sample_size > 0",
            name="quantity_positive",
        ),
        Index("ix_market_observations_variant_observed", "variant_id", "observed_at"),
        Index("ix_market_observations_source_id", "source_id"),
        Index("ix_market_observations_observed_at", "observed_at"),
        Index("ix_market_observations_observation_type", "observation_type"),
        Index("uq_market_observations_event_key", "event_key", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(_fk("variants.id"))
    source_id: Mapped[int] = mapped_column(_fk("sources.id"))
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    price_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    observation_type: Mapped[str] = mapped_column(String(20))
    condition: Mapped[str] = mapped_column(String(10), default=Condition.UNKNOWN.value)
    region: Mapped[str | None] = mapped_column(String(32))
    quantity_or_sample_size: Mapped[int | None] = mapped_column(Integer)
    source_reference: Mapped[str | None] = mapped_column(String(500))
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_payload_hash: Mapped[str | None] = mapped_column(String(64))
    # Cuándo se guardó aquí (NULL en filas anteriores a este campo): permite saber
    # qué datos se conocían en una fecha pasada.
    recorded_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=utc_now)
    # Huella del evento (NULL en filas anteriores a este campo): impide duplicarlo.
    event_key: Mapped[str | None] = mapped_column(String(64))
    # Por qué se anotó mal. Con motivo, la fila se conserva pero no cuenta en ningún cálculo.
    discard_reason: Mapped[str | None] = mapped_column(String(200))

    variant: Mapped[Variant] = relationship(back_populates="observations")
    source: Mapped[Source] = relationship()


class PriceWatch(Base):
    """Precio al que el usuario quiere que se le avise. Siempre en EUR."""

    __tablename__ = "price_watches"
    __table_args__ = (
        CheckConstraint(f"direction IN ({enum_values(WatchDirection)})", name="direction_valid"),
        CheckConstraint("target_minor > 0", name="target_positive"),
        Index("uq_price_watches_variant_direction", "variant_id", "direction", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(_fk("variants.id"))
    direction: Mapped[str] = mapped_column(String(5))
    target_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    # Último precio avisado. NULL si no se ha avisado o el precio dejó de cumplirse.
    notified_minor: Mapped[int | None] = mapped_column(BigInteger)

    variant: Mapped[Variant] = relationship()


class OwnSheet(Base):
    """Ficha de compra hecha por el usuario, con los datos de aquel momento. Todo en EUR.

    El beneficio no se guarda: sale siempre de estos datos.
    """

    __tablename__ = "own_sheets"
    __table_args__ = (
        CheckConstraint("shop_minor > 0", name="shop_positive"),
        CheckConstraint("inbound_minor >= 0", name="inbound_non_negative"),
        CheckConstraint("outbound_minor >= 0", name="outbound_non_negative"),
        CheckConstraint("low_sale_minor > 0", name="low_sale_positive"),
        CheckConstraint("usual_sale_minor >= low_sale_minor", name="sales_in_order"),
        CheckConstraint("fee_basis_points BETWEEN 0 AND 10000", name="fee_valid"),
        CheckConstraint("reserve_basis_points BETWEEN 0 AND 10000", name="reserve_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, index=True)
    model: Mapped[str] = mapped_column(String(120))
    sku: Mapped[str | None] = mapped_column(String(60))
    sizes: Mapped[str] = mapped_column(String(120))
    shop: Mapped[str] = mapped_column(String(80))
    shop_url: Mapped[str] = mapped_column(String(1000))
    is_affiliate: Mapped[bool] = mapped_column(Boolean, default=False)
    shop_minor: Mapped[int] = mapped_column(BigInteger)
    inbound_minor: Mapped[int] = mapped_column(BigInteger)
    usual_sale_minor: Mapped[int] = mapped_column(BigInteger)
    low_sale_minor: Mapped[int] = mapped_column(BigInteger)
    marketplace: Mapped[str] = mapped_column(String(60))
    fee_basis_points: Mapped[int] = mapped_column(Integer)
    outbound_minor: Mapped[int] = mapped_column(BigInteger)
    reserve_basis_points: Mapped[int] = mapped_column(Integer)
    risk: Mapped[str] = mapped_column(String(300))
    exit_plan: Mapped[str] = mapped_column(String(300))
    return_by_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # La revisión de los 30 días: a cuánto se vendía de verdad. NULL hasta que se hace.
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    review_sale_minor: Mapped[int | None] = mapped_column(BigInteger)
    review_note: Mapped[str | None] = mapped_column(String(300))
    # Cuándo se publicó en el canal con el botón, la ficha y su resultado.
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    result_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Opportunity(Base):
    """Resultado de un cálculo de rentabilidad para una variante.

    ``calculation_version`` identifica la fórmula usada para poder reproducir
    resultados antiguos. Beneficio y ROI pueden ser negativos, y son ``NULL``
    cuando faltan datos para calcularlos. Las cifras son las del escenario base;
    el resto del análisis está en ``calculation_result``.
    """

    __tablename__ = "opportunities"
    __table_args__ = (
        CheckConstraint(f"status IN ({enum_values(OpportunityStatus)})", name="status_valid"),
        CheckConstraint(
            f"confidence IS NULL OR confidence IN ({enum_values(Confidence)})",
            name="confidence_valid",
        ),
        CheckConstraint(
            f"recommendation IS NULL OR recommendation IN ({enum_values(Recommendation)})",
            name="recommendation_valid",
        ),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score_range"),
        CheckConstraint(
            "estimated_sale_price_minor >= 0 AND estimated_fees_minor >= 0 "
            "AND estimated_shipping_minor >= 0 AND estimated_other_costs_minor >= 0 "
            "AND estimated_return_reserve_minor >= 0 AND estimated_acquisition_cost_minor >= 0",
            name="estimates_non_negative",
        ),
        CheckConstraint("length(trim(calculation_version)) > 0", name="version_not_empty"),
        _currency_check("currency", "currency_iso"),
        Index("ix_opportunities_variant_calculated", "variant_id", "calculated_at"),
        Index("ix_opportunities_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(_fk("variants.id"))
    calculated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    estimated_sale_price_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_fees_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_shipping_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_other_costs_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_return_reserve_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_acquisition_cost_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_profit_minor: Mapped[int | None] = mapped_column(BigInteger)
    estimated_roi_basis_points: Mapped[int | None] = mapped_column(Integer)
    score: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default=OpportunityStatus.WATCH.value)
    # NULL en los cálculos anteriores a la fórmula v2.
    recommendation: Mapped[str | None] = mapped_column(String(20))
    calculation_version: Mapped[str] = mapped_column(String(32))
    explanation: Mapped[str | None] = mapped_column(Text)
    # JSON con todos los datos de entrada: permite reproducir el cálculo.
    calculation_inputs: Mapped[str | None] = mapped_column(Text)
    # JSON con escenarios, subpuntuaciones, motivos y riesgos.
    calculation_result: Mapped[str | None] = mapped_column(Text)
    uses_demo_data: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    alerted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    variant: Mapped[Variant] = relationship(back_populates="opportunities")

    @property
    def analysis(self) -> dict[str, Any] | None:
        """Detalle del análisis; ``None`` en cálculos antiguos."""
        return json.loads(self.calculation_result) if self.calculation_result else None


class FeeSchedule(Base):
    """Tarifa de un marketplace en una región. Una tarifa nueva es una fila nueva."""

    __tablename__ = "fee_schedules"
    __table_args__ = (
        CheckConstraint("length(trim(marketplace)) > 0", name="marketplace_not_empty"),
        CheckConstraint("length(trim(region)) > 0", name="region_not_empty"),
        CheckConstraint(
            "fee_basis_points >= 0 AND fee_basis_points <= 10000 AND fixed_fee_minor >= 0",
            name="fees_range",
        ),
        _currency_check("currency", "currency_iso"),
        Index("ix_fee_schedules_marketplace_region", "marketplace", "region"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    marketplace: Mapped[str] = mapped_column(String(100))
    region: Mapped[str] = mapped_column(String(32))
    fee_basis_points: Mapped[int] = mapped_column(Integer)
    fixed_fee_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    # NULL = nadie ha comprobado la tarifa en su fuente.
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source_url: Mapped[str | None] = mapped_column(String(500))
    # Ya no se usa ni se compara; los cálculos que la usaron la conservan.
    retired_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)


class Purchase(Base):
    """Compra registrada a mano. No se guardan datos de pago ni credenciales."""

    __tablename__ = "purchases"
    __table_args__ = (
        CheckConstraint(f"status IN ({enum_values(PurchaseStatus)})", name="status_valid"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "unit_purchase_price_minor >= 0 AND inbound_shipping_minor >= 0 "
            "AND taxes_minor >= 0 AND other_costs_minor >= 0",
            name="amounts_non_negative",
        ),
        _currency_check("currency", "currency_iso"),
        Index("ix_purchases_variant_id", "variant_id"),
        Index("ix_purchases_purchase_at", "purchase_at"),
        Index("ix_purchases_status", "status"),
        Index("uq_purchases_idempotency_key", "idempotency_key", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(_fk("variants.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_purchase_price_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    purchase_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Hasta cuándo admite la tienda una devolución. Opcional: solo sirve para avisar.
    return_by_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    retailer: Mapped[str | None] = mapped_column(String(100))
    order_reference: Mapped[str | None] = mapped_column(String(100))
    inbound_shipping_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    taxes_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    other_costs_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(20), default=PurchaseStatus.PLANNED.value)
    # Registrada con SIMULATION_MODE=true: nunca se mezcla con compras reales.
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Identifica la acción que la creó: repetirla no crea otra compra.
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    # Oportunidad con la que se decidió: permite comparar lo estimado con lo realizado.
    # Sin ON DELETE: SQLite ya impide borrarla, y así se añade sin recrear la tabla.
    opportunity_id: Mapped[int | None] = mapped_column(ForeignKey("opportunities.id"))
    # No se guarda: avisos de límites de la última operación, para mostrarlos.
    limit_warnings: ClassVar[tuple[str, ...]] = ()

    variant: Mapped[Variant] = relationship(back_populates="purchases")
    opportunity: Mapped[Opportunity | None] = relationship()
    lots: Mapped[list[InventoryLot]] = relationship(
        back_populates="purchase", passive_deletes="all"
    )


class InventoryLot(Base):
    __tablename__ = "inventory_lots"
    __table_args__ = (
        CheckConstraint("quantity_acquired > 0", name="quantity_acquired_positive"),
        CheckConstraint(
            "quantity_available >= 0 AND quantity_available <= quantity_acquired",
            name="quantity_available_range",
        ),
        CheckConstraint("unit_cost_basis_minor >= 0", name="cost_non_negative"),
        CheckConstraint(f"condition IN ({enum_values(Condition)})", name="condition_valid"),
        _currency_check("currency", "currency_iso"),
        Index("ix_inventory_lots_purchase_id", "purchase_id"),
        Index("ix_inventory_lots_variant_id", "variant_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purchase_id: Mapped[int] = mapped_column(_fk("purchases.id"))
    variant_id: Mapped[int] = mapped_column(_fk("variants.id"))
    quantity_acquired: Mapped[int] = mapped_column(Integer)
    quantity_available: Mapped[int] = mapped_column(Integer)
    unit_cost_basis_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    condition: Mapped[str] = mapped_column(String(10), default=Condition.NEW.value)
    location_note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)

    purchase: Mapped[Purchase] = relationship(back_populates="lots")
    variant: Mapped[Variant] = relationship()
    sales: Mapped[list[Sale]] = relationship(back_populates="inventory_lot", passive_deletes="all")


class Sale(Base):
    """Venta de unidades de un lote.

    Solo una venta ``completed`` y liquidada (``settled_at``) cuenta como
    ingreso realizado (ver ``app.domain.models.is_realized_sale``).
    """

    __tablename__ = "sales"
    __table_args__ = (
        CheckConstraint(f"status IN ({enum_values(SaleStatus)})", name="status_valid"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "gross_sale_minor >= 0 AND platform_fee_minor >= 0 AND outbound_shipping_minor >= 0 "
            "AND refund_minor >= 0 AND other_costs_minor >= 0",
            name="amounts_non_negative",
        ),
        _currency_check("currency", "currency_iso"),
        Index("ix_sales_inventory_lot_id", "inventory_lot_id"),
        Index("ix_sales_sold_at", "sold_at"),
        Index("ix_sales_status", "status"),
        Index("uq_sales_idempotency_key", "idempotency_key", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    inventory_lot_id: Mapped[int] = mapped_column(_fk("inventory_lots.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    gross_sale_minor: Mapped[int] = mapped_column(BigInteger)
    platform_fee_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    outbound_shipping_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    refund_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    other_costs_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    sold_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    settled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(20), default=SaleStatus.LISTED.value)
    marketplace: Mapped[str | None] = mapped_column(String(100))
    sale_reference: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))

    inventory_lot: Mapped[InventoryLot] = relationship(back_populates="sales")


class OperationChange(Base):
    """Historial de una compra o venta: qué cambió, cuándo y por qué."""

    __tablename__ = "operation_changes"
    __table_args__ = (
        CheckConstraint(f"record_type IN ({enum_values(RecordType)})", name="record_type_valid"),
        CheckConstraint(f"kind IN ({enum_values(ChangeKind)})", name="kind_valid"),
        Index("ix_operation_changes_record", "record_type", "record_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_type: Mapped[str] = mapped_column(String(10))
    record_id: Mapped[int] = mapped_column(Integer)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    kind: Mapped[str] = mapped_column(String(20))
    changes: Mapped[str] = mapped_column(Text)  # JSON: {campo: [antes, después]}
    reason: Mapped[str | None] = mapped_column(Text)


class SimulatedDecision(Base):
    """Decisión hipotética sobre una oportunidad, para medir después si acertó."""

    __tablename__ = "simulated_decisions"
    __table_args__ = (
        CheckConstraint(
            f"decision IN ({enum_values(HypotheticalDecision)})", name="decision_valid"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(_fk("opportunities.id"), unique=True)
    decision: Mapped[str] = mapped_column(String(10))
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)

    opportunity: Mapped[Opportunity] = relationship()


class TaskState(Base):
    """Situación de una tarea programada, compartida por todos los procesos."""

    __tablename__ = "task_states"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_status: Mapped[str | None] = mapped_column(String(10))
    last_message: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Reserva: mientras no venza, ningún otro proceso puede ejecutar la tarea.
    lease_id: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime)


class TaskRun(Base):
    """Una ejecución de una tarea."""

    __tablename__ = "task_runs"
    __table_args__ = (
        CheckConstraint(f"status IN ({enum_values(TaskStatus)})", name="status_valid"),
        Index("ix_task_runs_task_started", "task_key", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_key: Mapped[str] = mapped_column(String(50))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(10))
    message: Mapped[str | None] = mapped_column(Text)
    error_kind: Mapped[str | None] = mapped_column(String(20))


class Notification(Base):
    """Aviso de Telegram. ``dedupe_key`` impide enviar dos veces el mismo."""

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(f"status IN ({enum_values(NotificationStatus)})", name="status_valid"),
        Index("ix_notifications_sent_at", "sent_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(10))
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    last_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class SystemFlag(Base):
    """Valores sueltos compartidos entre procesos (pausa general, señal de vida...)."""

    __tablename__ = "system_flags"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, onupdate=utc_now)


# Registros que forman el historial financiero: nunca se borran desde el ORM.
PROTECTED_FINANCIAL_MODELS: tuple[type[Base], ...] = (
    Purchase,
    InventoryLot,
    Sale,
    OperationChange,
)


class FinancialRecordDeletionError(RuntimeError):
    """Se intentó borrar una compra, un lote, una venta o su historial."""


@event.listens_for(Session, "before_flush")
def _forbid_financial_deletes(session: Session, _flush_context, _instances) -> None:
    for obj in session.deleted:
        if isinstance(obj, PROTECTED_FINANCIAL_MODELS):
            raise FinancialRecordDeletionError(
                f"No se borran registros de {type(obj).__tablename__}: "
                "cambia su estado a 'cancelled' o 'returned' para conservar el historial"
            )

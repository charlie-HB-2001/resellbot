"""Campos comunes de los formularios de cálculo."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import streamlit as st
from sqlalchemy.orm import Session

from app.application import fees
from app.config import Settings
from app.dashboard.common import texts, variant_select
from app.dashboard.formatting import amount, label, local_time, money, optional_amount
from app.domain.models import Condition
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.domain.scoring import percent
from app.infrastructure.database.models import FeeSchedule, Variant


@dataclass(frozen=True)
class CostFields:
    """Textos del formulario de costes, aún sin convertir."""

    price: str
    inbound: str
    taxes: str
    other_in: str
    fee_schedule_id: int | None
    fee: str
    fixed: str
    outbound: str
    other_out: str

    def acquisition(self, *, price_required: bool = True) -> AcquisitionCosts:
        read_price = amount if price_required else optional_amount
        return AcquisitionCosts(
            unit_price_minor=read_price(self.price, "Precio de compra"),
            inbound_shipping_minor=optional_amount(self.inbound, "Envío de entrada"),
            taxes_minor=amount(self.taxes, "Impuestos"),
            other_costs_minor=amount(self.other_in, "Otros costes de compra"),
        )

    def selling(self) -> SellingCosts:
        manual = self.fee_schedule_id is None
        return SellingCosts(
            fee_basis_points=optional_amount(self.fee, "Comisión de venta") if manual else None,
            fixed_fee_minor=amount(self.fixed, "Comisión fija") if manual else 0,
            outbound_shipping_minor=optional_amount(self.outbound, "Envío de salida"),
            other_costs_minor=amount(self.other_out, "Otros costes de venta"),
        )


def cost_fields(
    session: Session, settings: Settings, prefix: str, *, simple: bool = False
) -> CostFields:
    """En el modo sencillo no se preguntan los impuestos ni los costes menos habituales."""
    schedules = {f.id: f for f in fees.list_fee_schedules(session)}

    def fee_label(fee_id: int | None) -> str:
        if fee_id is None:
            return "En otro sitio: escribo la comisión" if simple else "Escribirla a mano"
        fee = schedules[fee_id]
        checked = local_time(fee.verified_at, settings.timezone) if fee.verified_at else "nunca"
        return (
            f"{fee.marketplace} ({fee.region}): {percent(fee.fee_basis_points)} + "
            f"{money(fee.fixed_fee_minor, fee.currency)}, verificada: {checked}"
        )

    if simple:
        return _simple_fields(prefix, schedules, fee_label)
    st.caption("Deja vacío un envío o una comisión que no conozcas: no se supondrá que es 0.")
    left, right = st.columns(2)
    return CostFields(
        price=left.text_input("Precio de compra (EUR)", key=f"{prefix}_price"),
        inbound=left.text_input("Envío de entrada (EUR)", key=f"{prefix}_inbound"),
        taxes=left.text_input("Impuestos (EUR)", "0", key=f"{prefix}_taxes"),
        other_in=left.text_input("Otros costes de compra (EUR)", "0", key=f"{prefix}_other_in"),
        fee_schedule_id=right.selectbox(
            "Tarifa de venta",
            [None, *schedules],
            format_func=texts([None, *schedules], fee_label),
            key=f"{prefix}_schedule",
        ),
        fee=right.text_input("Comisión a mano (%)", key=f"{prefix}_fee"),
        fixed=right.text_input("Comisión fija a mano (EUR)", "0", key=f"{prefix}_fixed"),
        outbound=right.text_input("Envío de salida (EUR)", key=f"{prefix}_outbound"),
        other_out=right.text_input("Otros costes de venta (EUR)", "0", key=f"{prefix}_other_out"),
    )


def _simple_fields(
    prefix: str, schedules: Mapping[int, FeeSchedule], fee_label: Callable[[int | None], str]
) -> CostFields:
    # Una fila por pareja: en el móvil salen primero los datos de la compra.
    left, right = st.columns(2)
    price = left.text_input("Lo que te cuesta (EUR)", key=f"{prefix}_price")
    inbound = right.text_input("Envío al comprar (EUR)", key=f"{prefix}_inbound")
    schedule = None
    if schedules:
        schedule = st.selectbox(
            "Dónde la venderías",
            [None, *schedules],
            format_func=texts([None, *schedules], fee_label),
            key=f"{prefix}_schedule",
        )
    left, right = st.columns(2)
    fee = left.text_input(
        "Comisión de la plataforma (%)",
        key=f"{prefix}_fee",
        help="Solo cuenta si no has elegido una tarifa guardada.",
    )
    outbound = right.text_input("Envío que pagas al vender (EUR)", key=f"{prefix}_outbound")
    st.caption(
        "Si algo no tiene coste, escribe 0. Si no lo sabes, déjalo vacío y te diremos que falta. "
        "Si pagas impuestos u otros gastos al comprar, súmalos a lo que te cuesta."
    )
    return CostFields(
        price=price,
        inbound=inbound,
        taxes="0",
        other_in="0",
        fee_schedule_id=schedule,
        fee=fee,
        fixed="0",
        outbound=outbound,
        other_out="0",
    )


def target_fields(
    variants: dict[int, Variant], prefix: str, *, simple: bool = False
) -> tuple[int, Condition, str]:
    variant_id = variant_select(
        variants, f"{prefix}_variant", "Producto y talla" if simple else "Variante"
    )
    condition = st.selectbox(
        "Condición", [Condition.NEW, Condition.USED], format_func=label, key=f"{prefix}_condition"
    )
    if simple:
        return variant_id, condition, ""
    region = st.text_input("Región donde venderías (p. ej. ES)", key=f"{prefix}_region")
    return variant_id, condition, region

"""Preparar un anuncio: cuánto pedir y el texto para copiar. No guarda ni publica nada."""

from __future__ import annotations

from dataclasses import dataclass

from app.application.calculator import Platform
from app.application.errors import RuleViolation, clean_text, require_text
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition
from app.domain.profitability import (
    AcquisitionCosts,
    SellingCosts,
    estimate_profit,
    min_sale_price,
)
from app.domain.sizes import equivalent_sizes

IN_PERSON = Platform("En mano, sin comisión", "", 0, 0)
EURO = 100


@dataclass(frozen=True, slots=True)
class AskingPrice:
    """Por cuánto vender una unidad en una plataforma, en céntimos de euro."""

    break_even_minor: int  # por debajo se pierde dinero
    asking_minor: int  # el primer euro entero con el que queda lo que se quiere ganar


def _selling(platform: Platform, outbound_shipping_minor: int) -> SellingCosts:
    return SellingCosts(
        platform.fee_basis_points, outbound_shipping_minor, platform.fixed_fee_minor
    )


def asking_price(
    platform: Platform,
    *,
    cost_minor: int,
    outbound_shipping_minor: int,
    wanted_minor: int,
    config: AnalysisConfig,
) -> AskingPrice | None:
    """``None`` si la comisión y la reserva se llevan la venta entera."""
    selling = _selling(platform, outbound_shipping_minor)
    break_even, target = (
        min_sale_price(
            minimum, selling, return_reserve_basis_points=config.return_reserve_basis_points
        )
        for minimum in (cost_minor, cost_minor + wanted_minor)
    )
    if break_even is None or target is None:
        return None
    return AskingPrice(break_even, -(-target // EURO) * EURO)


def profit_of_offer(
    platform: Platform,
    offer_minor: int,
    *,
    cost_minor: int,
    outbound_shipping_minor: int,
    config: AnalysisConfig,
) -> int:
    """Lo que quedaría al aceptar una oferta, con los mismos gastos que ``asking_price``."""
    if offer_minor <= 0:
        raise RuleViolation("La oferta debe ser mayor que cero")
    return estimate_profit(
        offer_minor,
        AcquisitionCosts(cost_minor),
        _selling(platform, outbound_shipping_minor),
        config.return_reserve_basis_points,
    ).profit_minor


@dataclass(frozen=True, slots=True)
class AdDetails:
    """Lo que dice el anuncio. Todo lo escribe o lo marca quien vende."""

    brand: str
    model: str
    size: str
    condition: Condition
    wear: str = ""  # cómo está; obligatorio si es usado
    sku: str = ""
    has_box: bool = False
    has_receipt: bool = False
    extra: str = ""


@dataclass(frozen=True, slots=True)
class Ad:
    title: str
    description: str


def size_text(brand: str, size: str) -> str:
    """La talla con sus equivalencias, si la guía de la marca las tiene: cada uno busca la suya."""
    row = equivalent_sizes(brand, size)
    if row is None:
        return size
    others = [
        text
        for system, text in (
            ("EU", f"EU {row.eu}"),
            ("US", f"US {row.us_men} de hombre"),
            ("UK", f"UK {row.uk}"),
        )
        if not size.startswith(system)
    ]
    return f"{size} ({', '.join(others)})"


def write_ad(details: AdDetails) -> Ad:
    """Título y descripción. Solo afirma lo que se ha indicado, y dice si falta la caja."""
    if details.condition not in (Condition.NEW, Condition.USED):
        raise RuleViolation("Indica si es nuevo o usado")
    brand = require_text(details.brand, "La marca")
    model = require_text(details.model, "El modelo")
    size = require_text(details.size, "La talla")
    wear = clean_text(details.wear)
    is_new = details.condition is Condition.NEW
    if not is_new and wear is None:
        raise RuleViolation("Si es usado, cuenta cómo está: evita reclamaciones")
    name = model if model.casefold().startswith(brand.casefold()) else f"{brand} {model}"
    state = "Nuevo, sin estrenar" if is_new else "Usado"
    sku, extra = clean_text(details.sku), clean_text(details.extra)
    lines = [
        name,
        f"Talla: {size_text(brand, size)}",
        f"Estado: {state}." + (f" {wear.rstrip('.')}." if wear else ""),
        "Con su caja original." if details.has_box else "Sin caja original.",
    ]
    if details.has_receipt:
        lines.append("Tengo el ticket de compra.")
    if sku:
        lines.append(f"Código del modelo: {sku}")
    if extra:
        lines += ["", extra]
    short = "nuevo" if is_new else "usado"
    return Ad(f"{name}, talla {size}, {short}", "\n".join(lines))

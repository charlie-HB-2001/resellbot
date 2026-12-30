"""Fichas de compra de ejemplo: siete pares conocidos, con la cuenta hecha por talla.

Los precios de tienda y de reventa están publicados y cada ficha enlaza su origen. Son una foto
fija: ni se actualizan ni se guardan en la base de datos, y no avisan de ofertas de hoy.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from app.domain.money import BASE_CURRENCY, ExchangeRate, Money, convert
from app.domain.pricing import BASIS_POINTS, divide_half_up
from app.domain.profitability import (
    AcquisitionCosts,
    SellingCosts,
    estimate_profit,
    max_unit_price,
)
from app.domain.sizes import equivalent_sizes

FEE_BASIS_POINTS = 1_200  # StockX, nivel 1: 9 % de comisión y 3 % de cobro
FEE_URL = "https://stockx.com/help/es-ES/articles/What-are-StockXs-fees-for-Sellers"
SHIPPING_MINOR = 800  # tarifa base que StockX estima desde España
SHIPPING_URL = "https://stockx.com/help/articles/how-much-does-shipping-cost-for-sellers"
NIKE_TERMS_URL = (
    "https://agreementservice.svs.nike.com/rest/agreement?agreementType=termsOfSale"
    "&uxId=com.nike.tos&country=ES&language=es&requestType=redirect"
)
ADIDAS_TERMS_URL = "https://www.adidas.es/terms_and_conditions"
CHECKED_ON = date(2026, 12, 29)  # cuándo se leyeron el envío y las condiciones de las tiendas
LOW_SALE_BASIS_POINTS = 9_000  # «si se vende barato»: un 10 % menos
MIN_SALES = 30  # con menos ventas de una talla, su precio puede ser casualidad
USD_PER_EUR = Decimal("1.0695")
RATE_URL = (
    "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/"
    "html/index.en.html"
)
USD_TO_EUR = ExchangeRate(
    "USD", BASE_CURRENCY, 1 / USD_PER_EUR, "BCE", datetime(2026, 12, 24, 15, tzinfo=UTC)
)
RESALE = "https://sneakers-pulse.com/colorways/"


class Verdict(StrEnum):
    BUY = "buy"
    TIGHT = "tight"
    SKIP = "skip"


@dataclass(frozen=True, slots=True)
class SizeSale:
    us_men: str
    median_usd: int  # venta central en GOAT, en dólares enteros
    sales: int


@dataclass(frozen=True, slots=True)
class DealSheet:
    brand: str
    name: str
    sku: str
    shop: str
    shop_url: str
    retail_minor: int
    resale_url: str
    resale_as_of: date
    risk: str
    sizes: tuple[SizeSale, ...]
    eu_sizes: bool = True  # las chanclas no siguen la guía de tallas de la marca


@dataclass(frozen=True, slots=True)
class SizeResult:
    size: str
    sales: int
    resale_minor: int
    profit_minor: int
    low_profit_minor: int
    limit_minor: int | None  # lo máximo que pagar para no perder ni vendiendo barato
    verdict: Verdict


@dataclass(frozen=True, slots=True)
class SheetResult:
    sheet: DealSheet
    verdict: Verdict
    best: SizeResult
    sizes: tuple[SizeResult, ...]

    @property
    def good_sizes(self) -> tuple[str, ...]:
        return tuple(s.size for s in self.sizes if s.verdict is Verdict.BUY)


def _sizes(text: str) -> tuple[SizeSale, ...]:
    """``"9:280:502"``: talla US de hombre, venta central en dólares y número de ventas."""
    rows = (item.split(":") for item in text.split())
    return tuple(SizeSale(size, int(median), int(sales)) for size, median, sales in rows)


SHEETS = (
    DealSheet(
        "Jordan",
        "Air Jordan 11 Retro Gamma Blue (2025)",
        "CT8012-047",
        "Nike (web de Austria)",
        "https://www.nike.com/at/en/t/air-jordan-11-retro-gamma-shoes-ED9iVOL4/CT8012-047",
        20_999,
        RESALE + "jordan-11-retro-gamma-blue-2025",
        date(2026, 12, 25),
        "Se venden miles de pares: si muchos venden a la vez, el precio baja.",
        _sizes(
            "8:279:305 8.5:275:439 9:280:502 9.5:288:542 10:309:535 10.5:329:448 11:339:380 "
            "11.5:361:182 12:353:244 13:359:183"
        ),
    ),
    DealSheet(
        "Jordan",
        "Air Jordan 4 Retro Undefeated (2025)",
        "IB1519-200",
        "SNKRS, precio según More Sneakers",
        "https://moresneakers.com/releases/undefeated-x-air-jordan-4-retro-2025-ib1519-200",
        23_000,
        RESALE + "jordan-4-retro-og-sp-undefeated-2025",
        date(2026, 12, 26),
        "Salió por sorteo: lo difícil es conseguirla a precio de tienda.",
        _sizes(
            "8:246:68 8.5:253:79 9:260:99 9.5:271:172 10:293:136 10.5:310:96 11:315:123 "
            "11.5:315:63 12:325:90 13:322:55"
        ),
    ),
    DealSheet(
        "adidas",
        "Yeezy Slide Slate Grey",
        "ID2350",
        "adidas, precio según Grailify",
        "https://grailify.com/en/sneaker/adidas-yeezy-slide-slate-grey",
        7_000,
        RESALE + "adidas-yeezy-slides-slate-grey",
        date(2026, 12, 19),
        "Si adidas vuelve a sacarla, el precio de reventa puede caer.",
        _sizes("7:105:31 8:96:63 9:105:83 10:138:84 11:139:70 12:142:58"),
        eu_sizes=False,
    ),
    DealSheet(
        "Jordan",
        "Air Jordan 8 Retro Aqua (2025)",
        "305381-006",
        "Nike (web de Irlanda)",
        "https://www.nike.com/ie/t/air-jordan-8-retro-aqua-shoes-1D9RlzFX/305381-006",
        20_999,
        RESALE + "air-jordan-8-retro-aqua-2025",
        date(2026, 12, 26),
        "El margen se va en comisiones: solo sale bien si la compras rebajada.",
        _sizes(
            "8:270:24 8.5:252:34 9:228:65 9.5:250:79 10:272:69 10.5:271:64 11:282:41 "
            "11.5:296:28 12:277:49 13:262:39"
        ),
    ),
    DealSheet(
        "Nike",
        "Air Foamposite One Galaxy (2025)",
        "FQ4303-400",
        "Nike (web de Irlanda)",
        "https://www.nike.com/ie/launch/r/FQ4303-400",
        22_999,
        RESALE + "nike-air-foamposite-one-galaxy-2025",
        date(2026, 12, 26),
        "Se vende poco en cada talla: puedes tardar en encontrar comprador.",
        _sizes("9:249:15 9.5:278:24 10:259:15 10.5:295:19 11:303:21 12:301:22 13:260:32"),
    ),
    DealSheet(
        "Jordan",
        "Nike SB x Air Jordan 4 Navy",
        "DR5415-100",
        "Nike (web de Eslovenia)",
        "https://www.nike.com/si/launch/r/DR5415-100",
        22_999,
        RESALE + "jordan-4-retro-sb-navy",
        date(2026, 12, 26),
        "Es muy conocida, pero la mitad de las ventas en StockX no pasan de 210 $.",
        _sizes(
            "8:176:195 8.5:175:241 9:196:208 9.5:211:177 10:220:140 10.5:243:142 11:250:118 "
            "11.5:274:43 12:259:86 13:263:41"
        ),
    ),
    DealSheet(
        "Nike",
        "Dunk Low Retro Panda",
        "DD1391-100",
        "Nike España",
        "https://www.nike.com/es/t/dunk-low-retro-zapatillas-RPBjMHNC/DD1391-100",
        11_999,
        RESALE + "nike-dunk-low-retro-white-black-panda",
        date(2026, 12, 25),
        "Se sigue vendiendo en tienda, y en reventa suele salir más barata.",
        _sizes(
            "8:112:50 8.5:104:88 9:95:115 9.5:75:126 10:58:164 10.5:72:79 11:64:76 11.5:65:85 "
            "12:65:83 13:50:96"
        ),
    ),
)


def evaluate_sheets(return_reserve_basis_points: int) -> list[SheetResult]:
    """Las fichas con sus cuentas, primero las que compensan."""
    results = [_evaluate(sheet, return_reserve_basis_points) for sheet in SHEETS]
    order = list(Verdict)
    return sorted(results, key=lambda r: order.index(r.verdict))


def sheet_sizes() -> list[str]:
    """Las tallas que salen en alguna ficha, de menor a mayor y primero las europeas."""
    labels = {_size_label(sheet, size.us_men) for sheet in SHEETS for size in sheet.sizes}
    return sorted(labels, key=lambda text: (text[:2], float(text[3:])))


def filter_sheets(
    results: Iterable[SheetResult], size: str | None = None, budget_minor: int | None = None
) -> list[SheetResult]:
    """Las que caben en el presupuesto y, con ``size``, solo la cuenta de esa talla."""
    found = [r for r in results if budget_minor is None or r.sheet.retail_minor <= budget_minor]
    if size is not None:
        found = [
            SheetResult(r.sheet, only.verdict, only, (only,))
            for r in found
            for only in r.sizes
            if only.size == size
        ]
    order = list(Verdict)
    return sorted(found, key=lambda r: order.index(r.verdict))


def _evaluate(sheet: DealSheet, reserve: int) -> SheetResult:
    sizes = tuple(_evaluate_size(sheet, size, reserve) for size in sheet.sizes)
    order = list(Verdict)
    best = min(sizes, key=lambda s: (order.index(s.verdict), -s.profit_minor))
    return SheetResult(sheet, best.verdict, best, sizes)


def _evaluate_size(sheet: DealSheet, size: SizeSale, reserve: int) -> SizeResult:
    resale = convert(Money(size.median_usd * 100, "USD"), USD_TO_EUR).converted.amount_minor
    buying = AcquisitionCosts(sheet.retail_minor)
    selling = SellingCosts(FEE_BASIS_POINTS, SHIPPING_MINOR)
    usual = estimate_profit(resale, buying, selling, reserve)
    low_sale = divide_half_up(resale * LOW_SALE_BASIS_POINTS, BASIS_POINTS)
    low = estimate_profit(low_sale, buying, selling, reserve)
    if usual.profit_minor is None or low.profit_minor is None:  # no pasa: no falta ningún coste
        raise ValueError(f"Faltan costes en la ficha {sheet.sku}")
    if usual.profit_minor <= 0:
        verdict = Verdict.SKIP
    elif low.profit_minor < 0 or size.sales < MIN_SALES:
        verdict = Verdict.TIGHT
    else:
        verdict = Verdict.BUY
    return SizeResult(
        size=_size_label(sheet, size.us_men),
        sales=size.sales,
        resale_minor=resale,
        profit_minor=usual.profit_minor,
        low_profit_minor=low.profit_minor,
        limit_minor=max_unit_price(low, buying),
        verdict=verdict,
    )


def _size_label(sheet: DealSheet, us_men: str) -> str:
    row = equivalent_sizes(sheet.brand, f"US {us_men} M") if sheet.eu_sizes else None
    return f"US {us_men}" if row is None else f"EU {row.eu}"

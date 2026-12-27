"""La calculadora del bot para quien no es el dueño, si este la activa.

No recibe la base de datos: así no puede enseñar compras, precios guardados ni tarifas propias.
Solo usa los números del mensaje y las comisiones publicadas de ``KNOWN_FEES``.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from app.application.fees import KNOWN_FEES, KNOWN_FEES_AT, charges_minimum
from app.domain.analysis_config import AnalysisConfig
from app.domain.money import (
    BASE_CURRENCY,
    Money,
    MoneyError,
    parse_amount,
    without_thousands,
)
from app.domain.profitability import (
    AcquisitionCosts,
    SellingCosts,
    estimate_profit,
    max_unit_price,
)
from app.domain.scoring import percent

HELP = """Te digo si un par sale a cuenta para revenderlo.

Escribe lo que cuesta y por cuánto se vende, en euros:
120 180

Si pagas tú el envío al vender, ponlo al final:
120 180 6

Solo hago cuentas: no compro, no vendo y no te recomiendo nada.
/privacidad - qué hago con lo que escribes"""
PRIVACY = """No guardo lo que escribes, ni tu nombre, ni quién eres.

Uso los números de tu mensaje para contestarte y nada más. Para evitar abusos recuerdo durante un minuto, sin escribirlo en ningún sitio, cuántos mensajes llegan de cada chat.

Tus mensajes pasan por Telegram, que tiene su propia política de privacidad. Si quieres dejar de usarlo, bloquea el bot."""  # noqa: E501
WINDOW = timedelta(minutes=1)


def _money(minor: int) -> str:
    return str(Money(minor, BASE_CURRENCY))


def read_numbers(text: str) -> tuple[int, int, int] | None:
    """``"120€ 180 6"`` → compra, venta y envío en céntimos. ``None`` si no es una cuenta."""
    words = text.replace("€", " ").split()
    if len(words) not in (2, 3):
        return None
    try:
        amounts = [parse_amount(without_thousands(word), BASE_CURRENCY) for word in words]
    except MoneyError:
        return None
    price, sale, shipping = (*amounts, 0)[:3]
    return (price, sale, shipping) if price >= 0 and sale > 0 and shipping >= 0 else None


def quote_text(numbers: tuple[int, int, int], config: AnalysisConfig) -> str:
    """La cuenta en cada plataforma conocida, de la que más deja a la que menos."""
    price, sale, shipping = numbers
    acquisition = AcquisitionCosts(price)
    found = []
    for fee in KNOWN_FEES:
        selling = SellingCosts(fee.fee_basis_points, shipping, fee.fixed_fee_minor)
        estimate = estimate_profit(sale, acquisition, selling, config.return_reserve_basis_points)
        found.append((fee, estimate.profit_minor, max_unit_price(estimate, acquisition)))
    found.sort(key=lambda row: -row[1])
    lines = [
        f"Compras por {_money(price)} y vendes por {_money(sale)}"
        + (f", con {_money(shipping)} de envío." if shipping else ", sin pagar tú el envío."),
        "",
    ]
    for fee, profit, limit in found:
        result = f"quedan {_money(profit)}" if profit >= 0 else f"pierdes {_money(abs(profit))}"
        top = "no compensa ni gratis" if limit is None else f"paga como máximo {_money(limit)}"
        lines.append(f"{fee.marketplace}: {result} ({top})")
    lines += [
        "",
        f"Comisiones para vender desde España, a {KNOWN_FEES_AT:%d/%m/%Y}, y un "
        f"{percent(config.return_reserve_basis_points)} por si te lo devuelven. En cada sitio se "
        "vende a un precio distinto.",
    ]
    if any(charges_minimum(fee.marketplace, sale) for fee in KNOWN_FEES):
        lines.append("StockX cobra un mínimo en ventas baratas: ahí quedaría algo menos.")
    lines.append("Es una estimación, sin impuestos. Puedes perder dinero.")
    return "\n".join(lines)


def public_reply(text: str, config: AnalysisConfig) -> str:
    """Respuesta a cualquiera: una cuenta, la privacidad o cómo se usa."""
    words = text.split()
    if words and words[0].lower() in ("/privacidad", "/privacy"):
        return PRIVACY
    numbers = read_numbers(text)
    return HELP if numbers is None else quote_text(numbers, config)


class RateLimiter:
    """Cuántos mensajes de desconocidos se contestan por minuto. Vive solo en memoria."""

    def __init__(self, per_chat: int = 6, total: int = 40) -> None:
        self._per_chat = per_chat
        self._total = total
        self._answered: deque[tuple[datetime, str]] = deque()

    def allow(self, chat_id: str, now: datetime) -> bool:
        while self._answered and now - self._answered[0][0] >= WINDOW:
            self._answered.popleft()
        own = sum(chat == chat_id for _, chat in self._answered)
        if len(self._answered) >= self._total or own >= self._per_chat:
            return False
        self._answered.append((now, chat_id))
        return True

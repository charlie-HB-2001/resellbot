"""Varios precios de una misma variante, escritos o pegados uno por línea."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo

from sqlalchemy.orm import Session

from app.application.errors import RuleViolation
from app.application.market_data import DuplicateObservation, add_manual_observation
from app.domain.models import Condition, ObservationType
from app.domain.money import BASE_CURRENCY, MoneyError, parse_amount, without_thousands
from app.infrastructure.connectors.manual_csv import parse_datetime

MAX_LINES = 500
MAX_SHOWN = 10


@dataclass(frozen=True, slots=True)
class PastedPrices:
    saved: int
    repeated: int  # ya estaban guardados, o la misma línea dos veces


def _parse_line(line: str, now: datetime, timezone: tzinfo) -> tuple[datetime, int]:
    """``31/12/2026 [18:30] 189,50 [€]``, separado por espacios, tabuladores o punto y coma."""
    words = line.replace(";", " ").replace("€", " ").split()
    if words and words[-1].upper() == BASE_CURRENCY:
        words.pop()
    if len(words) not in (2, 3):
        raise ValueError("escribe la fecha y el precio, como 31/12/2026 189,50")
    *when, price = words
    price_minor = parse_amount(without_thousands(price), BASE_CURRENCY)
    if price_minor <= 0:
        raise ValueError(f"el precio debe ser positivo: {price!r}")
    return parse_datetime(" ".join(when), now, timezone), price_minor


def add_pasted_prices(
    session: Session,
    text: str,
    *,
    variant_id: int,
    source: str,
    observation_type: ObservationType,
    condition: Condition,
    timezone: tzinfo,
    region: str | None = None,
    now: datetime | None = None,
) -> PastedPrices:
    """Guarda una observación en EUR por línea. Si alguna línea falla, no guarda ninguna.

    Las repetidas se cuentan y se saltan: así se puede volver a pegar una lista ampliada.
    El llamador hace ``commit``.
    """
    now = now or datetime.now(UTC)
    lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not lines:
        raise RuleViolation("No hay ningún precio que guardar")
    if len(lines) > MAX_LINES:
        raise RuleViolation(f"Pega como máximo {MAX_LINES} precios cada vez")
    rows, errors = [], []
    for number, line in lines:
        try:
            rows.append(_parse_line(line, now, timezone))
        except (MoneyError, ValueError) as exc:
            errors.append(f"Línea {number}: {exc}")
    if errors:
        shown = errors[:MAX_SHOWN]
        if len(errors) > MAX_SHOWN:
            shown.append(f"… y {len(errors) - MAX_SHOWN} líneas más")
        raise RuleViolation("  \n".join(["No se ha guardado ningún precio.", *shown]))
    saved = 0
    for observed_at, price_minor in rows:
        try:
            add_manual_observation(
                session,
                variant_id=variant_id,
                source=source,
                observed_at=observed_at,
                price_minor=price_minor,
                observation_type=observation_type,
                condition=condition,
                region=region,
            )
        except DuplicateObservation:
            continue
        saved += 1
    return PastedPrices(saved, len(rows) - saved)

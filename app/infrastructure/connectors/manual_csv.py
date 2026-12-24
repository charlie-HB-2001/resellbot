"""Lectura y validación de la plantilla CSV de observaciones manuales.

Formato documentado en ``docs/IMPORTACION_CSV.md``. Cada fila se valida por
separado: las válidas se devuelven normalizadas y las inválidas se devuelven
con su número de fila y motivos. Ningún error se descarta en silencio.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta, tzinfo

from app.domain.errors import ErrorKind
from app.domain.models import (
    Condition,
    ObservationInput,
    ObservationType,
    SizeError,
    SourceType,
    normalize_size,
)
from app.domain.money import (
    MoneyError,
    parse_amount,
    validate_currency,
    without_symbol,
    without_thousands,
)
from app.infrastructure.connectors.base import (
    Availability,
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    RowError,
    SourcePolicy,
)

EXPECTED_COLUMNS: tuple[str, ...] = (
    "brand",
    "product_name",
    "sku",
    "size",
    "source",
    "observed_at",
    "price",
    "currency",
    "observation_type",
    "condition",
    "source_reference",
)
# Pueden faltar en la cabecera; vacías significan "desconocido".
OPTIONAL_COLUMNS: tuple[str, ...] = ("region", "sample_size")
REQUIRED_COLUMNS = frozenset(
    {
        "brand",
        "product_name",
        "size",
        "source",
        "observed_at",
        "price",
        "currency",
        "observation_type",
    }
)
# Margen para pequeñas diferencias de reloj; más allá, una fecha futura es un error.
MAX_CLOCK_SKEW = timedelta(minutes=5)
# Como deja las fechas Excel en español. Van en hora local y con el día delante.
LOCAL_FORMATS = ("%d/%m/%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d")


class CsvHeaderError(ConnectorError, ValueError):
    """El archivo no tiene las columnas esperadas; no se importa nada."""

    kind = ErrorKind.INVALID_DATA


def decode_csv(content: bytes) -> str:
    """Texto del archivo: UTF-8 o, si no lo es, la codificación del «CSV» de Excel en Windows."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CsvHeaderError("No se puede leer el texto. En Excel, guárdalo como «CSV UTF-8»")


def _check_header(header: list[str] | None) -> None:
    if not header:
        raise CsvHeaderError("El archivo está vacío o no tiene cabecera")
    columns = [name.strip().lower() for name in header]
    missing = [c for c in EXPECTED_COLUMNS if c not in columns]
    unexpected = [c for c in columns if c not in EXPECTED_COLUMNS + OPTIONAL_COLUMNS]
    duplicated = sorted({c for c in columns if columns.count(c) > 1})
    problems = []
    if missing:
        problems.append(f"faltan columnas: {', '.join(missing)}")
    if unexpected:
        problems.append(f"columnas no reconocidas: {', '.join(unexpected)}")
    if duplicated:
        problems.append(f"columnas repetidas: {', '.join(duplicated)}")
    if problems:
        raise CsvHeaderError("Cabecera inválida: " + "; ".join(problems))


def _local_datetime(text: str, timezone: tzinfo) -> datetime | None:
    for pattern in LOCAL_FORMATS:
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone)
        except ValueError:
            continue
    return None


def parse_datetime(text: str, now: datetime, timezone: tzinfo) -> datetime:
    """Fecha en UTC. Sin zona horaria se entiende local, con el día delante."""
    try:
        value = _local_datetime(text, timezone) or datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"fecha no válida (usa 31/12/2026, 31/12/2026 18:30 o 2026-12-31T18:30:00Z): {text!r}"
        ) from exc
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"la fecha debe indicar zona horaria (Z o +01:00): {text!r}")
    value = value.astimezone(UTC)
    if value > now + MAX_CLOCK_SKEW:
        raise ValueError(f"la fecha está en el futuro: {text!r}")
    return value


def _parse_row(
    raw: dict[str, str], now: datetime, timezone: tzinfo
) -> ObservationInput | list[str]:
    values = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}
    reasons: list[str] = []

    for column in sorted(REQUIRED_COLUMNS):
        if not values.get(column):
            reasons.append(f"{column} vacío")

    size = observed_at = currency = observation_type = None
    price_minor: int | None = None
    condition = Condition.UNKNOWN

    if values.get("size"):
        try:
            size = normalize_size(values["size"])
        except SizeError as exc:
            reasons.append(str(exc))
    if values.get("observed_at"):
        try:
            observed_at = parse_datetime(values["observed_at"], now, timezone)
        except ValueError as exc:
            reasons.append(str(exc))
    if values.get("currency"):
        try:
            currency = validate_currency(values["currency"])
        except MoneyError as exc:
            reasons.append(str(exc))
    if values.get("price") and currency:
        try:
            price = without_thousands(without_symbol(values["price"], currency))
            price_minor = parse_amount(price, currency)
        except MoneyError as exc:
            reasons.append(str(exc))
        else:
            if price_minor <= 0:
                reasons.append(f"el precio debe ser positivo: {values['price']!r}")
    if values.get("observation_type"):
        try:
            observation_type = ObservationType(values["observation_type"].lower())
        except ValueError:
            allowed = ", ".join(t.value for t in ObservationType)
            reasons.append(
                f"observation_type no permitido: {values['observation_type']!r} (usa {allowed})"
            )
    if values.get("condition"):
        try:
            condition = Condition(values["condition"].lower())
        except ValueError:
            reasons.append(
                f"condition no permitida: {values['condition']!r} (usa new, used o unknown)"
            )

    sample_size: int | None = None
    if text := values.get("sample_size"):
        if text.isascii() and text.isdigit() and int(text) > 0:
            sample_size = int(text)
        else:
            reasons.append(f"sample_size debe ser un entero positivo: {text!r}")

    if reasons:
        return reasons
    return ObservationInput(
        brand=" ".join(values["brand"].split()),
        product_name=" ".join(values["product_name"].split()),
        sku=values.get("sku", "").upper() or None,
        size=size,
        source=" ".join(values["source"].split()),
        observed_at=observed_at,
        price_minor=price_minor,
        currency=currency,
        observation_type=observation_type,
        condition=condition,
        source_reference=values.get("source_reference") or None,
        region=values.get("region") or None,
        sample_size=sample_size,
    )


def parse_observations_csv(
    text: str, now: datetime | None = None, timezone: tzinfo = UTC
) -> FetchResult:
    """Valida el contenido de un CSV de observaciones.

    ``timezone`` es la de las fechas que no la indican, como ``31/12/2026``.

    Lanza ``CsvHeaderError`` si la cabecera no es la esperada. Las filas
    totalmente vacías se ignoran; cualquier otra fila acaba en ``rows`` o en
    ``errors``.
    """
    now = now or datetime.now(UTC)
    # Excel para Mac puede separar las líneas solo con "\r".
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    # Excel en español separa con punto y coma. En la cabecera no puede haber otro uso.
    delimiter = ";" if ";" in text.split("\n", 1)[0] else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    try:
        return _read_rows(reader, now, timezone)
    except csv.Error as exc:
        raise CsvHeaderError(f"El archivo está dañado cerca de la línea {reader.line_num}") from exc


def _read_rows(reader: csv.DictReader, now: datetime, timezone: tzinfo) -> FetchResult:
    _check_header(reader.fieldnames)
    result = FetchResult()
    for raw in reader:
        row_number = reader.line_num
        if None in raw:
            result.errors.append(
                RowError(row_number, ("la fila tiene más columnas que la cabecera",))
            )
            continue
        if not any((v or "").strip() for v in raw.values()):
            continue
        if any("\n" in (v or "") for v in raw.values()):
            # Unas comillas sin cerrar se tragan las filas siguientes: hay que decirlo.
            reason = "hay unas comillas sin cerrar, o una celda con varias líneas, antes de esta"
            result.errors.append(RowError(row_number, (f"{reason}: revisa las filas anteriores",)))
            continue
        parsed = _parse_row(raw, now, timezone)
        if isinstance(parsed, ObservationInput):
            result.rows.append((row_number, parsed))
        else:
            result.errors.append(RowError(row_number, tuple(parsed)))
    return result


class ManualCsvConnector(MarketConnector):
    """Exportación propia del usuario; cada fila declara su fuente de origen."""

    def __init__(self, text: str, now: datetime | None = None, timezone: tzinfo = UTC) -> None:
        self._text = text
        self._now = now
        self._timezone = timezone

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key="manual_csv",
            source_name="CSV manual",
            source_type=SourceType.MANUAL_IMPORT,
            access_method="Archivo CSV aportado por el usuario; sin red",
            permission_verified=True,
            permission_note="Datos introducidos por el propio usuario",
            min_interval=timedelta(0),
            policy=SourcePolicy(
                documentation="docs/IMPORTACION_CSV.md",
                authentication="Ninguna",
                allowed_data="Precios que el usuario puede usar según las condiciones de su origen",
                rate_limits="Sin consultas externas",
                cost="Gratis",
                attribution="Cada fila conserva el nombre de su fuente",
                retention="La que permita el origen de los datos; la decide el usuario",
                on_error="Informe con cada fila rechazada y su motivo",
            ),
        )

    def availability(self) -> Availability:
        if self._text.strip():
            return Availability(True)
        return Availability(False, "El archivo está vacío")

    def fetch(self, scope: FetchScope) -> FetchResult:
        parsed = parse_observations_csv(self._text, self._now, self._timezone)
        rows = [row for row in parsed.rows if scope.includes(row[1])]
        excess = [
            RowError(number, (f"supera el límite de {scope.limit} filas por importación",))
            for number, _ in rows[scope.limit :]
        ]
        return FetchResult(rows=rows[: scope.limit], errors=parsed.errors + excess)

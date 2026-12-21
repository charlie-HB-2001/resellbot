from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.domain.models import Condition, ObservationType
from app.infrastructure.connectors.manual_csv import CsvHeaderError, parse_observations_csv

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_valid_rows_are_normalized() -> None:
    parsed = parse_observations_csv((FIXTURES / "observaciones_validas.csv").read_text(), NOW)
    assert parsed.errors == []
    assert len(parsed.rows) == 3
    _, second = parsed.rows[1]
    assert second.price_minor == 14050
    assert second.observed_at == datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    assert second.observation_type is ObservationType.COMPLETED_SALE
    _, third = parsed.rows[2]
    assert third.condition is Condition.UNKNOWN
    assert third.source_reference is None


def test_invalid_rows_reported_with_reason() -> None:
    parsed = parse_observations_csv((FIXTURES / "observaciones_con_errores.csv").read_text(), NOW)
    # La fila 8 es un duplicado exacto de la 2: eso lo detecta la importación, no el parser.
    assert [n for n, _ in parsed.rows] == [2, 8]
    reasons = {e.row_number: " ".join(e.reasons) for e in parsed.errors}
    assert "positivo" in reasons[3]
    assert "sin sistema" in reasons[4]
    assert "zona horaria" in reasons[5]
    assert "Moneda" in reasons[6]
    assert "observation_type" in reasons[7]


def test_header_errors_block_import() -> None:
    with pytest.raises(CsvHeaderError, match="faltan columnas"):
        parse_observations_csv("brand,product_name\nA,B\n", NOW)
    with pytest.raises(CsvHeaderError):
        parse_observations_csv("", NOW)


def test_future_date_rejected() -> None:
    header = (FIXTURES / "observaciones_validas.csv").read_text().splitlines()[0]
    row = "A,B,,EU 42,F,2027-01-01T00:00:00Z,10,EUR,ask,,"
    parsed = parse_observations_csv(f"{header}\n{row}\n", NOW)
    assert "futuro" in parsed.errors[0].reasons[0]


def test_extra_columns_in_row_rejected() -> None:
    header = (FIXTURES / "observaciones_validas.csv").read_text().splitlines()[0]
    row = "A,B,,EU 42,F,2026-11-01T00:00:00Z,10,EUR,ask,,,extra"
    parsed = parse_observations_csv(f"{header}\n{row}\n", NOW)
    assert parsed.rows == [] and len(parsed.errors) == 1


def test_optional_region_and_sample_size() -> None:
    header = (FIXTURES / "observaciones_validas.csv").read_text().splitlines()[0]
    row = "A,B,,EU 42,F,2026-11-01T00:00:00Z,10,EUR,completed_sale,new,"
    text = f"{header},region,sample_size\n{row},ES,12\n{row},,\n{row},ES,muchas\n"
    parsed = parse_observations_csv(text, NOW)
    assert [(o.region, o.sample_size) for _, o in parsed.rows] == [("ES", 12), (None, None)]
    assert "sample_size" in parsed.errors[0].reasons[0]

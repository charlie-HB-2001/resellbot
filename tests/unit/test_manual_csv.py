from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.domain.models import Condition, ObservationType
from app.infrastructure.connectors.manual_csv import (
    CsvHeaderError,
    decode_csv,
    parse_observations_csv,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
DATE = "2026-11-01T10:00:00Z"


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


def test_file_saved_by_spanish_excel_is_accepted() -> None:
    text = (FIXTURES / "observaciones_validas.csv").read_text()
    header, *rows = text.splitlines()
    excel = "\ufeff" + "\r\n".join(line.replace(",", ";") for line in (header, *rows))
    parsed = parse_observations_csv(excel, NOW)
    assert parsed.errors == [] and parsed.rows == parse_observations_csv(text, NOW).rows


@pytest.mark.parametrize(
    ("price", "minor"), [("1.234,50", 123450), ("189,5", 18950), ("1.234,50 €", 123450)]
)
def test_spanish_prices(price: str, minor: int) -> None:
    ((_, row),) = parse_observations_csv(_priced(price), NOW).rows
    assert row.price_minor == minor


@pytest.mark.parametrize("price", ["1.200", "1,200"])
def test_a_price_that_could_be_a_thousand_or_one_is_rejected(price: str) -> None:
    (error,) = parse_observations_csv(_priced(price), NOW).errors
    assert "1200" in " ".join(error.reasons)


def _priced(price: str) -> str:
    return (
        "brand;product_name;sku;size;source;observed_at;price;currency;observation_type;"
        "condition;source_reference\n"
        f"Marca;Modelo;;EU 42;Fuente;{DATE};{price};EUR;completed_sale;new;\n"
    )


@pytest.mark.parametrize(
    ("text", "utc"),
    [
        ("01/11/2026", datetime(2026, 10, 31, 23, tzinfo=UTC)),  # 1 de noviembre, no 11 de enero
        ("2026-11-01", datetime(2026, 10, 31, 23, tzinfo=UTC)),
        ("1/7/2026 9:05", datetime(2026, 7, 1, 7, 5, tzinfo=UTC)),
        ("2026-11-01T10:00:00Z", datetime(2026, 11, 1, 10, tzinfo=UTC)),
    ],
)
def test_dates_without_a_zone_are_local_and_day_first(text: str, utc: datetime) -> None:
    content = _priced("10").replace(DATE, text)
    ((_, row),) = parse_observations_csv(content, NOW, ZoneInfo("Europe/Madrid")).rows
    assert row.observed_at == utc


@pytest.mark.parametrize("text", ["11/31/2026", "31/12/26", "2026-11-01T10:00:00", "ayer"])
def test_doubtful_dates_are_rejected(text: str) -> None:
    (error,) = parse_observations_csv(_priced("10").replace(DATE, text), NOW).errors
    assert "fecha" in error.reasons[0]


def test_both_excel_encodings_are_read() -> None:
    for encoding in ("utf-8", "utf-8-sig", "cp1252"):
        assert decode_csv("Año;Édition".encode(encoding)) == "Año;Édition"
    with pytest.raises(CsvHeaderError, match="UTF-8"):
        decode_csv(b"\x81")


def test_lines_separated_like_in_old_macs() -> None:
    ((_, row),) = parse_observations_csv(_priced("10").replace("\n", "\r"), NOW).rows
    assert row.price_minor == 1000


def test_unclosed_quotes_do_not_hide_the_following_rows() -> None:
    header, row, _ = _priced("10").split("\n")
    (error,) = parse_observations_csv("\n".join([header, f'"{row}', row, row]), NOW).errors
    assert "comillas" in error.reasons[0]


def test_a_damaged_file_is_explained() -> None:
    with pytest.raises(CsvHeaderError, match="dañado"):
        parse_observations_csv(_priced("1" * 200_000), NOW)


def test_a_price_that_does_not_fit_in_the_database_is_rejected() -> None:
    (error,) = parse_observations_csv(_priced("9" * 20), NOW).errors
    assert "demasiado grande" in error.reasons[0]

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.domain.models import SourceType
from app.infrastructure.connectors.base import ConnectorError, FetchScope, MarketConnector
from app.infrastructure.connectors.example_source import DEFAULT_FIXTURE, DemoConnector
from app.infrastructure.connectors.manual_csv import CsvHeaderError, ManualCsvConnector

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)


def test_interface_cannot_be_partially_implemented() -> None:
    class Incomplete(MarketConnector):
        pass

    with pytest.raises(TypeError):
        Incomplete()


def test_every_source_documents_its_conditions() -> None:
    assert ManualCsvConnector("").info.policy and DemoConnector().info.policy
    with pytest.raises(ValueError, match="cost"):
        replace(DemoConnector().info.policy, cost=" ")


def test_demo_data_is_clearly_fictional() -> None:
    connector = DemoConnector(clock=lambda: NOW)
    assert connector.info.source_type is SourceType.DEMO
    assert "ficticios" in connector.info.source_name
    result = connector.fetch(FetchScope())
    assert result.rows and not result.errors
    assert all("DEMO" in obs.brand and obs.observed_at <= NOW for _, obs in result.rows)
    assert "FICTICIOS" in json.loads(DEFAULT_FIXTURE.read_text(encoding="utf-8"))["_aviso"]


def test_scope_filters_by_sku_date_and_limit() -> None:
    connector = DemoConnector(clock=lambda: NOW)
    rows = connector.fetch(FetchScope(skus=frozenset({"DEMO-002"}))).rows
    assert {obs.sku for _, obs in rows} == {"DEMO-002"}
    since = datetime(2026, 11, 28, tzinfo=UTC)
    rows = connector.fetch(FetchScope(since=since)).rows
    assert rows and all(obs.observed_at >= since for _, obs in rows)
    assert len(connector.fetch(FetchScope(limit=2)).rows) == 2


def test_demo_reports_broken_rows_and_files(tmp_path: Path) -> None:
    fixture = tmp_path / "demo.json"
    assert not DemoConnector(fixture).availability().available
    fixture.write_text('{"observations": [{"currency": "EUR"}]}')
    result = DemoConnector(fixture).fetch(FetchScope())
    assert result.rows == [] and result.errors[0].row_number == 1
    fixture.write_text("no es json")
    with pytest.raises(ConnectorError):
        DemoConnector(fixture).fetch(FetchScope())


def test_manual_csv_follows_the_interface() -> None:
    text = (FIXTURES / "observaciones_validas.csv").read_text()
    connector = ManualCsvConnector(text, NOW)
    assert connector.availability().available
    assert len(connector.fetch(FetchScope()).rows) == 3
    limited = connector.fetch(FetchScope(limit=1))
    assert len(limited.rows) == 1 and len(limited.errors) == 2
    with pytest.raises(CsvHeaderError):
        ManualCsvConnector("a,b\n1,2\n").fetch(FetchScope())
    assert not ManualCsvConnector(" ").availability().available

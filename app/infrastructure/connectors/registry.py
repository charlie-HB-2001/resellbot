"""Conectores consultables. Un conector real se añade aquí tras verificar su permiso.

El CSV manual no figura porque no se consulta: necesita un archivo del usuario.
"""

from __future__ import annotations

from app.config import Settings
from app.infrastructure.connectors.base import MarketConnector
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.connectors.stockx import build_stockx


def build_connectors(settings: Settings) -> dict[str, MarketConnector]:
    connectors: list[MarketConnector] = [DemoConnector()]
    # Sin credenciales, StockX no aparece.
    if (stockx := build_stockx(settings)) is not None:
        connectors.append(stockx)
    return {connector.info.key: connector for connector in connectors}

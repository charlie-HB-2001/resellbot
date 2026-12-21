"""Conectores consultables. Un conector real se añade aquí tras verificar su permiso.

El CSV manual no figura porque no se consulta: necesita un archivo del usuario.
"""

from __future__ import annotations

from app.infrastructure.connectors.base import MarketConnector
from app.infrastructure.connectors.example_source import DemoConnector


def build_connectors() -> dict[str, MarketConnector]:
    connectors: list[MarketConnector] = [DemoConnector()]
    return {connector.info.key: connector for connector in connectors}

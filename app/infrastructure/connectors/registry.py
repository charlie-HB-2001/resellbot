"""Conectores consultables. Un conector real se añade aquí tras verificar su permiso.

El CSV manual no figura porque no se consulta: necesita un archivo del usuario.
"""

from __future__ import annotations

from app.config import Settings
from app.infrastructure.connectors.base import MarketConnector
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.connectors.goat import build_goat
from app.infrastructure.connectors.packet import build_packet
from app.infrastructure.connectors.stockx import build_stockx


def build_connectors(settings: Settings) -> dict[str, MarketConnector]:
    connectors: list[MarketConnector] = [DemoConnector()]
    # Sin credenciales, una fuente no aparece.
    # Packet, al final: es el respaldo de las anteriores.
    found = (build_stockx(settings), build_goat(settings), build_packet(settings))
    connectors += [c for c in found if c is not None]
    return {connector.info.key: connector for connector in connectors}

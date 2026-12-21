"""El dominio es puro y las capas interiores no conocen a la API ni al panel."""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
FORBIDDEN = {
    "domain": (
        "app.application",
        "app.infrastructure",
        "app.api",
        "app.dashboard",
        "sqlalchemy",
        "fastapi",
        "streamlit",
        "httpx",
    ),
    "application": ("app.api", "app.dashboard", "fastapi", "streamlit", "httpx"),
    "infrastructure": ("app.api", "app.dashboard", "fastapi", "streamlit"),
}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module} | {f"{node.module}.{alias.name}" for alias in node.names}
    return names


@pytest.mark.parametrize("layer", FORBIDDEN)
def test_layer_does_not_import_outwards(layer: str) -> None:
    for path in (APP / layer).rglob("*.py"):
        bad = {
            name
            for name in _imports(path)
            if any(name == f or name.startswith(f + ".") for f in FORBIDDEN[layer])
        }
        assert not bad, f"{path.name}: {bad}"

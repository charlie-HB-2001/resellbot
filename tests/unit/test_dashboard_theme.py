"""El tema del panel se lee bien y todo lo que usa está en el repositorio."""

import re
import tomllib
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
THEME = CONFIG["theme"]
DASHBOARD = ROOT / "app" / "dashboard"
MIN_TEXT_CONTRAST = 4.5  # WCAG 2.1, nivel AA
# Streamlit escribe siempre en blanco sobre primaryColor. Ningún verde llega a 4,5 a la vez con
# ese blanco y como texto sobre el fondo.
MIN_LABEL_CONTRAST = 4.0


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: str, second: str) -> float:
    dark, light = sorted((_luminance(first), _luminance(second)))
    return (light + 0.05) / (dark + 0.05)


def test_text_is_readable_on_every_surface() -> None:
    surfaces = [
        section[name]
        for section in (THEME, THEME["sidebar"])
        for name in ("backgroundColor", "secondaryBackgroundColor")
    ]
    texts = [THEME[n] for n in ("textColor", "dataframeHeaderTextColor", "linkColor")]
    pairs = list(product(texts, surfaces))
    pairs += [
        (THEME[f"{color}TextColor"], THEME[f"{color}BackgroundColor"])
        for color in ("blue", "green", "yellow", "red", "gray")
    ]
    assert {p: _contrast(*p) for p in pairs if _contrast(*p) < MIN_TEXT_CONTRAST} == {}
    assert _contrast(THEME["primaryColor"], THEME["backgroundColor"]) >= MIN_LABEL_CONTRAST
    assert _contrast("#ffffff", THEME["primaryColor"]) >= MIN_LABEL_CONTRAST


def test_fonts_and_pictures_are_local() -> None:
    """El panel no pide nada a internet, y no falta ningún archivo."""
    css = (DASHBOARD / "panel.css").read_text(encoding="utf-8")
    addresses = [face["url"] for face in THEME["fontFaces"]] + re.findall(r'url\("([^"]+)"\)', css)
    assert CONFIG["server"]["enableStaticServing"]
    assert addresses
    for address in addresses:
        assert address.startswith("app/static/")
        assert (DASHBOARD / "static" / address.removeprefix("app/static/")).is_file(), address

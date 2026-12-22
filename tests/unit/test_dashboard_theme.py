"""El tema del panel se lee bien en claro y en oscuro."""

import tomllib
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
THEME = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))["theme"]
MIN_TEXT_CONTRAST = 4.5  # WCAG 2.1, nivel AA
# Streamlit escribe siempre en blanco sobre primaryColor. En oscuro ningún azul llega a 4,5 a la
# vez con ese blanco y como texto sobre el fondo.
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


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_text_is_readable_on_every_surface(mode: str) -> None:
    theme = THEME[mode]
    surfaces = [
        section[name]
        for section in (theme, theme["sidebar"])
        for name in ("backgroundColor", "secondaryBackgroundColor")
    ]
    pairs = list(product([theme["textColor"], theme["dataframeHeaderTextColor"]], surfaces))
    # Enlaces y pestaña activa.
    pairs += [(theme[name], theme["backgroundColor"]) for name in ("primaryColor", "blueTextColor")]
    pairs += [
        (theme[f"{color}TextColor"], theme[f"{color}BackgroundColor"])
        for color in ("blue", "green", "yellow", "red")
    ]
    assert {p: _contrast(*p) for p in pairs if _contrast(*p) < MIN_TEXT_CONTRAST} == {}
    assert _contrast("#ffffff", theme["primaryColor"]) >= MIN_LABEL_CONTRAST

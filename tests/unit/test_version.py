import re
import tomllib
from pathlib import Path

from app.version import RELEASED, VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_version_is_the_same_everywhere() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == VERSION
    news = (ROOT / "docs" / "NOVEDADES.md").read_text(encoding="utf-8")
    newest = re.search(r"^## (.+)$", news, re.MULTILINE).group(1)
    assert newest == f"{VERSION} ({RELEASED:%d/%m/%Y})"

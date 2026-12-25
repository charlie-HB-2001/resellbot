"""El panel no mezcla módulos de dos versiones tras una actualización."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]

# En otro proceso: vaciar ``sys.modules`` aquí dejaría sin efecto los demás tests.
SCRIPT = """
import sys
from pathlib import Path
from streamlit.testing.v1 import AppTest

import app.dashboard.header
{before}
def run():
    result = AppTest.from_file("app/dashboard/streamlit_app.py", default_timeout=60).run()
    assert not result.exception, result.exception
    return result

{after}
"""


def _run(tmp_path: Path, before: str, after: str) -> None:
    for folder in ("app", "migrations"):
        shutil.copytree(
            ROOT / folder, tmp_path / folder, ignore=shutil.ignore_patterns("__pycache__")
        )
    shutil.copy(ROOT / "alembic.ini", tmp_path)
    (tmp_path / "data").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT.format(before=before, after=after)],
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(tmp_path),
            "PATH": "",
            "PYTHONUTF8": "1",
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),  # Windows no abre la red sin ella
            "DATABASE_URL": "sqlite:///data/t.db",
        },
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


def test_updated_code_replaces_the_modules_in_memory(tmp_path):
    _run(
        tmp_path,
        "",
        """
run()
old = sys.modules["app.dashboard.header"]
run()
assert sys.modules["app.dashboard.header"] is old  # sin cambios no se recarga nada
path = Path("app/dashboard/header.py")
path.write_text(path.read_text() + "\\nNEW = 1\\n")
run()
assert sys.modules["app.dashboard.header"].NEW == 1
""",
    )


def test_modules_from_before_the_check_existed_are_replaced(tmp_path):
    _run(
        tmp_path,
        "del app.is_current\ndel app.dashboard.header.show_data_status",
        "run()\nassert hasattr(sys.modules['app.dashboard.header'], 'show_data_status')",
    )


def test_modules_left_behind_by_streamlit_are_replaced(tmp_path):
    _run(
        tmp_path,
        "del app.dashboard.header.show_data_status\ndel sys.modules['app']",
        "run()\nassert hasattr(sys.modules['app.dashboard.header'], 'show_data_status')",
    )

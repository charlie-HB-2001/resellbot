"""Aviso de versión nueva e instalador."""

from pathlib import Path

import httpx
import pytest

from app.infrastructure import updates
from app.infrastructure.updates import INSTALLER, UpdateWatch, is_newer, published_version

ROOT = Path(__file__).resolve().parents[2]


def _site(status: int = 200, text: str = "") -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(status, text=text))


def test_versions_are_compared_as_numbers() -> None:
    assert is_newer("0.14.0", "0.9.1") and is_newer("1.0.0", "0.99.0")
    assert not is_newer("0.14.0", "0.14.0") and not is_newer("0.9.1", "0.14.0")


def test_reads_the_published_version_file() -> None:
    text = (ROOT / "app" / "version.py").read_text(encoding="utf-8")
    from app.version import VERSION

    assert published_version(_site(text=text)) == VERSION


@pytest.mark.parametrize("site", [_site(404), _site(text="<html>"), _site(500)])
def test_unknown_when_github_does_not_answer_well(site: httpx.MockTransport) -> None:
    assert published_version(site) is None


def test_unknown_without_internet() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin red", request=request)

    assert published_version(httpx.MockTransport(fail)) is None


def test_asks_rarely_and_keeps_the_last_answer() -> None:
    answers, now = ["0.15.0", None], [0.0]
    watch = UpdateWatch(ask=lambda: answers.pop(0), clock=lambda: now[0])
    assert watch.latest(5) == "0.15.0"
    now[0] = updates.CHECK_EVERY_SECONDS - 1
    assert watch.latest(5) == "0.15.0" and len(answers) == 1
    now[0] += 1
    assert watch.latest(5) == "0.15.0" and not answers  # sin respuesta, vale la anterior


def test_update_runs_a_copy_of_the_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "resellbot"
    (project / INSTALLER).parent.mkdir(parents=True)
    (project / INSTALLER).write_text("instalador", encoding="utf-8")
    (tmp_path / updates.MARKER).touch()
    for windows in (True, False):
        monkeypatch.setattr(updates, "WINDOWS", windows)
        assert updates.can_update(project) is windows

    opened: list[tuple] = []
    monkeypatch.setattr(updates.os, "startfile", lambda *a: opened.append(a), raising=False)
    updates.start_update(project)
    copy, verb, arguments, _ = opened[0]
    assert project not in Path(copy).parents
    assert Path(copy).read_text(encoding="utf-8") == "instalador"
    assert (verb, arguments) == ("open", '"" actualizar')


def test_installer_is_ready_for_windows() -> None:
    raw = (ROOT / INSTALLER).read_bytes()
    assert raw.startswith(b"@echo off\r\n")  # sin BOM: cmd.exe no lo entiende
    assert raw.count(b"\n") == raw.count(b"\r\n")
    text = raw.decode("utf-8")
    assert "$env:RB_MODE -eq 'actualizar'" in text and updates.MARKER in text

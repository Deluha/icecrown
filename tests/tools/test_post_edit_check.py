"""The post-edit and session-start Claude Code hooks: what they check and how they fail open."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

HOOKS = Path(__file__).resolve().parents[2] / ".claude" / "hooks"
HOOK = HOOKS / "post_edit_check.py"


def payload(path: object) -> dict[str, object]:
    return {"session_id": "s1", "tool_name": "Edit", "tool_input": {"file_path": path}}


def stdin(payload: object) -> io.TextIOWrapper:
    """Return a stdin that holds ``payload`` as Claude Code sends it: JSON in UTF-8 bytes."""
    if not isinstance(payload, bytes):
        payload = json.dumps(payload, ensure_ascii=False).encode()  # a path is not escaped
    return io.TextIOWrapper(io.BytesIO(payload), encoding="cp1252")  # a Windows code page


def test_an_existing_file_in_the_project_is_the_edited_file(
    hook: ModuleType, tmp_path: Path
) -> None:
    for name in ("x.py", "x.md"):
        target = tmp_path / name
        target.write_text("", encoding="utf-8")
        assert hook.edited_file(payload(str(target)), tmp_path) == target.resolve()


def test_other_payloads_name_no_edited_file(hook: ModuleType, tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.py"
    assert hook.edited_file(payload(str(tmp_path / "missing.py")), tmp_path) is None
    assert hook.edited_file(payload(str(outside)), tmp_path) is None
    assert hook.edited_file(payload(None), tmp_path) is None
    assert hook.edited_file({"tool_input": 3}, tmp_path) is None
    assert hook.edited_file({}, tmp_path) is None


def result(
    returncode: int, stdout: str = "F401 unused import\n"
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, *, ruff: bool = True) -> Path:
    """Set up a project in which Claude Code just edited the file ``name``; return its ruff."""
    target = tmp_path / name
    target.write_text("import os\n", encoding="utf-8")
    locked = tmp_path / ".venv" / "bin" / "ruff"
    if ruff:
        locked.parent.mkdir(parents=True)
        locked.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", stdin(payload(str(target))))
    return locked


@pytest.mark.parametrize(("ruff_exit", "blocks"), [(0, False), (1, True), (2, False)])
def test_main_blocks_only_on_ruff_findings(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ruff_exit: int,
    blocks: bool,
) -> None:
    ruff = edit(tmp_path, monkeypatch, "x.py")
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return result(ruff_exit)

    monkeypatch.setattr(subprocess, "run", run)
    assert hook.main() == 0
    assert calls[0][0] == str(ruff)
    assert marker.is_file()
    out = capsys.readouterr().out
    if blocks:
        report = json.loads(out)
        assert report["decision"] == "block"
        assert "F401" in report["reason"]
    else:
        assert out == ""


def test_a_long_ruff_report_is_capped(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edit(tmp_path, monkeypatch, "x.py")
    findings = "".join(f"x.py:{n}:1: F401 unused\n" for n in range(200))
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: result(1, findings))
    assert hook.main() == 0
    assert marker.is_file()
    lines = json.loads(capsys.readouterr().out)["reason"].splitlines()
    assert len(lines) == 60  # the cap, its last line counting what was left out
    assert lines[-1] == "... 142 more line(s) not shown"


def fail_if_run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
    pytest.fail("ruff must not run")


@pytest.mark.parametrize(("name", "ruff"), [("x.md", True), ("x.py", False)])
def test_an_edit_with_nothing_to_lint_only_leaves_the_marker(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    ruff: bool,
) -> None:
    edit(tmp_path, monkeypatch, name, ruff=ruff)  # not Python, or no synced environment
    monkeypatch.setattr(subprocess, "run", fail_if_run)
    assert hook.main() == 0
    assert marker.is_file()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("name", ["missing.py", "../outside.py"])
def test_a_payload_without_an_edited_file_leaves_no_marker(
    hook: ModuleType, marker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (tmp_path / "outside.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project_dir))
    monkeypatch.setattr("sys.stdin", stdin(payload(str(project_dir / name))))
    assert hook.main() == 0
    assert not marker.exists()


def test_a_path_outside_ascii_is_read_as_utf8(
    hook: ModuleType, marker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit(tmp_path, monkeypatch, "Á.md")  # its UTF-8 bytes are not valid in cp1252
    assert hook.main() == 0
    assert marker.is_file()
    assert hook.read_payload(b"\xff{") == {}  # not UTF-8 at all: no payload, no error


def test_an_edit_without_a_session_is_linted_and_leaves_no_marker(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    edit(tmp_path, monkeypatch, "x.py")
    monkeypatch.setattr("sys.stdin", stdin({"tool_input": {"file_path": str(tmp_path / "x.py")}}))
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: result(1))
    assert hook.main() == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "block"
    assert list(marker.parent.iterdir()) == []


@pytest.mark.parametrize(
    "error", [OSError("cannot start"), subprocess.TimeoutExpired(cmd="ruff", timeout=60)]
)
def test_a_ruff_that_cannot_run_does_not_block(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    edit(tmp_path, monkeypatch, "x.py")

    def run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert hook.main() == 0
    assert marker.is_file()
    assert capsys.readouterr().out == ""


def test_the_marker_name_holds_only_safe_characters(hook: ModuleType, marker: Path) -> None:
    assert hook.edit_marker({"session_id": "../a b/c-1_2"}) == marker.with_name(
        "icecrown-edited-abc-1_2"
    )
    assert hook.edit_marker({"session_id": "/"}) is None
    assert hook.edit_marker({}) is None  # no session, no marker


def test_every_hook_launched_through_uv_cannot_fail_the_session() -> None:
    settings = json.loads((HOOKS.parent / "settings.json").read_text(encoding="utf-8"))
    commands = [
        entry["command"]
        for groups in settings["hooks"].values()
        for group in groups
        for entry in group["hooks"]
    ]
    launched = [command for command in commands if command.startswith("uv ")]
    assert len(launched) == 2  # the post-edit and Stop checks
    assert all(command.endswith(" || true") for command in launched)  # uv exits 2 on its errors


def test_the_windows_layout_is_found(hook: ModuleType, tmp_path: Path) -> None:
    ruff = tmp_path / ".venv" / "Scripts" / "ruff.exe"
    ruff.parent.mkdir(parents=True)
    ruff.write_text("", encoding="utf-8")
    assert hook.locked_ruff(tmp_path) == ruff


@pytest.mark.skipif(sys.platform == "win32", reason="the hook is a bash script")
def test_session_start_survives_a_refused_hook_install(tmp_path: Path) -> None:
    script = HOOKS / "session-start.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"
    fake_uv.write_text('#!/bin/sh\ncase "$*" in *"pre-commit install"*) exit 1;; esac\nexit 0\n')
    fake_uv.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CLAUDE_CODE_REMOTE": "true",
        "CLAUDE_PROJECT_DIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "git hooks were not installed" in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="the hook is a bash script")
def test_session_start_survives_a_failed_sync(tmp_path: Path) -> None:
    script = HOOKS / "session-start.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"
    fake_uv.write_text('#!/bin/sh\ncase "$*" in sync*) exit 2;; esac\nexit 0\n')
    fake_uv.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CLAUDE_CODE_REMOTE": "true",
        "CLAUDE_PROJECT_DIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "uv sync failed" in result.stdout
    assert "ready" not in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="the hook is a bash script")
def test_session_start_does_nothing_locally(tmp_path: Path) -> None:
    script = HOOKS / "session-start.sh"
    env = {"PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(tmp_path)}
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

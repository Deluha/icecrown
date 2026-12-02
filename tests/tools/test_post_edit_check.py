"""The post-edit and session-start Claude Code hooks: what they check and how they fail open."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "post_edit_check.py"


@pytest.fixture(scope="module")
def hook() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("post_edit_check", HOOK)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HOOK.parent))  # the hook imports its sibling module, as when run
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(HOOK.parent))


def payload(path: object) -> str:
    return json.dumps({"tool_name": "Edit", "tool_input": {"file_path": path}})


def test_a_python_file_in_the_project_is_checked(hook: ModuleType, tmp_path: Path) -> None:
    target = tmp_path / "x.py"
    target.write_text("", encoding="utf-8")
    assert hook.file_to_check(payload(str(target)), tmp_path) == target.resolve()


@pytest.mark.parametrize("raw", ["not json", json.dumps([1]), json.dumps({"tool_input": 3})])
def test_unreadable_payloads_are_ignored(hook: ModuleType, tmp_path: Path, raw: str) -> None:
    assert hook.file_to_check(raw, tmp_path) is None


def test_other_files_are_ignored(hook: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "x.md").write_text("", encoding="utf-8")
    outside = tmp_path.parent / "outside.py"
    assert hook.file_to_check(payload(str(tmp_path / "x.md")), tmp_path) is None
    assert hook.file_to_check(payload(str(tmp_path / "missing.py")), tmp_path) is None
    assert hook.file_to_check(payload(str(outside)), tmp_path) is None
    assert hook.file_to_check(payload(None), tmp_path) is None


class FakeResult:
    def __init__(self, returncode: int, stdout: str = "F401 unused import\n") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def fake_ruff(project: Path) -> Path:
    ruff = project / ".venv" / "bin" / "ruff"
    ruff.parent.mkdir(parents=True)
    ruff.write_text("", encoding="utf-8")
    return ruff


@pytest.mark.parametrize(("ruff_exit", "blocks"), [(0, False), (1, True), (2, False)])
def test_main_blocks_only_on_ruff_findings(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ruff_exit: int,
    blocks: bool,
) -> None:
    target = tmp_path / "x.py"
    target.write_text("import os\n", encoding="utf-8")
    ruff = fake_ruff(tmp_path)
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> FakeResult:
        calls.append(command)
        return FakeResult(ruff_exit)

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(payload(str(target))))
    monkeypatch.setattr(hook.subprocess, "run", run)
    assert hook.main() == 0
    assert calls[0][0] == str(ruff)
    out = capsys.readouterr().out
    if blocks:
        report = json.loads(out)
        assert report["decision"] == "block"
        assert "F401" in report["reason"]
    else:
        assert out == ""


def test_a_long_ruff_report_is_capped(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = tmp_path / "x.py"
    target.write_text("", encoding="utf-8")
    fake_ruff(tmp_path)
    findings = "".join(f"x.py:{n}:1: F401 unused\n" for n in range(200))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(payload(str(target))))
    monkeypatch.setattr(hook.subprocess, "run", lambda *_, **__: FakeResult(1, findings))
    assert hook.main() == 0
    lines = json.loads(capsys.readouterr().out)["reason"].splitlines()
    assert len(lines) == 61  # the cap, then the count of what was left out
    assert lines[-1] == "... 141 more line(s) not shown"


def test_main_without_a_synced_environment_does_nothing(
    hook: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "x.py"
    target.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(payload(str(target))))
    assert hook.main() == 0


def test_the_windows_layout_is_found(hook: ModuleType, tmp_path: Path) -> None:
    ruff = tmp_path / ".venv" / "Scripts" / "ruff.exe"
    ruff.parent.mkdir(parents=True)
    ruff.write_text("", encoding="utf-8")
    assert hook.locked_ruff(tmp_path) == ruff


@pytest.mark.skipif(sys.platform == "win32", reason="the hook is a bash script")
def test_session_start_survives_a_refused_hook_install(tmp_path: Path) -> None:
    script = HOOK.parent / "session-start.sh"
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
    script = HOOK.parent / "session-start.sh"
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
    script = HOOK.parent / "session-start.sh"
    env = {"PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(tmp_path)}
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

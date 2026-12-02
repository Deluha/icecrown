"""The Stop Claude Code hook: which gates it runs, when it blocks, and how it fails open."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import verify

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "stop_check.py"


@pytest.fixture(scope="module")
def hook() -> Iterator[ModuleType]:
    spec = importlib.util.spec_from_file_location("stop_check", HOOK)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(HOOK.parent))  # the hook imports its sibling module, as when run
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(HOOK.parent))


class FakeResult:
    def __init__(self, returncode: int, stdout: str = "| ruff-check | FAIL |\n") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def project(
    hook: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: object
) -> Path:
    script = tmp_path / "tools" / "verify.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(hook, "find_spec", lambda _: object())  # CI test jobs install no ruff
    return script


def test_only_fast_verify_rows_run(hook: ModuleType) -> None:
    rows = {step.name for step in verify.steps("main")}
    assert set(hook.FAST_STEPS) <= rows
    assert not {"tests", "mypy", "docs-sync"} & set(hook.FAST_STEPS)


@pytest.mark.parametrize(("verify_exit", "blocks"), [(0, False), (1, True), (2, False)])
def test_main_blocks_only_on_a_failing_row(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verify_exit: int,
    blocks: bool,
) -> None:
    script = project(hook, tmp_path, monkeypatch, {"stop_hook_active": False})
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> FakeResult:
        calls.append(command)
        return FakeResult(verify_exit)

    monkeypatch.setattr(hook.subprocess, "run", run)
    assert hook.main() == 0
    assert calls[0][:2] == [sys.executable, str(script)]
    assert calls[0][2:] == [arg for step in hook.FAST_STEPS for arg in ("--only", step)]
    out = capsys.readouterr().out
    if blocks:
        report = json.loads(out)
        assert report["decision"] == "block"
        assert "ruff-check" in report["reason"]
    else:
        assert out == ""


def test_a_long_report_is_capped(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, tmp_path, monkeypatch, {})
    output = "".join(f"line {n}\n" for n in range(200))
    monkeypatch.setattr(hook.subprocess, "run", lambda *_, **__: FakeResult(1, output))
    assert hook.main() == 0
    lines = json.loads(capsys.readouterr().out)["reason"].splitlines()
    assert len(lines) == 61  # the cap, then the count of what was left out
    assert lines[-1] == "... 141 more line(s) not shown"


def fail_if_run(*_: object, **__: object) -> FakeResult:
    pytest.fail("the gates must not run")


def test_a_stop_already_blocked_once_goes_through(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, tmp_path, monkeypatch, {"stop_hook_active": True})
    monkeypatch.setattr(hook.subprocess, "run", fail_if_run)
    assert hook.main() == 0
    assert capsys.readouterr().out == ""


def test_an_unreadable_payload_still_runs_the_gates(
    hook: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project(hook, tmp_path, monkeypatch, {})
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    calls: list[object] = []

    def run(command: list[str], **_: object) -> FakeResult:
        calls.append(command)
        return FakeResult(0)

    monkeypatch.setattr(hook.subprocess, "run", run)
    assert hook.main() == 0
    assert len(calls) == 1


def test_without_the_verify_command_or_a_synced_environment_nothing_runs(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(hook.subprocess, "run", fail_if_run)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert hook.main() == 0  # no tools/verify.py in the project
    project(hook, tmp_path, monkeypatch, {})
    monkeypatch.setattr(hook, "find_spec", lambda _: None)
    assert hook.main() == 0  # ruff is not installed: the environment is not synced
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "error", [OSError("cannot start"), subprocess.TimeoutExpired(cmd="verify", timeout=60)]
)
def test_a_verify_command_that_cannot_run_does_not_block(
    hook: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    project(hook, tmp_path, monkeypatch, {})

    def run(*_: object, **__: object) -> FakeResult:
        raise error

    monkeypatch.setattr(hook.subprocess, "run", run)
    assert hook.main() == 0
    assert capsys.readouterr().out == ""

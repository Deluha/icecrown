"""The Stop Claude Code hook: which gates it runs, when it blocks, and how it fails open."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import verify

if TYPE_CHECKING:
    from types import ModuleType

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "stop_check.py"
FAILING_TABLE = "| Check | Result |\n| ruff-check | FAIL |\n"
CRASH = "Traceback (most recent call last):\n  ...\nFileNotFoundError: git\n"


def stdin(payload: object) -> io.TextIOWrapper:
    """Return a stdin that holds ``payload`` as Claude Code sends it: JSON in UTF-8 bytes."""
    if not isinstance(payload, bytes):
        payload = json.dumps(payload, ensure_ascii=False).encode()  # a path is not escaped
    return io.TextIOWrapper(io.BytesIO(payload), encoding="cp1252")  # a Windows code page


def result(returncode: int, stdout: str = FAILING_TABLE) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def project(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    edited: bool = True,
    stop_hook_active: bool = False,
) -> Path:
    """Set up a project whose session is stopping; return its verify script."""
    script = tmp_path / "tools" / "verify.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    if edited:
        marker.touch()
    payload = {"session_id": "s1", "stop_hook_active": stop_hook_active}
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr("sys.stdin", stdin(payload))
    monkeypatch.setattr(hook, "find_spec", lambda _: object())  # CI test jobs install no ruff
    return script


def test_only_fast_verify_rows_run(hook: ModuleType) -> None:
    rows = {step.name for step in verify.steps("main")}
    assert set(hook.FAST_STEPS) <= rows
    assert not {"tests", "mypy", "docs-sync"} & set(hook.FAST_STEPS)


@pytest.mark.parametrize(("verify_exit", "blocks"), [(0, False), (1, True), (2, False)])
def test_main_blocks_only_on_a_failing_row(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verify_exit: int,
    blocks: bool,
) -> None:
    script = project(hook, marker, tmp_path, monkeypatch)
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return result(verify_exit)

    monkeypatch.setattr(subprocess, "run", run)
    assert hook.main() == 0
    assert calls[0][:2] == [sys.executable, str(script)]
    assert calls[0][2:] == [arg for step in hook.FAST_STEPS for arg in ("--only", step)]
    assert not marker.exists()  # the next stop checks only if the session edits again
    out = capsys.readouterr().out
    if blocks:
        report = json.loads(out)
        assert report["decision"] == "block"
        assert "ruff-check" in report["reason"]
    else:
        assert out == ""


def test_a_long_report_is_capped(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, marker, tmp_path, monkeypatch)
    output = FAILING_TABLE + "".join(f"line {n}\n" for n in range(200))
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: result(1, output))
    assert hook.main() == 0
    lines = json.loads(capsys.readouterr().out)["reason"].splitlines()
    assert len(lines) == 60  # the cap, its last line counting what was left out
    assert lines[-1] == "... 144 more line(s) not shown"


@pytest.mark.parametrize(
    "stdout",
    [
        "",  # exit 1 without the table: the verify command itself failed
        CRASH,
        FAILING_TABLE + CRASH,
        FAILING_TABLE + "  + Exception Group " + CRASH,
    ],
)
def test_a_crash_is_not_reported_as_a_failing_gate(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdout: str,
) -> None:
    project(hook, marker, tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: result(1, stdout))
    assert hook.main() == 0
    assert capsys.readouterr().out == ""


def test_a_finding_that_quotes_a_traceback_is_still_reported(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, marker, tmp_path, monkeypatch)
    quoted = '23 | CRASH = "Traceback (most recent call last):"\n24 | import json\n'
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: result(1, FAILING_TABLE + quoted))
    assert hook.main() == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "block"


def fail_if_run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
    pytest.fail("the gates must not run")


def test_a_turn_that_edited_nothing_is_not_checked(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, marker, tmp_path, monkeypatch, edited=False)
    monkeypatch.setattr(subprocess, "run", fail_if_run)
    assert hook.main() == 0
    monkeypatch.setattr("sys.stdin", stdin(b"not json"))  # no session to find a marker for
    assert hook.main() == 0
    assert capsys.readouterr().out == ""


def test_a_stop_already_blocked_once_goes_through(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project(hook, marker, tmp_path, monkeypatch, stop_hook_active=True)
    monkeypatch.setattr(subprocess, "run", fail_if_run)
    assert hook.main() == 0
    assert not marker.exists()  # or the next stop would check a turn that edited nothing
    assert capsys.readouterr().out == ""


def test_without_the_verify_command_or_a_synced_environment_nothing_runs(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = project(hook, marker, tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", fail_if_run)
    monkeypatch.setattr(hook, "find_spec", lambda _: None)
    assert hook.main() == 0  # ruff is not installed: the environment is not synced
    script.unlink()
    marker.touch()
    monkeypatch.setattr("sys.stdin", stdin({"session_id": "s1"}))
    monkeypatch.setattr(hook, "find_spec", lambda _: object())
    assert hook.main() == 0  # no tools/verify.py in the project
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "error", [OSError("cannot start"), subprocess.TimeoutExpired(cmd="verify", timeout=60)]
)
def test_a_verify_command_that_cannot_run_does_not_block(
    hook: ModuleType,
    marker: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    project(hook, marker, tmp_path, monkeypatch)

    def run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert hook.main() == 0
    assert capsys.readouterr().out == ""


def test_the_script_runs_as_claude_code_launches_it(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"session_id": "s1", "stop_hook_active": True}),
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path), "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

"""The example project under `examples/shop/` works as its README says."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

EXAMPLE = Path(__file__).parents[1] / "examples" / "shop"


def build(project: Path) -> None:
    """Run the pipeline of the example, as its README says."""
    subprocess.run([sys.executable, "build.py"], cwd=project, check=True)


def set_vat(project: Path, old: str, new: str) -> None:
    """Change the rate in the pipeline of the example."""
    script = project / "build.py"
    text = script.read_text(encoding="utf-8")
    assert f"VAT = {old}\n" in text
    script.write_text(text.replace(f"VAT = {old}\n", f"VAT = {new}\n"), encoding="utf-8")


def blocks(language: str) -> list[str]:
    """Return the code blocks of the README in this language."""
    text = (EXAMPLE / "README.md").read_text(encoding="utf-8")
    return [part.split("```")[0] for part in text.split(f"```{language}\n")[1:]]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy the example without what an earlier run built, build it, and work in it."""
    copy = tmp_path / "shop"
    shutil.copytree(EXAMPLE, copy, ignore=shutil.ignore_patterns("exports", "__pycache__"))
    monkeypatch.chdir(copy)
    build(copy)
    return copy


@pytest.mark.usefixtures("project")
def test_committed_baselines_match(run: Any) -> None:
    assert run("verify") == (0, blocks("text")[0], "")


def test_a_change_drifts_until_it_is_accepted(project: Path, run: Any) -> None:
    set_vat(project, "0.20", "0.21")
    build(project)
    _, drift, rows = blocks("text")

    assert run("verify") == (1, drift, "")
    code, out, _ = run("diff", "revenue", "--show-values")
    assert code == 1
    # Arrow's `group_by` promises no order of the rows, so the README's order is one of several.
    assert sorted(out.splitlines()) == sorted(rows.splitlines())

    assert run("accept")[0] == 0
    assert run("verify")[0] == 0


def test_a_change_taken_back_matches(project: Path, run: Any) -> None:
    set_vat(project, "0.20", "0.21")
    build(project)
    assert run("verify")[0] == 1

    set_vat(project, "0.21", "0.20")
    build(project)
    assert run("verify")[0] == 0

"""Shared test configuration: Hypothesis profiles, the path, and the fixtures of the hook tests."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

# In importlib mode pytest leaves sys.path alone, and the test modules import from each other.
sys.path.append(str(Path(__file__).parent))

settings.register_profile("dev", max_examples=100)
settings.register_profile(
    "ci",
    max_examples=300,
    derandomize=True,
    deadline=None,
    database=None,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@pytest.fixture(scope="module")
def hook(request: pytest.FixtureRequest) -> Iterator[ModuleType]:
    """Load the Claude Code hook script the test module names in ``HOOK``."""
    path: Path = request.module.HOOK
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))  # the hook imports its sibling module, as when run
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(path.parent))


@pytest.fixture
def marker(
    hook: ModuleType, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Keep the hooks' edit marker out of the real temporary directory; return it for ``s1``."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path_factory.mktemp("temp")))
    marker: Path = hook.edit_marker({"session_id": "s1"})
    return marker

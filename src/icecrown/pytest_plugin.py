"""The pytest plugin: the `frostmourne` fixture, and the flags that record and list baselines.

pytest loads it by its entry point. What it does is in `_frostmourne`.
"""

from __future__ import annotations

from typing import Any

import pytest

from icecrown._frostmourne import Frostmourne, Run, summarise
from icecrown._messages import printable

__all__ = ["Frostmourne", "frostmourne"]

_RUN = pytest.StashKey[Run]()
_HANDOVER = "icecrown"  # the key of this plugin in what a worker of pytest-xdist hands over


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add the flags."""
    group = parser.getgroup("icecrown", "snapshots of tables (icecrown)")
    group.addoption(
        "--icecrown-accept",
        action="store_true",
        help="record the baseline of each snapshot that the run verifies, in place of any earlier",
    )
    group.addoption(
        "--icecrown-unused",
        action="store_true",
        help="list the baselines that no test of the run used",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Start the record of the run."""
    accepts = config.getoption("--icecrown-accept")
    config.stash[_RUN] = Run(config.rootpath / ".icecrown", accepts=accepts)


@pytest.fixture
def frostmourne(request: pytest.FixtureRequest) -> Frostmourne:
    """Verify tables against their baselines: `frostmourne.verify(table)`."""
    test = request.node
    # Not `test.nodeid`, to which pytest-xdist before 3.9 adds the group of the test.
    return Frostmourne(request.config.stash[_RUN], f"{test.parent.nodeid}::{test.name}")


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Hand the names over to the main process, in a worker of pytest-xdist."""
    output = getattr(session.config, "workeroutput", None)
    if output is not None:
        output[_HANDOVER] = session.config.stash[_RUN].handover()


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any) -> None:
    """Take over the names of a worker of pytest-xdist; one that crashed has none to give."""
    names = getattr(node, "workeroutput", {}).get(_HANDOVER)
    if names is not None:
        node.config.stash[_RUN].take_over(names)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """Write what was recorded, and the unused baselines if asked."""
    lines = summarise(config.stash[_RUN], unused=config.getoption("--icecrown-unused"))
    if lines:
        terminalreporter.section("icecrown")
        for line in lines:
            terminalreporter.write_line(printable(line))

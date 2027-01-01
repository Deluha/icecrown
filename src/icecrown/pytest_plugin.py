"""The pytest plugin: the `frostmourne` fixture, and the flags that record and list baselines.

pytest loads it by its entry point. What it does is in `_frostmourne`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from icecrown._frostmourne import Frostmourne, Run, summarise
from icecrown._messages import printable

if TYPE_CHECKING:
    from collections.abc import Generator

__all__ = ["Frostmourne", "frostmourne"]

_RUN = pytest.StashKey[Run]()
_HANDOVER = "icecrown_names"  # the attribute of a test report that holds what the test did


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


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Generator[None, Any, None]:
    """Attach what a test did to its report, in a worker of pytest-xdist, which sends that on."""
    report = (yield).get_result()
    if hasattr(item.config, "workerinput"):
        setattr(report, _HANDOVER, item.config.stash[_RUN].hand_over())


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Take over what the test of a worker did, in the main process."""
    # Only there has a report a node, and the one that stands for a crashed worker has no names.
    node, names = getattr(report, "node", None), getattr(report, _HANDOVER, None)
    if node is not None and names is not None:
        node.config.stash[_RUN].take_over(names)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """Write what was recorded, and the unused baselines if asked."""
    # A run that only collects uses no baseline, so its list would name them all.
    unused = config.getoption("--icecrown-unused") and not config.getoption("collectonly")
    lines = summarise(config.stash[_RUN], unused=unused)
    if lines:
        terminalreporter.section("icecrown")
        for line in lines:
            terminalreporter.write_line(printable(line))

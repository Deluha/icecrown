"""What the pytest plugin does: verify or record a table, name its snapshot and sum up the run."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from icecrown._config import load_config
from icecrown._errors import ConfigError, OptionError, SnapshotNameError
from icecrown._gate import VerifyResult, accept, freeze, verify
from icecrown._messages import bounded, counted, without_urls
from icecrown._store import baseline_path, check_name, frozen_path

if TYPE_CHECKING:
    import os
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    import pandas as pd
    import pyarrow as pa

    from icecrown._value_diff import Tolerance

_HANDED_OVER = ("used", "recorded", "uncopied")


@dataclass(slots=True)
class Run:
    """What the tests of one run did with the store.

    Attributes:
        store: The store folder.
        accepts: Whether the run records baselines.
        used: The names of the snapshots that a test verified or recorded, whatever came of it.
        recorded: The names whose baseline the run recorded.
        uncopied: Those of them with tolerances but without the frozen copy that these need.
        contested: Those of them that more than one worker of pytest-xdist recorded.
    """

    store: Path
    accepts: bool
    used: set[str] = field(default_factory=set)
    recorded: set[str] = field(default_factory=set)
    uncopied: set[str] = field(default_factory=set)
    contested: set[str] = field(default_factory=set)

    def handover(self) -> dict[str, set[str]]:
        """Return the names, in the plain types that pytest-xdist can send."""
        return {kind: getattr(self, kind) for kind in _HANDED_OVER}

    def take_over(self, names: Mapping[str, set[str]]) -> None:
        """Add the names that a worker handed over."""
        self.contested |= self.recorded & names["recorded"]
        for kind in _HANDED_OVER:
            getattr(self, kind).update(names[kind])


class Frostmourne:
    """What the `frostmourne` fixture gives a test, to verify its tables.

    Import the class only to annotate the argument of a test; the fixture makes the object.
    """

    def __init__(self, run: Run, test_id: str) -> None:
        """Serve one test of a run."""
        self._run = run
        self._test_id = test_id
        self._gave_default = False

    def verify(  # noqa: PLR0913  # the options of `verify` and `freeze`, by keyword
        self,
        table: pa.Table | pd.DataFrame | str | os.PathLike[str],
        name: str | None = None,
        *,
        key: str | Sequence[str] | None = None,
        tolerances: Mapping[str, Tolerance] | None = None,
        schema: pa.Schema | None = None,
        rounding: Mapping[str, int] | None = None,
        row_order: bool | None = None,
        column_order: bool | None = None,
        nan_is_null: bool | None = None,
        index: bool | None = None,
        column_fingerprints: bool | None = None,
        frozen_copy: bool | None = None,
        url_env: str | None = None,
    ) -> VerifyResult:
        """Fail the test unless a table matches the baseline of its snapshot.

        With `--icecrown-accept` the table becomes the baseline instead, unless the same run has
        already recorded one under this name. An option that is then left out is the recorded one,
        or the default of `icecrown.freeze` for a new baseline.

        Args:
            table: The table to verify, or a reference to it, as for `icecrown.freeze`.
            name: The name of the snapshot. None makes one from the id of the test, for one table
                of each test.
            key: As for `icecrown.verify`. Not used while a baseline is recorded.
            tolerances: As for `icecrown.verify`. Not used while a baseline is recorded.
            schema: As for `icecrown.verify`, as each option below.
            rounding: As for `icecrown.verify`.
            row_order: As for `icecrown.verify`.
            column_order: As for `icecrown.verify`.
            nan_is_null: As for `icecrown.verify`.
            index: As for `icecrown.verify`.
            column_fingerprints: As for `icecrown.accept`. Used only to record a baseline.
            frozen_copy: As for `icecrown.accept`. Used only to record a baseline.
            url_env: As for `icecrown.verify`.

        Returns:
            The result, which matches. For a baseline that was just recorded it has no findings.

        Raises:
            IcecrownError: As `icecrown.verify` does, or `icecrown.freeze` and `icecrown.accept`
                for a baseline that is recorded; also an `OptionError` for a second table without
                a name in one test.
        """
        __tracebackhide__ = True
        path = baseline_path(self._run.store, self._default_name() if name is None else name)
        name = path.stem  # plain text, also for a member of a string enumeration
        self._run.used.add(name)
        options: dict[str, Any] = {
            "schema": schema,
            "rounding": rounding,
            "row_order": row_order,
            "column_order": column_order,
            "nan_is_null": nan_is_null,
            "index": index,
            "url_env": url_env,
            "directory": self._run.store,
        }
        if self._run.accepts and name not in self._run.recorded:
            options |= {"column_fingerprints": column_fingerprints, "frozen_copy": frozen_copy}
            return self._record(table, name, options, has_tolerances=bool(tolerances))
        if not path.exists():
            pytest.fail(
                f'No baseline for snapshot "{name}": there is no file {path}. To record it, run '
                "pytest with --icecrown-accept, and commit the file."
            )
        result = verify(table, name, key=key, tolerances=tolerances, **options)
        if not result:
            pytest.fail(str(result))
        return result

    def _record(
        self,
        table: pa.Table | pd.DataFrame | str | os.PathLike[str],
        name: str,
        options: Mapping[str, Any],
        *,
        has_tolerances: bool,
    ) -> VerifyResult:
        __tracebackhide__ = True
        record = accept if baseline_path(self._run.store, name).exists() else freeze
        # `freeze` has no None for an option that is left out.
        given = {option: value for option, value in options.items() if value is not None}
        soul = record(table, name, **given)
        self._run.recorded.add(name)
        if has_tolerances and not frozen_path(self._run.store, name).exists():
            self._run.uncopied.add(name)
        return VerifyResult(matches=True, baseline=soul, actual=soul, findings=())

    def _default_name(self) -> str:
        __tracebackhide__ = True
        name = default_name(self._test_id)
        if self._gave_default:
            msg = (
                f'This test has already verified a table under its default name, "{name}". Name '
                'the others, such as frostmourne.verify(table, "orders").'
            )
            raise OptionError(msg)
        self._gave_default = True
        return name


def default_name(test_id: str) -> str:
    """Return the name of the snapshot of a test, which no other test id gives.

    Args:
        test_id: The id, such as `tests/test_orders.py::test_daily`.
    """
    path, _, test = test_id.partition("::")
    module = path.removesuffix(".py")
    plain = f"{module}.{test}".replace("::", ".").replace("/", ".")
    # Only an id of this form can be told from its name, so any other gets a hash. The hash follows
    # a "-", which the last part of a plain name, an identifier, cannot hold.
    if module != path and "." not in module and test.isidentifier() and _is_name(plain):
        return plain
    name = digest = hashlib.sha256(test_id.encode(errors="backslashreplace")).hexdigest()[:8]
    allowed = (letter if _is_name(f"a{letter}a") else "-" for letter in plain.lower())
    readable = "".join(allowed).strip("-_.")
    for end in range(1, len(readable) + 1):
        longer = f"{readable[:end]}-{digest}"
        if not _is_name(longer):  # too long, or the name of a device before the next dot
            break
        name = longer
    return name


def _is_name(text: str) -> bool:
    try:
        check_name(text)
    except SnapshotNameError:
        return False
    return True


def summarise(run: Run, *, unused: bool) -> list[str]:
    """Return the lines to show after a run: what it recorded, and the unused baselines if asked."""
    lines = []
    if run.recorded:
        count = counted(len(run.recorded), "baseline")
        lines.append(f"recorded {count} in {_folder(run)}. Commit the files:")
        lines += _listed(bounded(sorted(run.recorded)))
    if run.uncopied:
        lines.append(
            "warning: the tolerances of these snapshots will not be applied, because that needs a "
            "frozen copy. Give frozen_copy=True, and run pytest with --icecrown-accept again:"
        )
        lines += _listed(bounded(sorted(run.uncopied)))
    if run.contested:
        lines.append(
            "warning: more than one worker recorded these baselines, and the last one written is "
            "kept. Give each test a name of its own, or run the tests that share one in one worker:"
        )
        lines += _listed(bounded(sorted(run.contested)))
    return [*lines, *(_unused(run) if unused else [])]


def _unused(run: Run) -> list[str]:
    names = {path.stem for path in _folder(run).glob("*.json")} - run.used
    lines = []
    declaration = run.store.parent / "icecrown.toml"
    if declaration.exists():
        try:
            names -= {snapshot.name for snapshot in load_config(declaration).snapshots}
        except ConfigError as err:
            lines.append(
                "warning: the unused baselines include those that icecrown.toml declares, because "
                f"it cannot be read. {without_urls(str(err))}"
            )
    # All of them, because the list is there to delete files by.
    found = f"{len(names)} in {_folder(run)}:" if names else "none"
    return [*lines, f"unused baselines: {found}", *_listed(sorted(names))]


def _folder(run: Run) -> Path:
    """Return the folder of the baselines, which `_store` knows by the path of one of them."""
    return baseline_path(run.store, "any").parent


def _listed(names: Sequence[str]) -> list[str]:
    return [f"  {name}" for name in names]

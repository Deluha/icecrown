"""What the `icecrown` command does: its subcommands, where their report goes, the exit codes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from icecrown._config import load_config
from icecrown._errors import (
    BaselineNotFoundError,
    ConfigError,
    FrozenCopyError,
    IcecrownError,
    OptionError,
    SourceError,
    UnsupportedDataError,
)
from icecrown._findings import Severity
from icecrown._frozen import missing_copy
from icecrown._gate import (
    accept,
    describe_change,
    differing_options,
    freeze,
    has_column_fingerprints,
    verify,
)
from icecrown._messages import as_text, bounded, counted, fail, say, without_urls
from icecrown._reports import Report, as_console, as_json, as_markdown, report_of
from icecrown._row_diff import diff
from icecrown._schema_diff import diff_schema
from icecrown._sources import anchor_reference
from icecrown._store import baseline_path, frozen_path, read_baseline

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from icecrown._config import Config, Snapshot
    from icecrown._row_diff import TableDiff
    from icecrown._schema_diff import SchemaDiff
    from icecrown._soul import Soul

_ISSUES = "https://github.com/Deluha/icecrown/issues"


class ExitCode(IntEnum):
    """The exit codes, which the user guide lists."""

    MATCH = 0
    DRIFT = 1
    USAGE = 2  # also what argparse exits with
    NO_BASELINE = 3
    SOURCE = 4
    INTERNAL = 5
    INTERRUPTED = 130  # as a shell reports a program that Ctrl+C ended


# The first class that fits counts, so a subclass stands before its base.
_CODES: tuple[tuple[type[Exception], ExitCode], ...] = (
    (BaselineNotFoundError, ExitCode.NO_BASELINE),
    (SourceError, ExitCode.SOURCE),
    (UnsupportedDataError, ExitCode.SOURCE),
    (IcecrownError, ExitCode.USAGE),
    (OSError, ExitCode.USAGE),
)


@dataclass(frozen=True, slots=True)
class Outcome:
    """How a subcommand ended.

    Attributes:
        code: The exit code.
        reports: The report of each result, none for a subcommand that only says lines.
        lines: The lines that it says instead.
        errors: The message of each snapshot that ended in an error while the others went on.
    """

    code: ExitCode
    reports: tuple[Report, ...] = ()
    lines: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


FORMS: dict[str, Callable[[Sequence[Report], bool], str]] = {
    "console": lambda reports, values: as_console(reports, values=values),
    "markdown": lambda reports, values: as_markdown(reports, values=values),
    "json": lambda reports, values: as_json(reports, values=values),
}
"""The forms of a report, by the name that `--format` gives them."""


def deliver(outcome: Outcome, form: str, path: Path | None, *, values: bool, quiet: bool) -> None:
    """Write what a subcommand said to standard output, and its report to a file on request.

    The errors go to standard error, before all else and also when it is quiet.

    Args:
        outcome: How the subcommand ended.
        form: One of `FORMS`, for the file if there is one and else for standard output.
        path: The file, relative to the working directory, or None. With a file, standard output
            gets the console form.
        values: Whether the report shows keys and other cell values.
        quiet: Whether standard output gets nothing.

    Raises:
        OptionError: If the file cannot be written.
        OSError: If standard output cannot be written.
    """

    def lines(form: str) -> Sequence[str]:
        reports = outcome.reports
        return FORMS[form](reports, values).split("\n") if reports else outcome.lines

    for error in outcome.errors:
        fail(error)

    if not quiet:
        say(*lines(form if path is None else "console"))
    if path is not None:
        _write_report(path, as_text(lines(form)))


def _write_report(path: Path, text: str) -> None:
    problem = ""
    try:
        # In place, because a rename would replace a link or a device.
        with path.open("w", encoding="utf-8", newline="\n") as file:
            file.write(text)
    except OSError as err:
        problem = err.strerror or type(err).__name__
    if problem:
        # Outside the handler, because the error holds the path, which can be a URL with a password.
        msg = (
            f"The report cannot be written to {without_urls(str(path))} ({problem}). Free some "
            "space if the disk is full. Otherwise name a file that you may write, in a folder that "
            "exists, with --output. Then run the command again."
        )
        raise OptionError(msg)


def run_status(path: Path) -> Outcome:
    """Say which declared snapshots have a baseline, and which lack the frozen copy they need.

    Neither a source nor a baseline is read.

    Args:
        path: The path of the configuration file.

    Raises:
        ConfigError: If the file is not valid.
    """
    config = load_config(path)
    lines = []
    for snapshot in config.snapshots:
        state = "no baseline"
        if baseline_path(config.directory, snapshot.name).exists():
            state = "has a baseline"
            needs_copy = snapshot.frozen_copy or snapshot.tolerances
            if needs_copy and not frozen_path(config.directory, snapshot.name).exists():
                state += ", no frozen copy"
        lines.append(f"{snapshot.name}: {state}")
    return Outcome(ExitCode.MATCH, lines=tuple(lines) or (f"{path} declares no snapshots.",))


def run_gate(command: str, path: Path, name: str) -> Outcome:
    """Freeze, verify or accept a declared snapshot.

    Args:
        command: One of `GATE`.
        path: The path of the configuration file.
        name: The name of the snapshot.

    Raises:
        IcecrownError: As the function of the same name does; also a `ConfigError` if the file is
            not valid or does not declare the snapshot, and an `OptionError` if `verify` finds
            that the file and the baseline disagree.
    """
    return GATE[command](*_declared(path, name))


def run_diff(
    path: Path, before: str, after: str | None, rows: Mapping[str, Any] | None, *, strict: bool
) -> Outcome:
    """Compare a baseline with the source of its snapshot, or two references.

    Args:
        path: The path of the configuration file, which two references do not need.
        before: The name of a declared snapshot, or the first reference.
        after: The second reference, relative to the working directory like the first, or None to
            compare a snapshot.
        rows: The options of `diff` for two references; the file declares those of a snapshot. None
            compares the schemas alone.
        strict: Whether a warning counts as drift too.

    Raises:
        IcecrownError: As `diff` or `diff_schema` does, and for a snapshot also as `run_gate` does.
    """
    found: SchemaDiff | TableDiff
    if after is None:
        found = _diff_snapshot(path, before, schema_only=rows is None)
    elif rows is None:
        found = diff_schema(before, after)
    else:
        found = diff(before, after, **rows)
    warned = any(finding.severity is Severity.WARNING for finding in found.findings)
    code = ExitCode.MATCH if found and not (strict and warned) else ExitCode.DRIFT
    name = before if after is None else None
    return Outcome(code, reports=(report_of(found, name, passed=code is ExitCode.MATCH),))


def _diff_snapshot(path: Path, name: str, *, schema_only: bool) -> SchemaDiff | TableDiff:
    config, snapshot = _declared(path, name)
    baseline = _read_baseline(config, snapshot)
    _refuse_disagreement(snapshot, baseline)
    source = anchor_reference(snapshot.source, snapshot.folder)
    if schema_only:
        return diff_schema(baseline, source, url_env=snapshot.url_env)
    copy = frozen_path(config.directory, name)
    if not copy.exists():
        # `accept` replaces the baseline, so it only helps with the changes that come after it.
        columns = ", and which columns changed" if has_column_fingerprints(baseline) else ""
        msg = (
            f"{missing_copy(copy, name)} Without one, icecrown verify {name} tells only whether "
            f"the data matches{columns}. To compare the rows from the next change "
            f"on, declare frozen_copy = true in {path} and make the current data the baseline. "
            f"Run: icecrown accept {name}. To compare the rows of two files or tables without a "
            "baseline, run: icecrown diff BEFORE AFTER"
        )
        raise FrozenCopyError(msg)
    return diff(
        baseline,
        source,
        key=snapshot.key or None,
        tolerances=snapshot.tolerances,
        url_env=snapshot.url_env,
        directory=config.directory,
    )


def _declared(path: Path, name: str) -> tuple[Config, Snapshot]:
    """Return what a file declares, and the snapshot of that name in it."""
    config = load_config(path)
    for snapshot in config.snapshots:
        if snapshot.name == name:
            return config, snapshot
    declared = ", ".join(bounded([one.name for one in config.snapshots])) or "none"
    msg = (
        f'{path}: There is no snapshot "{name}". Correct the name, or declare the snapshot in the '
        f"file. The declared ones are: {declared}."
    )
    raise ConfigError(msg)


def explain(err: Exception) -> tuple[ExitCode, str]:
    """Return the exit code of an error, and the message to show for it."""
    code = next((code for kind, code in _CODES if isinstance(err, kind)), ExitCode.INTERNAL)
    if isinstance(err, IcecrownError):
        # A URL may have been given as the path of the file, or as a name or a key in it.
        return code, without_urls(str(err))
    if isinstance(err, OSError):
        # Every adapter wraps its own, so this comes from the store or from the output.
        place = "" if err.filename is None else f"{without_urls(str(err.filename))}: "
        return code, (
            f"{place}The system refused to read or write a file "
            f"({err.strerror or type(err).__name__}). The usual cause is a missing permission in "
            "the store folder, or a full disk. Correct that, and run the command again."
        )
    return code, (
        f"Unexpected internal error ({type(err).__name__}). Its text is left out, because it can "
        f"hold a value of the data. Report it, with the command and the versions of Icecrown, "
        f"Python and pyarrow: {_ISSUES}"
    )


def _freeze(config: Config, snapshot: Snapshot) -> Outcome:
    soul = _record(freeze, config, snapshot)
    lines = (f"{soul.name}: frozen. {_size(soul)}.", *_stored(config, snapshot))
    return Outcome(ExitCode.MATCH, lines=lines)


def _accept(config: Config, snapshot: Snapshot) -> Outcome:
    before = _read_baseline(config, snapshot)
    soul = _record(accept, config, snapshot)
    report = describe_change(before, soul, f"{soul.name}: accepted. {_size(soul)}.")
    lines = [*report.split("\n"), *_stored(config, snapshot)]
    if soul != before:
        # Under other options, another fingerprint does not mean other data.
        moved = (
            soul.options == before.options
            and soul.content_fingerprint != before.content_fingerprint
        )
        changed = "the data" if moved else "it"
        lines.append(f"  Commit the baseline file, and say in the message why {changed} changed.")
    return Outcome(ExitCode.MATCH, lines=tuple(lines))


def _record(function: Callable[..., Soul], config: Config, snapshot: Snapshot) -> Soul:
    return function(
        anchor_reference(snapshot.source, snapshot.folder),
        snapshot.name,
        **_capture_options(snapshot),
        column_fingerprints=snapshot.column_fingerprints,
        frozen_copy=snapshot.frozen_copy,
        url_env=snapshot.url_env,
        directory=config.directory,
    )


def _size(soul: Soul) -> str:
    return f"{counted(soul.row_count, 'row')}, {counted(len(soul.columns), 'column')}"


def _stored(config: Config, snapshot: Snapshot) -> list[str]:
    """Return the lines on where the baseline and its copy are, or that `verify` will miss one."""
    lines = [f"  baseline: {baseline_path(config.directory, snapshot.name)}"]
    if snapshot.frozen_copy:
        lines.append(f"  frozen copy: {frozen_path(config.directory, snapshot.name)}")
    if snapshot.tolerances and not snapshot.frozen_copy:
        lines.append(
            "  warning: the declared tolerances will not be applied, because icecrown verify needs "
            "a frozen copy for that. Declare frozen_copy = true in the file, and run: icecrown "
            f"accept {snapshot.name}"
        )
    return lines


def _verify(config: Config, snapshot: Snapshot) -> Outcome:
    _refuse_disagreement(snapshot, _read_baseline(config, snapshot))
    result = verify(
        anchor_reference(snapshot.source, snapshot.folder),
        snapshot.name,
        # A key alone is for `icecrown diff`, and `verify` refuses one without tolerances.
        key=snapshot.key if snapshot.tolerances else None,
        tolerances=snapshot.tolerances,
        **_capture_options(snapshot),
        url_env=snapshot.url_env,
        directory=config.directory,
    )
    code = ExitCode.MATCH if result else ExitCode.DRIFT
    report = report_of(result, snapshot.name, passed=code is ExitCode.MATCH)
    return Outcome(code, reports=(report,))


GATE: dict[str, Callable[[Config, Snapshot], Outcome]] = {
    "freeze": _freeze,
    "verify": _verify,
    "accept": _accept,
}
"""The subcommands that take the name of a snapshot."""


def _capture_options(snapshot: Snapshot) -> dict[str, Any]:
    """Return every capture option, so that one the file leaves out has its default."""
    names = ("schema", "rounding", "row_order", "column_order", "nan_is_null")
    return {name: getattr(snapshot, name) for name in names}


def _read_baseline(config: Config, snapshot: Snapshot) -> Soul:
    """Return the baseline, or say which command makes one."""
    try:
        return read_baseline(config.directory, snapshot.name)
    except BaselineNotFoundError as err:
        msg = f"{err} Run: icecrown freeze {snapshot.name}"
        raise BaselineNotFoundError(msg) from err


def _refuse_disagreement(snapshot: Snapshot, baseline: Soul) -> None:
    """Refuse a declaration that is not the one that the baseline was recorded with.

    A frozen copy is not compared: a clone has none, and a switch of branches leaves one behind.
    """
    given = _capture_options(snapshot)
    given["schema"] = dict(zip(snapshot.schema.names, snapshot.schema.types, strict=True))
    differing = differing_options(replace(baseline.options, **given), baseline.options)
    # Without columns, the baseline does not say.
    recorded = has_column_fingerprints(baseline)
    if baseline.columns and recorded != snapshot.column_fingerprints:
        differing.append("column_fingerprints")
    if differing:
        msg = (
            f'The declaration of snapshot "{snapshot.name}" disagrees with its baseline on: '
            f"{', '.join(differing)}. An option that the file leaves out has its default. Correct "
            f"the file, or record the new declaration. Run: icecrown accept {snapshot.name}"
        )
        raise OptionError(msg)

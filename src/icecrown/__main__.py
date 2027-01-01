"""The `icecrown` command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from icecrown import __version__
from icecrown._arguments import (
    ByColumn,
    absolute_tolerance,
    misplaced,
    places,
    relative_tolerance,
    row_options,
)
from icecrown._command import (
    FORMS,
    GATE,
    ExitCode,
    deliver,
    explain,
    run_diff,
    run_gate,
    run_status,
)
from icecrown._messages import banner, fail, printable, show, without_urls
from icecrown._suite import run_suite

if TYPE_CHECKING:
    from collections.abc import Sequence

_HELP = {
    "freeze": "record the baseline of a snapshot that has none",
    "verify": "compare the data of a snapshot with its baseline",
    "accept": "replace the baseline of a snapshot with its current data",
    "diff": "compare the rows of a snapshot with its frozen copy, or those of two references",
    "status": "list the declared snapshots, and whether each has a baseline",
}
_CONFIG = Path("icecrown.toml")


class _Parser(argparse.ArgumentParser):
    """A parser whose messages follow the rules of ours."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        # From Python 3.14 on, argparse adds colour, and `FORCE_COLOR` puts it into a log as well.
        self.color = False

    def error(self, message: str) -> NoReturn:
        """Exit with a usage error that shows no URL and no control character."""
        super().error(printable(without_urls(message)))

    def _print_message(self, message: str, file: object = None) -> None:
        """Write the help, the version or a usage error, where argparse ignores a failure."""
        show(message, file)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code.

    Args:
        argv: The arguments, or None for those of the process.
    """
    try:
        args = _parse(argv)
        # A program may read the other forms.
        if not args.quiet and (args.format == "console" or args.output is not None):
            banner(__version__)
        if args.command == "status":
            outcome = run_status(args.config)
        elif args.command == "diff":
            rows = row_options(args)
            outcome = run_diff(args.config, args.before, args.after, rows, strict=args.strict)
        elif args.name is None:  # an empty one, as of an unset variable, is a name
            outcome = run_suite(args.command, args.config)
        else:
            outcome = run_gate(args.command, args.config, args.name)
        deliver(outcome, args.format, args.output, values=args.show_values, quiet=args.quiet)
    except KeyboardInterrupt:
        return ExitCode.INTERRUPTED
    except Exception as err:  # noqa: BLE001  # Python would exit with 1, which means drift
        code, message = explain(err)
        fail(message)
        return code
    return outcome.code


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "diff":
        # The default is this very object, so any other one was given, also one with the same path.
        problem = misplaced(args, config_given=args.config is not _CONFIG)
        if problem:
            parser.error(problem)
    return args


def _parser() -> argparse.ArgumentParser:
    # Without abbreviations, which would make every prefix of a flag public.
    parser = _Parser(
        prog="icecrown", description="Snapshot testing for tabular data.", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"icecrown {__version__}")
    # For the commands without a report, which do not have these flags.
    parser.set_defaults(format="console", output=None, show_values=False)
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for name, text in _HELP.items():
        command = commands.add_parser(name, help=text, description=text, allow_abbrev=False)
        if name in GATE:
            command.add_argument(
                "name",
                nargs="?",
                metavar="NAME",
                help="a snapshot that the file declares; without it, every one of them",
            )
        if name == "diff":
            _add_diff_arguments(command)
            _add_row_arguments(command)
        if name in {"verify", "diff"}:
            _add_report_arguments(command)
        command.add_argument(
            "--config",
            type=Path,
            default=_CONFIG,
            metavar="PATH",
            help="the file that declares the snapshots (default: %(default)s)",
        )
        command.add_argument("-q", "--quiet", action="store_true", help="print only errors")
    return parser


def _add_diff_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "before",
        metavar="NAME|BEFORE",
        help="a snapshot that the file declares, or the reference to compare with",
    )
    command.add_argument(
        "after",
        nargs="?",
        metavar="AFTER",
        help="the reference that may have changed; without it, the source of the snapshot",
    )
    command.add_argument("--schema", action="store_true", help="compare the schemas alone")
    command.add_argument("--strict", action="store_true", help="exit with 1 on a warning too")


def _add_row_arguments(command: argparse.ArgumentParser) -> None:
    rows = command.add_argument_group(
        "rows of two references",
        "For a snapshot, the file declares these. All but --nan-is-value can be repeated.",
    )
    rows.add_argument(
        "--key",
        action="append",
        metavar="COLUMN",
        help="a column that identifies a row, alone or with the others given",
    )
    for flag, read, value, text in (
        ("--absolute-tolerance", absolute_tolerance, "NUMBER", "how far a value may move"),
        ("--relative-tolerance", relative_tolerance, "NUMBER", "the same, as a part of the value"),
        ("--rounding", places, "PLACES", "the decimal places to round a float column to"),
    ):
        rows.add_argument(flag, action=ByColumn, type=read, metavar=f"COLUMN={value}", help=text)
    rows.add_argument("--nan-is-value", action="store_true", help="tell a NaN from a null")


def _add_report_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--format",
        choices=tuple(FORMS),
        default="console",
        help="the form of the report (default: %(default)s)",
    )
    command.add_argument(
        "--output",
        type=Path,
        metavar="PATH",
        help="write the report to a file, and the console report to the terminal",
    )
    command.add_argument(
        "--show-values", action="store_true", help="show keys and cell values in the report"
    )


if __name__ == "__main__":
    sys.exit(main())

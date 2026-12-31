"""The `icecrown` command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from icecrown import __version__
from icecrown._command import GATE, ExitCode, explain, run_diff, run_gate, run_status
from icecrown._messages import banner, fail, printable, say, show, without_urls

if TYPE_CHECKING:
    from collections.abc import Sequence

_HELP = {
    "freeze": "record the baseline of a snapshot that has none",
    "verify": "compare the data of a snapshot with its baseline",
    "accept": "replace the baseline of a snapshot with its current data",
    "diff": "compare the schema of a snapshot with its baseline, or those of two references",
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
        if not args.quiet:
            banner(__version__)
        if args.command == "status":
            outcome = run_status(args.config)
        elif args.command == "diff":
            outcome = run_diff(args.config, args.before, args.after, strict=args.strict)
        else:
            outcome = run_gate(args.command, args.config, args.name)
        if not args.quiet:
            say(*outcome.lines)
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
    # The default is this very object, so any other one was given, also one with the same path.
    if args.command == "diff" and args.after is not None and args.config is not _CONFIG:
        parser.error("--config goes with the name of a snapshot, not with two references")
    return args


def _parser() -> argparse.ArgumentParser:
    # Without abbreviations, which would make every prefix of a flag public.
    parser = _Parser(
        prog="icecrown", description="Snapshot testing for tabular data.", allow_abbrev=False
    )
    parser.add_argument("--version", action="version", version=f"icecrown {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for name, text in _HELP.items():
        command = commands.add_parser(name, help=text, description=text, allow_abbrev=False)
        if name in GATE:
            command.add_argument("name", metavar="NAME", help="a snapshot that the file declares")
        if name == "diff":
            _add_diff_arguments(command)
        command.add_argument(
            "--config",
            type=Path,
            default=_CONFIG,
            metavar="PATH",
            help="the file that declares the snapshots (default: %(default)s)",
        )
        command.add_argument("-q", "--quiet", action="store_true", help="write only errors")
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
    command.add_argument(
        "--schema", action="store_true", required=True, help="compare the schemas (required)"
    )
    command.add_argument("--strict", action="store_true", help="exit with 1 on a warning too")


if __name__ == "__main__":
    sys.exit(main())

"""Console messages: the one place that writes to the terminal, and how a text gets safe for it."""

from __future__ import annotations

import errno
import os
import re
import sys
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

MOST_ITEMS = 10
_LONGEST_ITEM = 300  # more than a note about a column with a name of a usual length
# A path keeps one slash of a URL, or has a backslash on Windows, where a drive is one letter. A
# password can hold a space, so all up to the last "@" goes too. The start is that of a word,
# because a search from every character would take minutes in a long name.
_URL = re.compile(r"(?<!\S)\S*(?:://|[\w+.-]{2}:[/\\])(?:.*@)?\S*", re.DOTALL)


def say(*lines: str) -> None:
    """Write lines to standard output, each with its unprintable characters escaped.

    Raises:
        OSError: If the output cannot be written, apart from a closed pipe.
    """
    _write_output(as_text(lines))


def fail(message: str) -> None:
    """Write an error to standard error, as one line."""
    _write_error(f"icecrown: error: {printable(message)}\n")


def show(text: str, stream: object) -> None:
    """Write a text of argparse as it is, to the one of the two streams that argparse chose.

    Raises:
        OSError: As for `say`, if the stream is standard output.
    """
    if stream is sys.stderr:
        _write_error(text)
    else:
        _write_output(text)


def banner(version: str) -> None:
    """Write the banner, on an interactive terminal that does not ask for plain output."""
    if sys.stdout is not None and sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        say(f"Project Icecrown {version} - Gunship Battle")


def as_text(lines: Iterable[str]) -> str:
    """Return lines as one text, each ended and with its unprintable characters escaped."""
    return "".join(f"{printable(line)}\n" for line in lines)


def printable(line: str) -> str:
    """Return a line with its unprintable characters escaped, line breaks included."""
    return "".join(
        character if character.isprintable() else character.encode("unicode_escape").decode()
        for character in line
    )


def without_urls(text: str) -> str:
    """Return a text that quotes what a user gave, without a URL, which can hold a password."""
    return _URL.sub("(a URL, not shown)", text)


def counted(count: int, noun: str) -> str:
    """Return a number with its noun, such as `1 row` or `2 rows`."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def shortened(item: str) -> str:
    """Return a text without its middle if it has more than 300 characters."""
    if len(item) <= _LONGEST_ITEM:
        return item
    # From the middle, because what a note says of a column follows the name.
    half = (_LONGEST_ITEM - len("[...]")) // 2
    return f"{item[:half]}[...]{item[-half:]}"


def bounded(items: Sequence[str], form: Callable[[str], str] = shortened) -> list[str]:
    """Return the first items, each in a form of a bounded length, and a count of the rest."""
    return [*map(form, items[:MOST_ITEMS]), *beyond(len(items))]


def beyond(count: int) -> list[str]:
    """Return the last item of a list of so many, which counts those that it does not name."""
    return [f"and {count - MOST_ITEMS} more"] if count > MOST_ITEMS else []


def _write_output(text: str) -> None:
    try:
        _write(text, sys.stdout)
    except OSError as err:
        # When the reader, such as `head`, has gone, the exit code still counts. Windows reports a
        # closed pipe as an invalid argument.
        if not isinstance(err, BrokenPipeError) and err.errno != errno.EINVAL:
            raise


def _write_error(text: str) -> None:
    # Without a place to report to, the exit code has to do.
    with suppress(OSError):
        _write(text, sys.stderr)


def _write(text: str, stream: TextIO | None) -> None:
    if stream is None:  # as it is when the shell closed it with `>&-`
        return
    # In characters that the encoding of the stream, such as cp1252 in a pipe, can hold.
    encoding = stream.encoding or "utf-8"
    try:
        stream.write(text.encode(encoding, "backslashreplace").decode(encoding))
        stream.flush()
    except OSError:
        # What the stream still holds would fail again at exit, and Python would then exit with a
        # code of its own, so it goes nowhere instead.
        with Path(os.devnull).open("wb") as sink:
            os.dup2(sink.fileno(), stream.fileno())
        raise

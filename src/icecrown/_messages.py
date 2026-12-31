"""Console messages: the one place that writes to the terminal, and how a text gets safe for it."""

from __future__ import annotations

import errno
import os
import re
import sys
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_MOST_ITEMS = 10
_URL = re.compile(r"\S*://\S*")


def say(*lines: str) -> None:
    """Write lines to standard output, each with its unprintable characters escaped.

    Raises:
        OSError: If the output cannot be written, apart from a closed pipe.
    """
    stream = sys.stdout
    if stream is not None:  # as it is when the shell closed it with `>&-`
        with _closed_pipe_ignored(stream):
            for line in lines:
                print(_encodable(printable(line), stream), file=stream)
            stream.flush()


def flush() -> None:
    """Write out what standard output still holds, which could fail with a traceback at exit.

    Raises:
        OSError: As for `say`.
    """
    if sys.stdout is not None:
        with _closed_pipe_ignored(sys.stdout):
            sys.stdout.flush()


def fail(message: str) -> None:
    """Write an error to standard error, as one line."""
    stream = sys.stderr
    if stream is not None:
        # Without a place to report to, the exit code has to do.
        with suppress(OSError):
            print(_encodable(f"icecrown: error: {printable(message)}", stream), file=stream)


def banner(version: str) -> None:
    """Write the banner, on an interactive terminal that does not ask for plain output."""
    if sys.stdout is not None and sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        say(f"Project Icecrown {version} - Gunship Battle")


def printable(line: str) -> str:
    """Return a line with its unprintable characters escaped, line breaks included."""
    return "".join(
        character if character.isprintable() else character.encode("unicode_escape").decode()
        for character in line
    )


def without_urls(text: str) -> str:
    """Return a text that quotes an argument, without a URL, which can hold a password."""
    return _URL.sub("(a URL, not shown)", text)


def counted(count: int, noun: str) -> str:
    """Return a number with its noun, such as `1 row` or `2 rows`."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def bounded(items: Sequence[str]) -> list[str]:
    """Return the first items, and how many there are beyond them."""
    beyond = len(items) - _MOST_ITEMS
    return [*items[:_MOST_ITEMS], *([f"and {beyond} more"] if beyond > 0 else [])]


def _encodable(line: str, stream: TextIO) -> str:
    """Return a line that the encoding of a stream, such as cp1252 in a pipe, can hold."""
    encoding = stream.encoding or "utf-8"
    return line.encode(encoding, "backslashreplace").decode(encoding)


@contextmanager
def _closed_pipe_ignored(stream: TextIO) -> Iterator[None]:
    """Go on when the reader of a stream, such as `head`, has gone: the exit code still counts."""
    try:
        yield
    except OSError as err:
        # What the stream still holds would fail again at exit, so it goes nowhere instead.
        with Path(os.devnull).open("wb") as sink:
            os.dup2(sink.fileno(), stream.fileno())
        # Windows reports a closed pipe as an invalid argument.
        if not isinstance(err, BrokenPipeError) and err.errno != errno.EINVAL:
            raise

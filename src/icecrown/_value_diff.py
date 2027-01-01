"""The value diff: which cells of a column changed between matched rows, and by how much.

A cell changed when neither its canonical bytes nor its tolerance call the two values equal. The
row diff matches the rows and hands over one column at a time, so nothing here knows of keys that do
not match, or reads a source.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, Decimal, localcontext
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.compute as pc

from icecrown._canon import encode, settle
from icecrown._errors import OptionError
from icecrown._messages import MOST_ITEMS, beyond, counted, shortened
from icecrown._types import LogicalType, logical_type, nan_to_null

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from icecrown._soul import CaptureOptions, Column

# The canonical bytes of a batch are held twice, so it has as many rows as one that is hashed.
_BATCH_ROWS = 65_536
_MOST_MOVES = 10

# Exact for the sums and products below, whatever the scales; it takes only the memory that a result
# needs. A limit too large for any exponent is an infinity, which every move is within.
_EXACT = Context(prec=MAX_PREC, Emax=MAX_EMAX, Emin=MIN_EMIN, traps=[])

_TIMESTAMPS = (LogicalType.TIMESTAMP, LogicalType.TIMESTAMP_AWARE)
_COMPARED_EXACTLY = (LogicalType.INTEGER, LogicalType.DECIMAL, *_TIMESTAMPS)
# A column without any value may have a tolerance, so that a declared one survives an empty day.
_TOLERANT = {kind.value for kind in (LogicalType.FLOAT, LogicalType.NULL, *_COMPARED_EXACTLY)}

# The decimal places of a second that a timestamp of each unit counts.
_PLACES = {"s": 0, "ms": 3, "us": 6, "ns": 9}


@dataclass(frozen=True, slots=True, kw_only=True)
class Tolerance:
    """How far a value may move before `diff` and `verify` call it changed.

    A value passes when it is within the absolute or the relative tolerance. A null, a NaN and an
    infinity never pass.

    Attributes:
        absolute: The largest difference that passes, for a timestamp in seconds.
        relative: The largest difference that passes as a part of the value before, such as 0.01 for
            1 %. Not for a timestamp.

    Raises:
        OptionError: If a tolerance is not an `int`, a `float` or a `Decimal`, is negative, or is
            not finite.
    """

    absolute: int | float | Decimal = 0
    relative: int | float | Decimal = 0

    def __post_init__(self) -> None:
        """Check both tolerances."""
        for option in ("absolute", "relative"):
            given = getattr(self, option)
            if isinstance(given, bool) or not isinstance(given, (int, float, Decimal)):
                problem = f"is a {type(given).__name__}, which is not a number"
            elif not _exact(given).is_finite():
                problem = "is not finite"
            elif given < 0:
                problem = "is negative"
            else:
                continue
            msg = (
                f"The {option} tolerance {problem}. Give an int, a float or a Decimal from 0 on, "
                "such as 0.01."
            )
            raise OptionError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class Move:
    """One value that changed. Its `repr` holds neither the key nor the values.

    Attributes:
        key: The value of each key column of the row.
        before: The value of the first table.
        after: The value of the second table.
        size: The distance between the two numbers, for timestamps in seconds; infinite when one of
            them is, or when a float cannot hold it. None for any other type, and when one of them
            is a null or a NaN.
    """

    key: tuple[pa.Scalar, ...] = field(repr=False)
    before: pa.Scalar = field(repr=False)
    after: pa.Scalar = field(repr=False)
    size: float | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ColumnChange:
    """What changed in one column. Its `repr` holds no value.

    Attributes:
        column: The name of the column.
        count: The number of rows in which it changed.
        moves: At most ten of these changes, the largest first, and those of one size or of none in
            the order of the first table.
    """

    column: str
    count: int
    moves: tuple[Move, ...] = field(repr=False)


def describe(
    changes: Sequence[ColumnChange], under: Callable[[ColumnChange], Sequence[str]] | None = None
) -> list[str]:
    """Return a line for each of the ten columns that changed most, and a count of the rest.

    Args:
        changes: What changed in each column.
        under: Returns the lines that follow that of a column, or None for none.
    """
    lines = []
    for change in most_changed(changes):
        size = largest_move(change)
        moved = f", largest move {size}" if size else ""
        line = f"changed {change.column}: {counted(change.count, 'row')}{moved}"
        lines += [f"  {shortened(line)}", *(under(change) if under else ())]
    return [*lines, *(f"  {line}" for line in beyond(len(changes)))]


def most_changed(changes: Sequence[ColumnChange]) -> list[ColumnChange]:
    """Return the ten columns that changed most, the first of them first."""
    return sorted(changes, key=lambda change: -change.count)[:MOST_ITEMS]


def largest_move(change: ColumnChange) -> str:
    """Return the size of the largest move in words, empty when it has none."""
    size = change.moves[0].size
    if size is None:
        return ""
    unit = unit_of(change)
    return f"{size:.6g} {unit}" if unit else f"{size:.6g}"


def unit_of(change: ColumnChange) -> str | None:
    """Return the unit of the sizes of the moves, or None if they have that of the column."""
    return "s" if pa.types.is_timestamp(change.moves[0].before.type) else None


def compare_column(
    name: str,
    keys: pa.Table,
    sides: tuple[pa.ChunkedArray, pa.ChunkedArray],
    options: CaptureOptions,
    tolerance: Tolerance | None,
) -> tuple[ColumnChange, pa.ChunkedArray]:
    """Compare the values of one column in matched rows.

    Args:
        name: The name of the column.
        keys: The key columns of these rows, for the moves.
        sides: The values of the first and of the second table, of the same logical type.
        options: The capture options, which say what is rounded and whether a NaN is missing.
        tolerance: How far a value may move, or None for not at all.

    Returns:
        What changed, and for each row whether its value did.
    """
    before, after = sides
    changed = []
    count = 0
    largest: list[tuple[int, float | None]] = []
    for start in range(0, len(before), _BATCH_ROWS):
        old, new = (side.slice(start, _BATCH_ROWS).combine_chunks() for side in sides)
        old_cells, new_cells = (_cells(name, side, options) for side in (old, new))
        apart = pc.not_equal(old_cells, new_cells)
        sizes, passes = _moves(name, old.filter(apart), new.filter(apart), tolerance)
        beyond = pc.invert(passes)
        differs = pc.replace_with_mask(apart, apart, beyond)
        rows = pc.add(pc.indices_nonzero(differs), start)
        sizes = sizes.filter(beyond)
        # Stable, so that moves of one size stay in the order of the rows.
        first = pc.array_sort_indices(sizes, order="descending")[:_MOST_MOVES]
        largest += zip(rows.take(first).to_pylist(), sizes.take(first).to_pylist(), strict=True)
        largest = sorted(largest, key=_largest_first)[:_MOST_MOVES]
        count += len(rows)
        changed.append(differs)
    moves = tuple(
        Move(
            key=tuple(column[row] for column in keys.columns),
            before=before[row],
            after=after[row],
            size=size,
        )
        for row, size in largest
    )
    return ColumnChange(column=name, count=count, moves=moves), pa.chunked_array(
        changed, pa.bool_()
    )


def _largest_first(found: tuple[int, float | None]) -> float:
    size = found[1]
    return 1.0 if size is None else -size


def _cells(name: str, values: pa.Array, options: CaptureOptions) -> pa.Array:
    """Return the canonical bytes of values, which are what the fingerprint tells apart."""
    settled = settle(values, places=options.rounding.get(name), nan_is_null=options.nan_is_null)
    return encode(name, settled)


def _moves(
    name: str, before: pa.Array, after: pa.Array, tolerance: Tolerance | None
) -> tuple[pa.Array, pa.Array]:
    """Return how far each value moved, null when that is no number, and whether it may."""
    limits = tolerance or Tolerance()
    kind = logical_type(name, before.type)
    if kind is LogicalType.FLOAT:
        return _float_moves(before, after, limits)
    if kind in _COMPARED_EXACTLY:
        return _exact_moves(_numbers(before), _numbers(after), limits)
    return pa.nulls(len(before), pa.float64()), pa.array([False] * len(before), pa.bool_())


def _float_moves(before: pa.Array, after: pa.Array, limits: Tolerance) -> tuple[pa.Array, pa.Array]:
    # As they arrived: rounding decides whether two values match, not how far apart they are.
    old, new = before.cast(pa.float64()), after.cast(pa.float64())
    sizes = nan_to_null(pc.abs(pc.subtract(new, old)))
    # By way of a Decimal, because a large integer has no float.
    absolute, relative = float(_exact(limits.absolute)), float(_exact(limits.relative))
    near = pc.or_(
        pc.less_equal(sizes, absolute),
        pc.less_equal(sizes, pc.multiply(pc.abs(old), relative)),
    )
    # The move from or to an infinity is infinite, and so is the relative limit of an infinity. A
    # move too large for a float is treated alike: it never passes, so no change is hidden.
    return sizes, pc.and_(near, pc.is_finite(sizes)).fill_null(fill_value=False)


def _exact_moves(
    before: Sequence[Decimal | None],
    after: Sequence[Decimal | None],
    limits: Tolerance,
) -> tuple[pa.Array, pa.Array]:
    absolute, relative = _exact(limits.absolute), _exact(limits.relative)
    sizes: list[float | None] = []
    passes = []
    with localcontext(_EXACT):
        for old, new in zip(before, after, strict=True):
            if old is None or new is None:
                sizes.append(None)
                passes.append(False)
            else:
                move = abs(new - old)
                sizes.append(float(move))
                passes.append(move <= absolute or move <= relative * abs(old))
    return pa.array(sizes, pa.float64()), pa.array(passes, pa.bool_())


def _numbers(values: pa.Array) -> list[Decimal | None]:
    """Return exact numbers, those of a timestamp in seconds, whatever its unit."""
    if pa.types.is_integer(values.type):
        values = values.cast(pa.decimal128(20, 0))
    if pa.types.is_timestamp(values.type):
        # The count itself, seen with the decimal places of its unit.
        count = values.cast(pa.int64()).cast(pa.decimal128(19, 0))
        values = count.view(pa.decimal128(19, _PLACES[values.type.unit]))
    numbers: list[Decimal | None] = values.to_pylist()
    return numbers


def _exact(number: float | Decimal) -> Decimal:
    """Return the number that a user wrote: 0.1 is a tenth, and not the float next to it."""
    return Decimal(str(number)) if isinstance(number, float) else Decimal(number)


# --- The option ---------------------------------------------------------------------------------


def declared_tolerances(tolerances: object, key: Collection[str]) -> dict[str, Tolerance]:
    """Return the tolerances by column, checked as far as they can be without the columns.

    Raises:
        OptionError: If they are not a mapping of tolerances, one is for a key column, or there is
            no key.
    """
    if tolerances is None:
        return {}
    example = 'such as {"amount": icecrown.Tolerance(absolute=0.01)}'
    if not isinstance(tolerances, Mapping):
        msg = (
            f"The option tolerances is a {type(tolerances).__name__}, which is not a mapping of "
            f"column names. Give the tolerance of each column, {example}."
        )
        raise OptionError(msg)
    for name, tolerance in tolerances.items():
        if not isinstance(tolerance, Tolerance):
            msg = (
                f"The tolerance of the column {name!r} is a {type(tolerance).__name__}, which is "
                f"not a Tolerance. Give one, {example}."
            )
            raise OptionError(msg)
        if name in key:
            msg = (
                f"The option tolerances names the key column {name!r}, and rows are matched by "
                "equal keys. Leave the column out of the tolerances, or out of the key."
            )
            raise OptionError(msg)
    if tolerances and not key:
        msg = (
            "The option tolerances is given without a key, and only a key says which values belong "
            "together. Give the option key as well, or leave the tolerances out."
        )
        raise OptionError(msg)
    return dict(tolerances)


def require_tolerant(name: str, tolerance: Tolerance, columns: Sequence[Column]) -> None:
    """Refuse a tolerance that a column cannot have on any side.

    A column that is a number on one side only is a finding, whatever its tolerance.

    Args:
        name: The name of the column.
        tolerance: Its tolerance.
        columns: The column on each side that has it.

    Raises:
        OptionError: If no side has numbers or timestamps, or if the tolerance is relative and
            each side has timestamps.
    """
    kinds = [column.type for column in columns]
    if _TOLERANT.isdisjoint(kinds):
        msg = (
            f"The option tolerances names the column {name!r}, which is hashed as {kinds[0]}, and "
            "only an integer, a float, a decimal or a timestamp can have a tolerance. Leave the "
            "column out, or declare it as one of these in the schema."
        )
        raise OptionError(msg)
    if tolerance.relative and {kind.value for kind in _TIMESTAMPS}.issuperset(kinds):
        msg = (
            f"The option tolerances gives the column {name!r} a relative tolerance, and a "
            "timestamp has no size to relate a move to. Give an absolute one, in seconds."
        )
        raise OptionError(msg)

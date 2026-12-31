"""The CSV source: a file read as text, and the declared columns parsed from it or left alone."""

from __future__ import annotations

import csv
import datetime as dt
import io
import itertools
import re
import subprocess
import sys
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.csv
import pyarrow.parquet as pq
import pytest
from hypothesis import given
from hypothesis import strategies as st

from icecrown import DeclaredSchemaError, OptionError, SourceError, freeze, verify
from icecrown._sources import Request, _csv, read_table

if TYPE_CHECKING:
    from pathlib import Path

HIDDEN = "hidden"


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "orders.csv"


def read(path: Path, content: str | bytes, **schema: pa.DataType) -> pa.Table:
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    request = Request(schema=schema or None, row_order=False, url_env=None)
    return read_table(path, index=None, request=request)


def parse(path: Path, text: str, arrow: pa.DataType) -> pa.ChunkedArray:
    """Return the column of one field, beside another so that the field may be empty."""
    return read(path, f"x,y\n{text},\n", x=arrow).column("x")


def refusal(path: Path, content: str | bytes) -> str:
    with pytest.raises(SourceError) as caught:
        read(path, content)
    message = str(caught.value)
    assert str(path) in message
    assert HIDDEN not in message
    # A traceback would show the message of pyarrow, which can quote the row.
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ or caught.value.__context__ is None
    return message


# --- Text ---------------------------------------------------------------------------------------


def test_no_type_is_guessed(path: Path) -> None:
    table = read(path, "id,amount,day,flag\n001,1.50,2026-03-01,true\n")
    assert set(table.schema.types) == {pa.string()}
    assert table.to_pylist() == [
        {"id": "001", "amount": "1.50", "day": "2026-03-01", "flag": "true"}
    ]


def test_no_text_means_a_missing_value(path: Path) -> None:
    table = read(path, 'x,y\n,""\nNULL,NA\nnan,#N/A\n')
    assert table.to_pydict() == {"x": ["", "NULL", "nan"], "y": ["", "NA", "#N/A"]}


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"\xef\xbb\xbfx\n1\n", {"x": ["1"]}),
        (b"x,y\r\n1,2\r\n", {"x": ["1"], "y": ["2"]}),
        (b"x,y\n1,2", {"x": ["1"], "y": ["2"]}),
        (b'x\n"a\nb"\n"c\r\nd"\n', {"x": ["a\nb", "c\r\nd"]}),
        (b'x\n"say ""hi"", then"\n', {"x": ['say "hi", then']}),
        (b"x\na\\b\n", {"x": ["a\\b"]}),
        (b"x\n 1 \n", {"x": [" 1 "]}),
        (b"x;y\n1;2\n", {"x;y": ["1;2"]}),
        (b"x\n1\n\n2\n", {"x": ["1", "", "2"]}),
        (b"x,y\n1,2\n,\n", {"x": ["1", ""], "y": ["2", ""]}),
        (b"x,y\n", {"x": [], "y": []}),
        ('"größe, 数量"\n1\n'.encode(), {"größe, 数量": ["1"]}),
    ],
)
def test_the_format_is_fixed(path: Path, content: bytes, expected: dict[str, list[str]]) -> None:
    table = read(path, content)
    assert table.to_pydict() == expected
    assert set(table.schema.types) == {pa.string()}


@given(data=st.data())
def test_every_text_comes_back(
    tmp_path_factory: pytest.TempPathFactory, data: st.DataObject
) -> None:
    names = data.draw(st.lists(st.text(), min_size=1, max_size=3, unique=True))
    row = st.tuples(*[st.text()] * len(names))
    rows = data.draw(st.lists(row, max_size=5))
    file = io.StringIO()
    csv.writer(file, quoting=csv.QUOTE_ALL).writerows([names, *rows])
    table = read(tmp_path_factory.mktemp("csv") / "orders.csv", file.getvalue())
    assert table.column_names == names
    assert [tuple(row.values()) for row in table.to_pylist()] == rows


def test_a_line_break_across_two_blocks_is_kept(path: Path) -> None:
    # The carriage return is the last byte of the first 16 MiB.
    start = b"x\n" + b"a" * 1021 + b"\n"
    row = b"b" * 1023 + b"\n"
    content = start + row * (16 * 1024 - 2) + b"c" * 1020 + b'\n"d\r'
    assert len(content) == 16 * 1024 * 1024
    table = read(path, content + b'\ne"\n')
    assert table.column("x")[-1].as_py() == "d\r\ne"


def test_a_value_keeps_a_byte_order_mark_wherever_a_block_starts(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = ["\ufeffa", "\ufeff\ufeff", "b"]
    content = "\ufeffx\n" + "\n".join(values)
    for size in range(4, 20):
        monkeypatch.setattr(_csv, "_BLOCK", size)
        assert read(path, content).to_pydict() == {"x": values}


def rows_of(text: str) -> list[list[str]] | None:
    """Return the rows that the csv module reads, or None for a file that the source refuses."""
    try:
        rows = [row or [""] for row in csv.reader(io.StringIO(text, newline=""), strict=True)]
    except csv.Error:
        return None
    unfinished = len(rows) == 1 and not text.endswith(("\r", "\n"))
    if unfinished or any(len(row) != len(rows[0]) for row in rows):
        return None
    return rows


@given(
    header=st.sampled_from(["x", "x,y", '"x\r\n1",y']),
    body=st.one_of(
        st.lists(st.sampled_from(['"', ",", "\n", "\r", "\r\n", "a", "é"]), max_size=20),
        # Mostly whole values, so that more files are accepted.
        st.lists(st.sampled_from(['"a""\r\n"', '"\r"', '""', 'a"', ",", "\r\n"]), max_size=12),
    ),
    size=st.integers(1, 24),
)
def test_a_file_is_read_exactly_or_refused(
    tmp_path_factory: pytest.TempPathFactory, header: str, body: list[str], size: int
) -> None:
    path = tmp_path_factory.mktemp("csv") / "orders.csv"
    text = f"{header}\n{''.join(body)}"
    expected = rows_of(text)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_csv, "_BLOCK", size)
        if expected is None:
            refusal(path, text)
        else:
            table = read(path, text)
            assert [
                table.column_names,
                *map(list, zip(*table.to_pydict().values(), strict=True)),
            ] == expected


# --- Refused files ------------------------------------------------------------------------------


def test_a_missing_file_and_a_folder_are_source_errors(tmp_path: Path) -> None:
    request = Request(schema=None, row_order=False, url_env=None)
    with pytest.raises(SourceError, match="There is no file"):
        read_table(tmp_path / "orders.csv", index=None, request=request)
    with pytest.raises(SourceError, match="folder"):
        read_table(f"csv:{tmp_path}", index=None, request=request)


@pytest.mark.parametrize("content", [b"", b"\xef\xbb\xbf"])
def test_an_empty_file_is_refused(path: Path, content: bytes) -> None:
    assert "empty" in refusal(path, content)


@pytest.mark.parametrize("content", [b"x\n\xff\n", b"\xff\n1\n", "x\né\n".encode("latin-1")])
def test_a_file_that_is_not_utf_8_is_refused(path: Path, content: bytes) -> None:
    assert "UTF-8" in refusal(path, content)


@pytest.mark.parametrize(("row", "fields"), [(HIDDEN, 1), (f"1,2,{HIDDEN}", 3)])
def test_a_ragged_row_is_refused_by_its_number(path: Path, row: str, fields: int) -> None:
    message = refusal(path, f"x,y\n1,2\n{row}\n")
    assert "Row 3," in message
    assert f"({fields}) than the header (2)" in message


@pytest.mark.parametrize(
    ("row", "words"),
    [
        ("1", "another number of fields"),
        ('1,"a"b', "text after the closing quote"),
        ('1,"a', "ends inside a quoted value"),
    ],
)
def test_the_number_of_a_row_does_not_depend_on_the_blocks(
    path: Path, monkeypatch: pytest.MonkeyPatch, row: str, words: str
) -> None:
    for size in range(1, 40):
        monkeypatch.setattr(_csv, "_BLOCK", size)
        message = refusal(path, f'x,y\n1,"2\n"\n3,4\r\n5,6\r7,8\n{row}')
        assert words in message
        assert re.search("[Rr]ow 6, counted with the header", message)


@pytest.mark.parametrize("content", ["x,y\n1,2\n\n3,4\n", "x,y\n,\n\n", "x,y\r\n1,2\r\n\r\n"])
def test_a_blank_line_is_refused_when_there_are_more_columns(path: Path, content: str) -> None:
    assert "blank line" in refusal(path, content)


@pytest.mark.parametrize(
    "content",
    [
        f'x\n1\n"{HIDDEN}\n3\n',
        f'x,y\n1,2\n3,"{HIDDEN}\n5,6\n',
        f'x,y\r\n1,2\r\n3,"{HIDDEN}\r\n5,6\r\n',
        f'x\n"{HIDDEN}',
        f'x\n"say ""{HIDDEN}""\n2\n',
        'x\n"',
        'x\n"""',
        'x,y\n,"',
        # With an even number of quotes, because one is literal.
        f'x\na"b\n"{HIDDEN}\n3\n',
        # In the header, or with fewer fields than it.
        '"x\n1\n',
        'x,"y\n1,2\n',
        'x,"y\r\n1,2\r\n',
        'x,y\n"1,2\n',
    ],
)
def test_a_quote_that_is_still_open_at_the_end_is_refused(path: Path, content: str) -> None:
    assert "ends inside a quoted value" in refusal(path, content)


@pytest.mark.parametrize(
    ("content", "row"),
    [
        (f'a,b\n1,"x\n2,"{HIDDEN}\n3,z\n', 2),
        (f'x\n1\n"big" {HIDDEN}\n', 3),
        ('x\n"a"b"c\n', 2),
        ('x\n"a" \n', 2),
        ('x\n""a"\n', 2),
        ('"x"y\n1\n', 1),
    ],
)
def test_text_after_a_closing_quote_is_refused(path: Path, content: str, row: int) -> None:
    message = refusal(path, content)
    assert "text after the closing quote" in message
    assert f"Row {row}," in message


@pytest.mark.parametrize("end", ["", "\n", "\r\n"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ('a"b', 'a"b'),
        ('a"', 'a"'),
        ('"a"', "a"),
        ('""', ""),
        ('""""', '"'),
        ('"a"""', 'a"'),
        ('"\n"', "\n"),
        ('"\r\n"', "\r\n"),
    ],
)
def test_a_quote_that_is_closed_or_literal_may_come_last(
    path: Path, field: str, value: str, end: str
) -> None:
    assert read(path, f"x\n1\n{field}{end}").to_pydict() == {"x": ["1", value]}
    assert read(path, f"x,y\n1,2\n3,{field}{end}").to_pydict() == {
        "x": ["1", "3"],
        "y": ["2", value],
    }


def test_a_duplicate_name_is_refused(path: Path) -> None:
    assert '"x"' in refusal(path, "x,y,x\n1,2,3\n")


def test_a_row_may_be_long_but_not_longer_than_a_block(path: Path) -> None:
    long = "a" * (2 * 1024 * 1024)
    assert read(path, f"x\n1\n{long}\n").column("x").to_pylist() == ["1", long]
    message = refusal(path, f"x\n1\n{HIDDEN * (6 * 1024 * 1024)}\n")
    assert "Row 3," in message
    assert "longer than 16 MiB" in message


def test_a_row_up_to_the_limit_is_read_wherever_it_starts(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = 16
    monkeypatch.setattr(_csv, "_BLOCK", size)
    monkeypatch.setattr(_csv, "_LONGEST_ROW", size)
    # A header of each length, so that the long row starts at even and at odd places.
    for name, short in itertools.product(("x", "xy"), range(size + 1)):
        for length in range(1, size):  # with its line break, up to the limit
            rows = ["1"] * short + ["a" * length, "2"]
            text = f"{name}\n" + "".join(f"{row}\n" for row in rows)
            assert read(path, text).column(name).to_pylist() == rows


def test_a_ragged_row_that_is_not_utf_8_prints_nothing(
    path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    assert "UTF-8" in refusal(path, b"c,d\n1,2\n\xe9\n")
    assert capfd.readouterr() == ("", "")


def test_a_header_without_a_line_break_is_refused(path: Path) -> None:
    assert "a header without a line break" in refusal(path, "x,y")


# --- Declared types -----------------------------------------------------------------------------

DAY = dt.date(2026, 3, 1)
NAIVE = dt.datetime(2026, 3, 1, 14, 30)  # noqa: DTZ001  # a datetime without a zone is the case
AWARE = NAIVE.replace(tzinfo=dt.UTC)
PARIS = pa.timestamp("us", "Europe/Paris")
LONG = ".60999089009000000040000073770050082103009038406806429217072000009020010070820"


@pytest.mark.parametrize(
    ("arrow", "text", "value"),
    [
        (pa.int64(), "001", 1),
        (pa.int64(), "+7", 7),
        (pa.int64(), str(-(2**63)), -(2**63)),
        (pa.uint64(), str(2**64 - 1), 2**64 - 1),
        (pa.float64(), "0.1", 0.1),
        (pa.float64(), "+1.5E+3", 1500.0),
        (pa.float64(), ".5", 0.5),
        (pa.float64(), "9007199254740993", 9007199254740992.0),
        (pa.float64(), "1e-999", 0.0),
        (pa.float64(), "-Infinity", float("-inf")),
        (pa.float32(), "0.1", 0.10000000149011612),
        (pa.bool_(), "True", True),
        (pa.bool_(), "FALSE", False),
        (pa.date32(), "2026-03-01", DAY),
        (pa.date64(), "2026-03-01", DAY),
        (pa.time32("s"), "14:30", dt.time(14, 30)),
        (pa.time32("s"), "14:30:05.000", dt.time(14, 30, 5)),
        (pa.time64("us"), "14:30:05.25", dt.time(14, 30, 5, 250_000)),
        (pa.timestamp("s"), "2026-03-01", dt.datetime(2026, 3, 1)),  # noqa: DTZ001
        (pa.timestamp("s"), "2026-03-01 14:30:00.000", NAIVE),
        (pa.timestamp("us"), "2026-03-01T14:30", NAIVE),
        (pa.timestamp("us"), "2026-03-01 14:30:00.100000000", NAIVE.replace(microsecond=100_000)),
        (PARIS, "2026-03-01 14:30:00Z", AWARE),
        (PARIS, "2026-03-01 15:30:00+01", AWARE),
        (PARIS, "2026-03-01T15:30:00.000000000+0100", AWARE),
        (PARIS, "2026-03-01 13:00:00-01:30", AWARE),
        (pa.decimal128(5, 2), "-1.5", Decimal("-1.50")),
        (pa.decimal128(5, 2), "1.5000000", Decimal("1.50")),
        (pa.decimal128(5, 2), "12E1", Decimal("120.00")),
        (pa.decimal256(60, 2), "9" * 58 + ".99", Decimal("9" * 58 + ".99")),
    ],
)
def test_a_declared_column_is_parsed(path: Path, arrow: pa.DataType, text: str, value: Any) -> None:
    column = parse(path, text, arrow)
    assert column.type == arrow
    assert column.to_pylist() == [value]


@pytest.mark.parametrize(
    ("arrow", "texts"),
    [
        (pa.int64(), ["0x1F", " 1", "1 ", "1.0", "1e3", "1_000", "٣", "-", str(2**63)]),
        (pa.uint8(), ["256", "-1"]),
        (pa.float64(), ["0x1F", " 1.5", "1e999", "-1e999", "1_0", ".", "NULL", "nan(1)"]),
        (pa.float32(), ["1e39"]),
        (pa.bool_(), ["0", "1", "yes", "t", " true"]),
        (pa.date32(), ["2026-02-30", "2026-3-1", "20260301", "01/03/2026", "2026-03-01 00:00"]),
        (pa.time32("s"), ["14:30:05.5", "24:00:00", "14:30:60", "14", "2026-03-01 14:30"]),
        (pa.timestamp("ms"), ["2026-03-01 14:30:00.0001", "2026-03-01 14", "2026-03-01 14:30Z"]),
        # pyarrow 18 wraps the first three.
        (
            pa.timestamp("ns"),
            ["2500-01-01", "0001-01-01", "2262-04-11 23:47:16.9", "2026-03-01 14:30:00.0000000001"],
        ),
        (pa.timestamp("ns", "UTC"), ["2262-04-11 23:47:16-01:00"]),
        (PARIS, ["2026-03-01", "2026-03-01 14:30", "2026-03-01 14:30 Z", "2026-03-01 14:30+24:00"]),
        # pyarrow reads the last two as zero.
        (
            pa.decimal128(5, 2),
            ["1.505", "1000", "nan", "0x1F", " 1", "1e99999999999999999999", "-264e-41", LONG],
        ),
        # Without a text form, or without one that is read exactly.
        (pa.binary(), ["a"]),
        (pa.duration("s"), ["1"]),
        (pa.float16(), ["1.5"]),
        (pa.null(), ["a"]),
    ],
)
def test_a_text_that_is_not_one_value_of_the_type_is_left(
    path: Path, arrow: pa.DataType, texts: list[str]
) -> None:
    for text in texts:
        column = parse(path, text, arrow)
        assert column.type == pa.string(), text
        assert column.to_pylist() == [text]


@pytest.mark.parametrize(
    "arrow", [pa.int64(), pa.decimal128(5, 2), PARIS, pa.time32("s"), pa.binary(), pa.null()]
)
def test_an_empty_field_of_a_declared_type_is_missing(path: Path, arrow: pa.DataType) -> None:
    assert parse(path, "", arrow).equals(pa.chunked_array([pa.nulls(1, arrow)]))
    assert read(path, "x\n", x=arrow).schema == pa.schema({"x": arrow})


def test_an_empty_field_of_a_column_declared_as_text_stays_empty(path: Path) -> None:
    assert parse(path, "", pa.large_string()).to_pylist() == [""]


def test_one_unfit_value_leaves_the_whole_column(path: Path) -> None:
    table = read(path, "x,y\n1,1\n,\n2x,2\n", x=pa.int64(), y=pa.int64())
    assert table.to_pydict() == {"x": ["1", "", "2x"], "y": [1, None, 2]}


@given(value=st.floats(allow_nan=False))
def test_a_float_comes_back(tmp_path_factory: pytest.TempPathFactory, value: float) -> None:
    path = tmp_path_factory.mktemp("csv") / "orders.csv"
    assert parse(path, repr(value), pa.float64()).to_pylist() == [value]


@given(
    value=st.decimals(allow_nan=False, allow_infinity=False),
    scale=st.integers(0, 10),
)
def test_a_decimal_is_exact_or_left(
    tmp_path_factory: pytest.TempPathFactory, value: Decimal, scale: int
) -> None:
    path = tmp_path_factory.mktemp("csv") / "orders.csv"
    column = parse(path, str(value), pa.decimal128(20, scale))
    if column.type == pa.string():
        too_long = abs(value) >= Decimal(10) ** (20 - scale)
        assert too_long or value.normalize().as_tuple().exponent < -scale  # type: ignore[operator]  # it is finite
    else:
        assert column.to_pylist() == [value]


# --- Freeze and verify --------------------------------------------------------------------------

SCHEMA = pa.schema({"id": pa.int64(), "price": pa.decimal128(5, 2)})


def test_the_recorded_types_are_applied_again(path: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    path.write_text("id,price,code\n1,1.50,001\n2,,002\n")
    soul = freeze(path, "orders", schema=SCHEMA, directory=store)
    assert [column.type for column in soul.columns] == ["integer", "decimal", "string"]
    result = verify(path, "orders", directory=store)
    assert result
    assert result.notes == ()
    path.write_text("id,price,code\n01,1.5,1\n+2,,002\n")
    assert verify(path, "orders", directory=store).changed_columns == ("code",)


def test_a_value_that_no_longer_fits_is_drift(path: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    path.write_text("id,price\n1,1.50\n")
    freeze(path, "orders", schema=SCHEMA, directory=store)
    path.write_text(f"id,price\n{HIDDEN},1.50\n")
    result = verify(path, "orders", directory=store)
    assert not result
    assert result.unfit_columns == ("id",)
    assert result.changed_columns == ()
    assert "does not parse" in str(result)
    assert HIDDEN not in str(result)


def test_freeze_refuses_a_value_that_does_not_fit(path: Path, tmp_path: Path) -> None:
    path.write_text(f"id,price\n1,{HIDDEN}\n")
    with pytest.raises(DeclaredSchemaError, match="does not parse") as caught:
        freeze(path, "orders", schema=SCHEMA, directory=tmp_path / "store")
    message = str(caught.value)
    assert '"price"' in message
    assert "decimal128(5, 2)" in message
    assert "Correct the value or the declared type" in message
    assert HIDDEN not in message


def test_a_declared_column_that_is_missing(path: Path, tmp_path: Path) -> None:
    store = tmp_path / "store"
    path.write_text("id\n1\n")
    with pytest.raises(OptionError, match="'price'"):
        freeze(path, "orders", schema=SCHEMA, directory=store)
    path.write_text("id,price\n1,1.50\n")
    freeze(path, "orders", schema=SCHEMA, directory=store)
    path.write_text("id\n1\n")
    assert verify(path, "orders", directory=store).removed_columns == ("price",)


def test_every_source_has_the_same_fingerprints(tmp_path: Path) -> None:
    table = pa.table(
        {
            "whole": pa.array([1, None, -3], pa.int64()),
            "real": pa.array([0.1, None, -0.0], pa.float64()),
            "flag": pa.array([True, False, None], pa.bool_()),
            "text": pa.array(["001", "", 'a "b",\nc'], pa.string()),
            "day": pa.array([DAY, None, dt.date(1960, 1, 1)], pa.date32()),
            "clock": pa.array([dt.time(1, 2, 3), None, dt.time(4)], pa.time64("us")),
            "naive": pa.array([NAIVE, None, NAIVE], pa.timestamp("us")),
            "aware": pa.array([AWARE, None, AWARE], PARIS),
            "price": pa.array([Decimal("1.50"), None, Decimal("-2.25")], pa.decimal128(5, 2)),
        }
    )
    store = tmp_path / "store"
    frame = table.to_pandas()
    pq.write_table(table, tmp_path / "orders.parquet")
    pyarrow.csv.write_csv(table, tmp_path / "arrow.csv")
    # Numbers with a missing one are floats in pandas, which writes 1.0.
    frame.astype({"whole": "Int64"}).to_csv(tmp_path / "pandas.csv", index=False)
    freeze(table, "orders", schema=table.schema, directory=store)
    for source in ("orders.parquet", "arrow.csv", "pandas.csv"):
        result = verify(tmp_path / source, "orders", directory=store)
        assert result, f"{source}: {result}"
    assert verify(frame, "orders", directory=store)


def test_the_interpreter_ends_after_a_read(path: Path) -> None:
    # Threads of pyarrow can make it hang or abort (see `icecrown._frozen`).
    path.write_text("x\n1\n")
    code = "import sys, icecrown; icecrown.freeze(sys.argv[1], 'x', directory=sys.argv[2])"
    store = path.with_name("store")
    subprocess.run([sys.executable, "-c", code, path, store], check=True, timeout=60)


def test_the_interpreter_ends_after_a_refusal(path: Path) -> None:
    # A thread of pyarrow that still held the file made about every third interpreter hang or abort.
    path.write_bytes(b"x,y\n1,2,3\n" + b"1,2\n" * (12 * 1024 * 1024))
    code = (
        "import sys, icecrown\n"
        "try: icecrown.freeze(sys.argv[1], 'x', directory=sys.argv[2])\n"
        "except icecrown.SourceError: print('refused')"
    )
    for _ in range(12):
        command = [sys.executable, "-c", code, str(path), str(path.with_name("store"))]
        ended = subprocess.run(command, check=True, timeout=60, capture_output=True, text=True)
        assert ended.stdout == "refused\n"

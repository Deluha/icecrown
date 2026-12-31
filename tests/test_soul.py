"""The baseline object: its JSON form, how that is read back, and how a table is captured."""

from __future__ import annotations

import json
import re
import struct
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

import reference
from icecrown._errors import (
    BaselineFormatError,
    DeclaredSchemaError,
    OptionError,
    UnsupportedDataError,
)
from icecrown._soul import CaptureOptions, Column, Soul, capture
from icecrown._types import _PATH_ZONE, LogicalType, storage_name
from icecrown._versions import FINGERPRINT_SPEC_VERSION, STORE_FORMAT_VERSION
from test_types import TYPE_PAIRS, sample, unchecked_runs

PAGE = reference.SPEC.with_name("store-format.md").read_text(encoding="utf-8")
NAN = float("nan")

ORDERS = pa.table(
    {
        "order_id": pa.array([1001.0, 1002.0, 1003.0], pa.float64()),
        "amount": pa.array(
            [Decimal("19.99"), Decimal("5.00"), Decimal("120.50")], pa.decimal128(12, 2)
        ),
        "paid_at": pa.array(
            [
                datetime(2026, 3, 1, 8, 30, tzinfo=UTC),
                None,
                datetime(2026, 3, 2, 16, 5, tzinfo=UTC),
            ],
            pa.timestamp("us", "Europe/Paris"),
        ),
    }
)


def take(
    table: pa.Table, options: CaptureOptions | None = None, *, column_fingerprints: bool = True
) -> Soul:
    """Capture a table under the name of the published example."""
    options = options or CaptureOptions()
    return capture(table, "orders", options, column_fingerprints=column_fingerprints).soul


SOUL = take(ORDERS, CaptureOptions(schema={"order_id": pa.int64()}, rounding={"amount": 2}))


# --- The published format -----------------------------------------------------------------------


def test_the_published_example_is_what_a_capture_writes() -> None:
    example = PAGE.split("```json\n")[1].split("```")[0]
    assert take(ORDERS, CaptureOptions(schema={"order_id": pa.int64()})).to_json() == example
    assert Soul.from_json(example).to_json() == example


def test_the_published_keys_are_the_keys_written() -> None:
    def published(heading: str) -> list[str]:
        section = PAGE.split(f"# {heading}\n")[1].split("\n#")[0]
        return re.findall(r"^\| `(\w+)` \|", section, flags=re.MULTILINE)

    written = json.loads(SOUL.to_json())
    assert published("Baseline file") == list(written)
    assert published("Options") == list(written["options"])
    assert published("Columns") == sorted({key for column in written["columns"] for key in column})


def test_the_text_is_sorted_by_code_point_and_not_escaped() -> None:
    options = CaptureOptions(rounding={"\u00e9": 1, "a": 2, "B": 3, "\U0001f9ca": 4, "\uffee": 5})
    text = take(pa.table({"\u00e9t\u00e9": [1.5]}), options).to_json()
    assert '"name": "\u00e9t\u00e9"' in text
    assert list(json.loads(text)["options"]["rounding"]) == [
        *("B", "a", "\u00e9", "\uffee", "\U0001f9ca")
    ]
    assert text.endswith("\n}\n")
    assert "\r" not in text


def test_only_what_json_requires_is_escaped() -> None:
    name = '"\\\b\f\n\r\t\x00\x1f\x7f\u2028\u00e9'
    text = take(pa.table({name: [1]})).to_json()
    escaped = r"\"\\\b\f\n\r\t\u0000\u001f" + "\x7f\u2028\u00e9"
    assert f'      "name": "{escaped}",\n' in text


def test_the_order_of_the_options_makes_no_difference() -> None:
    schema = {"order_id": pa.int64(), "amount": pa.decimal256(20, 4)}
    rounding = {"a": 1, "b": 2}
    one = CaptureOptions(schema=schema, rounding=rounding)
    other = CaptureOptions(
        schema=dict(reversed(schema.items())), rounding=dict(reversed(rounding.items()))
    )
    assert take(ORDERS, one).to_json() == take(ORDERS, other).to_json()


def test_no_cell_value_is_written() -> None:
    table = pa.table({"code": ["zebra", "walrus"], "number": [987_654, 456_789]})
    text = take(table).to_json()
    for value in ("zebra", "walrus", "987654", "456789"):
        assert value not in text


# --- Options ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("places", "shown"),
    [
        *((-1, "-1"), (16, "16"), (True, "a bool"), (2.0, "a float"), ("2", "a str")),
        (None, "a NoneType"),
    ],
)
def test_a_rounding_that_is_not_a_number_of_places_is_refused(places: Any, shown: str) -> None:
    with pytest.raises(OptionError) as caught:
        CaptureOptions(rounding={"id": 0, "amount": places})
    assert f'The rounding of column "amount" is {shown}, which' in str(caught.value)


@pytest.mark.parametrize("given", [2, None, [("amount", 2)]])
def test_a_rounding_that_is_not_a_mapping_is_refused(given: Any) -> None:
    with pytest.raises(OptionError) as caught:
        CaptureOptions(rounding=given)
    kind = type(given).__name__
    assert f"The rounding is a {kind}, which is not a mapping" in str(caught.value)


@pytest.mark.parametrize(
    "given", [2, pa.int64(), [("amount", pa.int64())], pa.schema({"amount": pa.int64()})], ids=repr
)
def test_a_schema_that_is_not_a_mapping_is_refused(given: Any) -> None:
    with pytest.raises(OptionError) as caught:
        CaptureOptions(schema=given)
    kind = type(given).__name__
    assert f"The schema is a {kind}, which is not a mapping" in str(caught.value)
    assert "Give the type of each column to convert" in str(caught.value)


@pytest.mark.parametrize(
    ("option", "given", "allowed"),
    [
        ("row_order", 1, "True or False"),
        ("column_order", None, "True or False"),
        ("nan_is_null", "yes", "True or False"),
        ("index", 0, "True, False or None"),
    ],
)
def test_an_option_that_is_not_a_bool_is_refused(option: str, given: Any, allowed: str) -> None:
    with pytest.raises(OptionError) as caught:
        CaptureOptions(**{option: given})
    assert f"option {option} is a {type(given).__name__}," in str(caught.value)
    assert f"Give {allowed}." in str(caught.value)


@pytest.mark.parametrize(("given", "kind"), [("int64", "str"), (int, "type"), (None, "NoneType")])
def test_a_declared_type_that_is_not_an_arrow_type_is_refused(given: Any, kind: str) -> None:
    with pytest.raises(OptionError) as caught:
        CaptureOptions(schema={"id": pa.int64(), "amount": given})
    assert f'column "amount" with a {kind},' in str(caught.value)
    assert "Give a pyarrow.DataType" in str(caught.value)


def test_a_declared_encoding_is_recorded_as_the_type_of_its_values() -> None:
    dictionary = pa.dictionary(pa.int8(), pa.string())
    schema = {"a": dictionary, "b": pa.run_end_encoded(pa.int32(), dictionary), "c": pa.int8()}
    options = CaptureOptions(schema=schema)
    assert options == CaptureOptions(schema={"a": pa.string(), "b": pa.string(), "c": pa.int8()})


def test_a_schema_without_columns_is_no_schema() -> None:
    assert CaptureOptions(schema={}) == CaptureOptions()


def test_the_options_do_not_follow_a_later_change_by_the_caller() -> None:
    schema, rounding = {"a": pa.int8()}, {"a": 1}
    options = CaptureOptions(schema=schema, rounding=rounding)
    schema["b"], rounding["a"] = pa.int8(), 99
    assert options == CaptureOptions(schema={"a": pa.int8()}, rounding={"a": 1})


# --- Capturing ----------------------------------------------------------------------------------


def test_a_column_is_described_as_it_arrived_and_as_it_was_hashed() -> None:
    schema = {"order_id": pa.int64(), "amount": pa.decimal128(38, 9)}
    columns = take(ORDERS, CaptureOptions(schema=schema)).columns
    described = [(one.name, one.type, one.storage, one.scale, one.time_zone) for one in columns]
    assert described == [
        ("order_id", "integer", "double", None, None),
        ("amount", "decimal", "decimal128", 2, None),
        ("paid_at", "timestamp_aware", "timestamp[us]", None, "Europe/Paris"),
    ]


def test_an_encoded_column_is_described_by_its_values() -> None:
    amounts = ORDERS["amount"].chunk(0)
    dictionary = pa.DictionaryArray.from_arrays(pa.array([0, 1, 2], pa.int8()), amounts)
    times = pa.DictionaryArray.from_arrays(
        pa.array([0, 1, 2], pa.int8()), ORDERS["paid_at"].chunk(0)
    )
    runs = pa.RunEndEncodedArray.from_arrays(pa.array([1, 2, 3], pa.int32()), times)
    text = pa.array(["a", None, "a"]).dictionary_encode()
    soul = take(pa.table({"amount": dictionary, "paid_at": runs, "text": text}))
    plain = take(pa.table({"amount": amounts, "paid_at": ORDERS["paid_at"], "text": text}))
    storage = ("dictionary<decimal128>", "run_end_encoded<dictionary<timestamp[us]>>")
    assert [one.storage for one in soul.columns] == [*storage, "dictionary<string>"]
    assert soul.columns[0] == replace(plain.columns[0], storage=storage[0])
    assert soul.columns[1] == replace(plain.columns[1], storage=storage[1])
    assert soul.content_fingerprint == plain.content_fingerprint


@pytest.mark.parametrize(("logical", "arrow"), TYPE_PAIRS, ids=str)
def test_every_type_is_captured_and_read_back(logical: LogicalType, arrow: pa.DataType) -> None:
    table = pa.table({"a": sample(logical, arrow)})
    soul = take(table, CaptureOptions(schema={"a": arrow}))
    assert (soul.columns[0].type, soul.columns[0].storage) == (logical.value, storage_name(arrow))
    assert Soul.from_json(soul.to_json()) == soul


@pytest.mark.parametrize(
    ("arrow", "buffers"),
    [
        (pa.time32("s"), [struct.pack("<2i", 86_400, 0)]),
        (pa.string(), [struct.pack("<3i", 0, 1, 2), b"\xffa"]),
    ],
    ids=["time-of-a-whole-day", "invalid-utf-8"],
)
def test_runs_of_values_that_arrow_calls_invalid_are_hashed_as_plain_ones(
    arrow: pa.DataType, buffers: list[bytes]
) -> None:
    values = pa.Array.from_buffers(arrow, 2, [None, *map(pa.py_buffer, buffers)])
    encoded = pa.table({"x": unchecked_runs([2, 3], values)})
    plain = pa.table({"x": pa.concat_arrays([values[:1], values])})
    assert take(encoded).content_fingerprint == take(plain).content_fingerprint


def test_the_options_reach_the_fingerprint() -> None:
    table = pa.table({"b": [1.25, NAN, 2.0], "a": [1, 2, 3]})
    base = take(table)
    given_options = [
        CaptureOptions(rounding={"b": 1}),
        CaptureOptions(row_order=True),
        CaptureOptions(column_order=True),
        CaptureOptions(nan_is_null=False),
        CaptureOptions(schema={"a": pa.float64()}),
    ]
    souls = [take(table, options) for options in given_options]
    assert [soul.options for soul in souls] == given_options
    assert len({one.content_fingerprint for one in (base, *souls)}) == 6


def test_the_column_fingerprints_can_be_left_out() -> None:
    soul = take(ORDERS, SOUL.options, column_fingerprints=False)
    assert soul == replace(
        SOUL, columns=tuple(replace(column, fingerprint=None) for column in SOUL.columns)
    )
    assert all("fingerprint" not in column for column in json.loads(soul.to_json())["columns"])
    assert Soul.from_json(soul.to_json()) == soul


@pytest.mark.parametrize("nan_is_null", [True, False])
def test_a_nan_is_a_null_only_when_it_counts_as_missing(nan_is_null: bool) -> None:
    table = pa.table({"a": [1.0, NAN], "b": [1.0, None], "c": [1.0, 2.0]})
    soul = take(table, CaptureOptions(nan_is_null=nan_is_null))
    assert [column.has_nulls for column in soul.columns] == [nan_is_null, True, False]


@pytest.mark.parametrize(
    ("table", "rows", "columns"),
    [(ORDERS[:0], 0, 3), (ORDERS.select([]), 3, 0), (pa.table({}), 0, 0)],
    ids=["no-rows", "no-columns", "nothing"],
)
def test_a_table_without_rows_or_columns(table: pa.Table, rows: int, columns: int) -> None:
    soul = take(table)
    assert (soul.row_count, len(soul.columns)) == (rows, columns)
    assert not any(column.has_nulls for column in soul.columns)
    assert Soul.from_json(soul.to_json()) == soul


def test_a_declared_column_that_the_table_lacks_changes_no_fingerprint() -> None:
    options = CaptureOptions(schema={"absent": pa.int64()})
    assert take(ORDERS, options) == replace(take(ORDERS), options=options)


@pytest.mark.parametrize(
    ("table", "named"),
    [
        (pa.table([pa.array([1]), pa.array([2])], names=["id", "id"]), '"id"'),
        (pa.table({"id": [1], "tags": [[1]]}), '"tags"'),
    ],
    ids=["duplicate", "nested"],
)
def test_a_table_that_cannot_be_captured_is_refused(table: pa.Table, named: str) -> None:
    with pytest.raises(UnsupportedDataError, match=named):
        take(table, CaptureOptions(schema={"id": pa.int64()}))


def test_a_column_that_does_not_fit_its_declared_type_is_refused() -> None:
    with pytest.raises(DeclaredSchemaError, match='"order_id"') as caught:
        take(ORDERS, CaptureOptions(schema={"order_id": pa.int8()}))
    assert "100" not in str(caught.value)


def test_a_column_that_does_not_fit_can_be_kept_as_it_arrived() -> None:
    table = pa.table({"a": ["x"], "b": [1], "c": [2]})
    options = CaptureOptions(schema={"a": pa.int64(), "b": pa.float64()})
    kept = capture(table, "orders", options, column_fingerprints=True, keep_unfit=True)
    assert list(kept.unfit) == ["a"]
    with pytest.raises(DeclaredSchemaError) as caught:
        capture(table, "orders", options, column_fingerprints=True)
    assert kept.unfit["a"] == str(caught.value)
    assert [column.type for column in kept.soul.columns] == ["string", "float", "integer"]
    assert kept.values.column("a").equals(table.column("a"))
    assert kept.soul.columns[0].fingerprint == take(table).columns[0].fingerprint
    assert not capture(ORDERS, "orders", options, column_fingerprints=True, keep_unfit=True).unfit


def test_the_values_are_those_hashed_before_rounding() -> None:
    table = pa.table(
        {
            "price": [1.234, NAN, None],
            "id": pa.array([1.0, 2.0, None]),
            "status": pa.array(["new", "paid", "new"]).dictionary_encode(),
        }
    )
    options = CaptureOptions(schema={"id": pa.int8()}, rounding={"price": 1})
    values = capture(table, "orders", options, column_fingerprints=False).values
    assert values.schema.types == [pa.float64(), pa.int8(), pa.large_string()]
    # As text, because a NaN is not equal to itself.
    assert str(values["price"].to_pylist()) == "[1.234, nan, None]"
    assert values["id"].to_pylist() == [1, 2, None]
    assert values["status"].to_pylist() == ["new", "paid", "new"]


def test_the_row_hashes_are_kept_only_when_asked() -> None:
    without = capture(ORDERS, "orders", SOUL.options, column_fingerprints=True)
    kept = capture(ORDERS, "orders", SOUL.options, column_fingerprints=True, keep_row_hashes=True)
    assert without.row_hashes is None
    assert kept.soul == without.soul == SOUL
    assert kept.row_hashes is not None
    hashes = kept.row_hashes.to_pylist()
    assert len(hashes) == 3
    reverse = capture(
        ORDERS.take([2, 1, 0]),
        "orders",
        SOUL.options,
        column_fingerprints=False,
        keep_row_hashes=True,
    )
    assert reverse.row_hashes is not None
    assert reverse.row_hashes.to_pylist() == hashes[::-1]


# --- Reading back -------------------------------------------------------------------------------

names = st.text(max_size=5) | st.sampled_from(['"', "\\", "\n", "\x00", "\x7f", "\u2028", "\u00e9"])
hashes = st.binary(min_size=32, max_size=32).map(bytes.hex)
# Without a path, which is refused as a time zone.
zones = st.text(min_size=1, max_size=5).filter(lambda zone: not _PATH_ZONE.match(zone))
arrow_types = st.one_of(
    st.sampled_from([arrow for _, arrow in TYPE_PAIRS]),
    st.builds(pa.timestamp, st.sampled_from(["s", "ms", "us", "ns"]), zones),
    st.builds(pa.decimal128, st.integers(1, 38), st.integers(-50, 50)),
    st.builds(pa.binary, st.integers(0, 2**31 - 1)),
)
souls = st.builds(
    Soul,
    name=names,
    options=st.builds(
        CaptureOptions,
        schema=st.none() | st.dictionaries(names, arrow_types, max_size=4),
        rounding=st.dictionaries(names, st.integers(0, 15), max_size=4),
        row_order=st.booleans(),
        column_order=st.booleans(),
        nan_is_null=st.booleans(),
        index=st.none() | st.booleans(),
    ),
    columns=st.lists(
        st.builds(
            Column,
            name=names,
            type=st.sampled_from([logical.value for logical in LogicalType]),
            storage=arrow_types.map(storage_name),
            has_nulls=st.booleans(),
            fingerprint=st.none() | hashes,
            scale=st.none() | st.integers(-50, 50),
            time_zone=st.none() | names,
        ),
        max_size=4,
        unique_by=lambda column: column.name,
    ).map(tuple),
    row_count=st.integers(0, 2**63),
    schema_fingerprint=hashes,
    content_fingerprint=hashes,
)


@given(souls)
def test_any_soul_is_read_back_as_it_was_written(soul: Soul) -> None:
    text = soul.to_json()
    again = Soul.from_json(text)
    assert again == soul
    assert again.to_json() == text
    assert text.encode().decode() == text


ABSENT = object()


def edited(*changes: tuple[tuple[str | int, ...], object]) -> str:
    """Return the text of a baseline file with the values at the given paths set or taken out."""
    data: Any = json.loads(SOUL.to_json())
    for (*parents, last), value in changes:
        inner = data
        for key in parents:
            inner = inner[key]
        if value is ABSENT:
            del inner[last]
        else:
            inner[last] = value
    return json.dumps(data)


@pytest.mark.parametrize(
    ("path", "value", "place"),
    [
        # a key too few or too many
        (("name",), ABSENT, 'the top level lacks the key "name"'),
        (("store_format",), ABSENT, 'the top level lacks the key "store_format"'),
        (("fingerprint_spec",), ABSENT, 'the top level lacks the key "fingerprint_spec"'),
        (("options", "index"), ABSENT, 'options lacks the key "index"'),
        (("options", "schema"), ABSENT, 'options lacks the key "schema"'),
        (("columns", 1, "storage"), ABSENT, 'columns[1] lacks the key "storage"'),
        (("extra",), 1, "extra is not a key"),
        (("options", "extra"), 1, "options.extra is not a key"),
        (("columns", 2, "extra"), 1, "columns[2].extra is not a key"),
        # the wrong JSON type
        (("store_format",), True, "store_format must be an integer"),
        (("fingerprint_spec",), 1.0, "fingerprint_spec must be an integer"),
        (("name",), 5, "name must be a string"),
        (("row_count",), True, "row_count must be an integer"),
        (("row_count",), 1.0, "row_count must be an integer"),
        (("row_count",), "3", "row_count must be an integer"),
        (("schema_fingerprint",), None, "schema_fingerprint must be a string"),
        (("options",), [], "options must be an object"),
        (("options", "row_order"), 1, "options.row_order must be true or false"),
        (("options", "column_order"), None, "options.column_order must be true or false"),
        (("options", "nan_is_null"), "true", "options.nan_is_null must be true or false"),
        (("options", "index"), 0, "options.index must be true or false"),
        (("options", "schema"), [], "options.schema must be an object"),
        (("options", "schema", "order_id"), 64, "options.schema.order_id must be a string"),
        (("options", "rounding"), None, "options.rounding must be an object"),
        (("columns",), {}, "columns must be an array"),
        (("columns", 0), "id", "columns[0] must be an object"),
        (("columns", 0, "name"), None, "columns[0].name must be a string"),
        (("columns", 0, "type"), 1, "columns[0].type must be a string"),
        (("columns", 0, "storage"), 1, "columns[0].storage must be a string"),
        (("columns", 0, "has_nulls"), 0, "columns[0].has_nulls must be true or false"),
        (("columns", 0, "fingerprint"), None, "columns[0].fingerprint must be a string"),
        (("columns", 1, "scale"), 2.0, "columns[1].scale must be an integer"),
        (("columns", 2, "time_zone"), None, "columns[2].time_zone must be a string"),
        # a value that the format does not have
        (("row_count",), -1, "row_count must not be negative"),
        (("content_fingerprint",), "a" * 63, "content_fingerprint must be 64"),
        (("schema_fingerprint",), "A" * 64, "schema_fingerprint must be 64"),
        (("schema_fingerprint",), "a" * 64 + "\n", "schema_fingerprint must be 64"),
        (("columns", 0, "fingerprint"), "g" * 64, "columns[0].fingerprint must be 64"),
        (("columns", 2, "type"), "money", "columns[2].type is 'money'"),
        (("columns", 1, "name"), "order_id", 'columns[1].name is "order_id"'),
        (("options", "schema", "order_id"), "i8", "options.schema.order_id is 'i8'"),
        (("options", "schema", "order_id"), "decimal128(99, 2)", "options.schema.order_id is"),
        (("options", "rounding", "amount"), 16, "options.rounding.amount must be"),
        (("options", "rounding", "amount"), -1, "options.rounding.amount must be"),
        (("options", "rounding", "amount"), True, "options.rounding.amount must be"),
        (("options", "rounding", "amount"), 2.0, "options.rounding.amount must be"),
    ],
)
def test_a_file_that_departs_from_the_format_is_refused(
    path: tuple[str | int, ...], value: object, place: str
) -> None:
    with pytest.raises(BaselineFormatError) as caught:
        Soul.from_json(edited((path, value)))
    message = str(caught.value)
    assert f"invalid: {place}" in message
    assert "version control" in message
    assert "freeze the snapshot again" in message


@pytest.mark.parametrize("text", ["[]", "null", '"orders"', "3"])
def test_a_file_that_is_not_an_object_is_refused(text: str) -> None:
    with pytest.raises(BaselineFormatError, match="the top level must be an object"):
        Soul.from_json(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        SOUL.to_json()[:-3],
        SOUL.to_json().replace(
            '  "row_count": 3,\n',
            '<<<<<<< HEAD\n  "row_count": 3,\n=======\n  "row_count": 4,\n>>>>>>> main\n',
        ),
        "[" * 200_000,
    ],
    ids=["empty", "cut-off", "merge-conflict", "nested-too-deeply"],
)
def test_a_file_that_is_not_json_is_refused(text: str) -> None:
    with pytest.raises(BaselineFormatError, match="not valid JSON") as caught:
        Soul.from_json(text)
    assert "merge conflict" in str(caught.value)
    assert "version control" in str(caught.value)


@pytest.mark.parametrize(
    ("line", "key"),
    [('  "row_count": 3,\n', "row_count"), ('      "amount": 2\n', "amount")],
    ids=["top-level", "rounding"],
)
def test_a_key_given_twice_is_refused(line: str, key: str) -> None:
    text = SOUL.to_json()
    assert text.count(line) == 1
    twice = text.replace(line, line.rstrip(",\n") + ",\n" + line)
    with pytest.raises(BaselineFormatError) as caught:
        Soul.from_json(twice)
    message = str(caught.value)
    for part in (f'"{key}" is given twice', "merge that kept both sides", "version control"):
        assert part in message


@pytest.mark.parametrize(
    ("key", "what", "known"),
    [
        ("store_format", "store format", STORE_FORMAT_VERSION),
        ("fingerprint_spec", "fingerprint specification", FINGERPRINT_SPEC_VERSION),
    ],
)
@pytest.mark.parametrize(
    "others",
    [[], [(("extra",), 1), (("columns",), ABSENT), (("options", "extra"), 1)]],
    ids=["alone", "among-other-changes"],
)
def test_a_file_of_another_version_is_reported_as_that(
    key: str, what: str, known: int, others: list[tuple[tuple[str | int, ...], object]]
) -> None:
    again = "elete the file and freeze the snapshot again."
    upgrade = f"Upgrade Project Icecrown to a release that reads it, or d{again}"
    for version, remedy in ((known + 1, upgrade), (known - 1, f"D{again}")):
        with pytest.raises(BaselineFormatError) as caught:
            Soul.from_json(edited(((key,), version), *others))
        message = str(caught.value)
        assert f"version {version} of the {what}" in message
        assert message.endswith(f"reads version {known}. {remedy}")

"""Reading `icecrown.toml`: what it declares, and how a mistake in it is reported."""

from __future__ import annotations

import inspect
import re
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pytest

from icecrown import ConfigError, OptionError, Tolerance, freeze, verify
from icecrown._config import Config, Snapshot, load_config

if TYPE_CHECKING:
    from collections.abc import Mapping

GUIDE = Path(__file__).parents[1] / "docs" / "user-guide.md"
SECRET = "hunter2"  # noqa: S105  # not a password, but what must not be shown
URL = f"postgresql://user:{SECRET}@host/shop"
CSV = '[snapshots.orders]\nsource = "orders.csv"\n'
KEYED = f'{CSV}key = ["id"]\n'
SQL = '[snapshots.orders]\nsource = "sql:orders"\n'


def load(folder: Path, text: str | bytes) -> Config:
    path = folder / "icecrown.toml"
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    return load_config(path)


def refusal(folder: Path, text: str | bytes) -> str:
    """Return the message of the error, without the path of the file that it starts with."""
    with pytest.raises(ConfigError) as caught:
        load(folder, text)
    start = f"{folder / 'icecrown.toml'}: "
    message = str(caught.value)
    assert message.startswith(start)
    assert SECRET not in message
    return message.removeprefix(start)


def test_the_sample_of_the_user_guide_declares_what_it_says(tmp_path: Path) -> None:
    (sample,) = re.findall(
        r"^```toml\n(.*?)^```$", GUIDE.read_text("utf-8"), re.MULTILINE | re.DOTALL
    )
    assert load(tmp_path, sample) == Config(
        snapshots=(
            Snapshot(
                name="orders",
                source="exports/orders.csv",
                folder=tmp_path,
                url_env=None,
                schema=pa.schema(
                    {"order_id": pa.int64(), "amount": pa.decimal128(12, 2), "day": pa.date32()}
                ),
                rounding={},
                key=("order_id",),
                tolerances={"amount": Tolerance(absolute=Decimal("0.01"))},
            ),
            Snapshot(
                name="ledger",
                source="exports/ledger.parquet",
                folder=tmp_path,
                url_env=None,
                schema=pa.schema([]),
                rounding={"balance": 6},
                row_order=True,
                column_order=True,
                nan_is_null=False,
                column_fingerprints=False,
                frozen_copy=True,
            ),
            Snapshot(
                name="monthly",
                source="queries/monthly.sql",
                folder=tmp_path,
                url_env="WAREHOUSE_URL",
                schema=pa.schema([]),
                rounding={},
            ),
        ),
        directory=tmp_path / ".icecrown",
    )


def test_a_byte_order_mark_is_skipped(tmp_path: Path) -> None:
    assert load(tmp_path, b"\xef\xbb\xbf" + SQL.encode()) == load(tmp_path, SQL)


def options_of(snapshot: Snapshot) -> dict[str, Any]:
    """Return the capture options that `freeze` and `verify` both take."""
    names = ("schema", "rounding", "row_order", "column_order", "nan_is_null")
    return {name: getattr(snapshot, name) for name in names}


def test_an_option_left_out_has_the_default_of_freeze(tmp_path: Path) -> None:
    (snapshot,) = load(tmp_path, CSV).snapshots
    parameters = inspect.signature(freeze).parameters
    for option in (
        "row_order",
        "column_order",
        "nan_is_null",
        "column_fingerprints",
        "frozen_copy",
        "url_env",
    ):
        assert getattr(snapshot, option) is parameters[option].default


def test_the_defaults_agree_with_a_baseline_frozen_without_options(tmp_path: Path) -> None:
    (snapshot,) = load(tmp_path, CSV).snapshots
    table = pa.table({"amount": [1.5, 2.5]})
    explicit, plain = tmp_path / "explicit", tmp_path / "plain"
    assert freeze(table, "orders", directory=explicit, **options_of(snapshot)) == freeze(
        table, "orders", directory=plain
    )
    assert verify(table, "orders", directory=plain, **options_of(snapshot))


@pytest.mark.parametrize(
    "option",
    [{"schema": pa.schema({"amount": pa.float64()})}, {"rounding": {"amount": 1}}],
    ids=["schema", "rounding"],
)
def test_a_default_disagrees_with_a_baseline_that_has_the_option(
    tmp_path: Path, option: Mapping[str, Any]
) -> None:
    (snapshot,) = load(tmp_path, CSV).snapshots
    table = pa.table({"amount": [1.5, 2.5]})
    freeze(table, "orders", directory=tmp_path, **option)
    with pytest.raises(OptionError, match=f"The option {next(iter(option))} is"):
        verify(table, "orders", directory=tmp_path, **options_of(snapshot))


def test_a_missing_file_says_how_to_start_one(tmp_path: Path) -> None:
    path = tmp_path / "icecrown.toml"
    with pytest.raises(ConfigError, match=r"\[snapshots\.orders\] and source = ") as caught:
        load_config(path)
    assert str(path) in str(caught.value)


def test_a_file_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="The file cannot be read"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("text", "where"),
    [
        (f"{CSV}url_env = {URL}\n", " at line 3, column 11"),
        (f'{CSV}"{URL}" = 1\n"{URL}" = 2\n', " at line 4"),
        (f'["{URL}"]\n["{URL}"]\n', " at line 2"),
        (f"x = {'9' * 5000}", ""),
        (f"x = {'[' * 100_000}", ""),
        (f"# {SECRET}\n".encode() + b"\xff", ""),
    ],
    ids=["no-quotes", "key-twice", "table-twice", "long-integer", "deep", "not-utf-8"],
)
def test_invalid_toml_is_located_and_not_quoted(
    tmp_path: Path, text: str | bytes, where: str
) -> None:
    assert refusal(tmp_path, text).startswith(f"The file is not valid TOML{where}")


def test_the_error_of_the_parser_is_dropped(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load(tmp_path, f'["{URL}"]\n["{URL}"]\n')
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (f"store = 1\n{CSV}", "store is not a key"),
        ("snapshots = 1", "snapshots must be an object"),
        ('[[snapshots.orders]]\nsource = "a.csv"', "snapshots.orders must be an object"),
        ("[snapshots.orders]", 'snapshots.orders lacks the key "source"'),
        (f"{CSV}row_ordr = true", "snapshots.orders.row_ordr is not a key"),
        (f'{CSV}name = "x"', "snapshots.orders.name is not a key"),
        (f'{CSV}folder = "x"', "snapshots.orders.folder is not a key"),
        (f"{CSV}index = true", "snapshots.orders.index is not a key"),
        ("[snapshots.orders]\nsource = 1", "snapshots.orders.source must be a string"),
        (f"{CSV}schema = []", "snapshots.orders.schema must be an object"),
        (f"{CSV}schema = {{ id = 64 }}", "snapshots.orders.schema.id must be a string"),
        (f'{CSV}schema = {{ id = "int" }}', "snapshots.orders.schema.id is 'int'"),
        (f"{CSV}rounding = 2", "snapshots.orders.rounding must be an object"),
        (f"{CSV}rounding = {{ amount = true }}", "snapshots.orders.rounding.amount must be an"),
        (f"{CSV}rounding = {{ amount = 16 }}", "snapshots.orders.rounding.amount must be an"),
        (f"{CSV}row_order = 1", "snapshots.orders.row_order must be true or false"),
        (f"{CSV}column_order = 1", "snapshots.orders.column_order must be true or false"),
        (f"{CSV}nan_is_null = 1", "snapshots.orders.nan_is_null must be true or false"),
        (f"{CSV}column_fingerprints = 1", "snapshots.orders.column_fingerprints must be true"),
        (f'{CSV}frozen_copy = "yes"', "snapshots.orders.frozen_copy must be true or false"),
        (f"{SQL}url_env = 1", "snapshots.orders.url_env must be a string"),
        (f'{SQL}url_env = "{URL}"', "snapshots.orders.url_env: The option url_env is not"),
        (f'{CSV}url_env = "{URL}"', "snapshots.orders.url_env: The option url_env is not"),
        (f'{CSV}url_env = "SHOP"', "snapshots.orders.url_env is given for a source that is not"),
        (f'{CSV}key = "id"', "snapshots.orders.key must be an array"),
        (f"{CSV}key = []", "snapshots.orders.key: The option key names no column"),
        (f'{CSV}key = ["id", 1]', "snapshots.orders.key[1] must be a string"),
        (f'{CSV}key = ["id", "id"]', "snapshots.orders.key: The option key names a column more"),
        (f"{KEYED}tolerances = 1", "snapshots.orders.tolerances must be an object"),
        (f"{KEYED}tolerances = {{ x = 0.1 }}", "snapshots.orders.tolerances.x must be an object"),
        (
            f"{KEYED}tolerances = {{ x = {{ abs = 1 }} }}",
            "snapshots.orders.tolerances.x.abs is not a key",
        ),
        (
            f'{KEYED}tolerances = {{ x = {{ absolute = "{URL}" }} }}',
            "snapshots.orders.tolerances.x: The absolute tolerance is a str, which is not a number",
        ),
        (
            f"{KEYED}tolerances = {{ x = {{ relative = true }} }}",
            "snapshots.orders.tolerances.x: The relative tolerance is a bool, which is not",
        ),
        (
            f"{KEYED}tolerances = {{ x = {{ absolute = -1 }} }}",
            "snapshots.orders.tolerances.x: The absolute tolerance is negative",
        ),
        (
            f"{KEYED}tolerances = {{ x = {{ relative = inf }} }}",
            "snapshots.orders.tolerances.x: The relative tolerance is not finite",
        ),
        (
            f"{KEYED}tolerances = {{ x = {{ absolute = nan }} }}",
            "snapshots.orders.tolerances.x: The absolute tolerance is not finite",
        ),
        (
            f"{CSV}tolerances = {{ x = {{ absolute = 1 }} }}",
            "snapshots.orders.tolerances: The option tolerances is given without a key",
        ),
        (
            f"{KEYED}tolerances = {{ id = {{ absolute = 1 }} }}",
            "snapshots.orders.tolerances: The option tolerances names the key column 'id'",
        ),
        (CSV.replace("orders]", "Orders]"), "snapshots.Orders: The snapshot name 'Orders' is not"),
        (CSV.replace("orders.csv", URL), "snapshots.orders.source: The reference has a URI"),
        (CSV.replace(".csv", ".txt"), "snapshots.orders.source: The reference does not end"),
    ],
)
def test_a_mistake_is_refused_with_its_place(tmp_path: Path, text: str, problem: str) -> None:
    assert refusal(tmp_path, text).startswith(problem)


def test_a_key_and_its_tolerances(tmp_path: Path) -> None:
    text = (
        f'{CSV}key = ["region", "id"]\n[snapshots.orders.tolerances]\n'
        "amount = { absolute = 1, relative = 1e-6 }\nrate = { relative = 0.01 }\n"
    )
    (snapshot,) = load(tmp_path, text).snapshots
    assert snapshot.key == ("region", "id")
    assert snapshot.tolerances == {
        "amount": Tolerance(absolute=1, relative=Decimal("1e-6")),
        "rate": Tolerance(relative=Decimal("0.01")),
    }


def test_a_tolerance_keeps_every_digit_that_is_written(tmp_path: Path) -> None:
    text = f"{KEYED}tolerances = {{ amount = {{ absolute = 0.12345678901234567890 }} }}"
    (snapshot,) = load(tmp_path, text).snapshots
    # As a float the limit would be larger, and let a change through.
    assert snapshot.tolerances["amount"].absolute == Decimal("0.12345678901234567890")


def test_a_number_too_large_for_a_decimal_is_refused(tmp_path: Path) -> None:
    text = f"{KEYED}tolerances = {{ amount = {{ absolute = 1e99999999999999999999 }} }}"
    place = "snapshots.orders.tolerances.amount: "
    assert refusal(tmp_path, text).startswith(f"{place}The absolute tolerance is not finite")


def test_a_database_may_name_its_variable_or_not(tmp_path: Path) -> None:
    text = f'{SQL}[snapshots."orders.v2"]\nsource = "sql:orders"\nurl_env = "SHOP"\n'
    found = [(one.name, one.url_env) for one in load(tmp_path, text).snapshots]
    assert found == [("orders", None), ("orders.v2", "SHOP")]

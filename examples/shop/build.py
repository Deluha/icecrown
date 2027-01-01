"""The data pipeline of the example: turns the raw orders into the two tables of `exports/`."""

from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
from pyarrow import csv, parquet

HERE = Path(__file__).parent
VAT = 0.20
RAW = {
    "order_id": pa.int64(),
    "day": pa.date32(),
    "country": pa.string(),
    "quantity": pa.int64(),
    "unit_price": pa.float64(),
    "status": pa.string(),
}


def read_orders() -> pa.Table:
    """Return the raw orders, with the types of `RAW`."""
    options = csv.ConvertOptions(column_types=RAW)
    return csv.read_csv(HERE / "data" / "orders.csv", convert_options=options)


def shipped_orders(raw: pa.Table) -> pa.Table:
    """Return the shipped orders with the amount of each, VAT included."""
    shipped = raw.filter(pc.field("status") == "shipped")
    amount = pc.multiply(pc.multiply(shipped["quantity"], shipped["unit_price"]), 1 + VAT)
    return shipped.select(["order_id", "day", "country"]).append_column("amount", amount)


def revenue(orders: pa.Table) -> pa.Table:
    """Return the number of orders and the revenue of each country."""
    groups = orders.group_by("country").aggregate([("order_id", "count"), ("amount", "sum")])
    columns = {"order_id_count": "orders", "amount_sum": "revenue"}
    return groups.rename_columns([columns.get(name, name) for name in groups.column_names])


def main() -> None:
    """Build both tables."""
    exports = HERE / "exports"
    exports.mkdir(exist_ok=True)
    orders = shipped_orders(read_orders())
    parquet.write_table(orders, exports / "orders.parquet")
    csv.write_csv(revenue(orders), exports / "revenue.csv")


if __name__ == "__main__":
    main()

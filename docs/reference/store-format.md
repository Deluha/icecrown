# Store format

Version 1. This page defines the folder that `freeze` and `accept` write and `verify`, `diff` and `thaw`
read. A change to anything here is a new store-format version; what that means for an existing baseline is
in the [compatibility promise](../compatibility.md#the-two-format-versions).

## Layout

The store is one folder, `.icecrown` in the working directory unless the caller names another:

```text
.icecrown/
├── .gitignore
├── frozen/
│   └── <name>.parquet    the frozen copy of one snapshot, only on request
└── snapshots/
    └── <name>.json       the baseline of one snapshot
```

`.gitignore` holds the one line `/frozen/`. Icecrown writes it when it creates the folder and never
touches it again, so an edited or deleted one stays as it is.

A file is written next to its final place, under a name that starts with a dot, and then moved there. An
interrupted write therefore leaves the earlier file whole; at worst a file such as
`.orders.json.1f0c9a7be2d4.tmp` stays behind, which is safe to delete.

### Snapshot names

A name is the same file on every operating system, whether or not the file system distinguishes case:

- 1 to 100 characters from `a-z`, `0-9`, `_`, `-` and `.`;
- the first is a letter or a digit, and the last is not a dot;
- the part before the first dot is not a device name of Windows: `con`, `prn`, `aux`, `nul`, `com1` to
  `com9` or `lpt1` to `lpt9`.

## Baseline file

One JSON file per snapshot, meant to be committed. The same data and options always give the same bytes:

- UTF-8, with every character written as itself except the ones JSON requires to be escaped: `\"`,
  `\\`, `\b`, `\f`, `\n`, `\r`, `\t`, and `\u001f` with lower-case digits for any other character
  below U+0020;
- keys sorted by Unicode code point, two spaces of indent, LF line endings and one at the end of the
  file;
- no time of capture, no user or machine name, no path, no cell value and no row hash. The names of the
  snapshot, its columns and its time zones are written as they are given, except that a time zone is
  never a [file path](fingerprint-spec.md#logical-types).

A file whose line endings version control turned into CRLF is read all the same.

A table of three orders, whose `order_id` arrived as a float and was declared as `int64`:

```json
{
  "columns": [
    {
      "fingerprint": "261c581f7417247f915cb43be0c88e081e1aa4003024b10861c41075b6eca8bd",
      "has_nulls": false,
      "name": "order_id",
      "storage": "double",
      "type": "integer"
    },
    {
      "fingerprint": "03d32961d648127c2630fad23717617f4bab4c590574ae872a79dbf8212defd8",
      "has_nulls": false,
      "name": "amount",
      "scale": 2,
      "storage": "decimal128",
      "type": "decimal"
    },
    {
      "fingerprint": "3cc801ced93873c9c94a74f3caf5cffa743f55a5d0939081b27553144b1378ba",
      "has_nulls": true,
      "name": "paid_at",
      "storage": "timestamp[us]",
      "time_zone": "Europe/Paris",
      "type": "timestamp_aware"
    }
  ],
  "content_fingerprint": "bd51658d4156494e52b5aef8b95d459aba6a113194cf8fd5263002d952738ab2",
  "fingerprint_spec": 1,
  "name": "orders",
  "options": {
    "column_order": false,
    "index": null,
    "nan_is_null": true,
    "rounding": {},
    "row_order": false,
    "schema": {
      "order_id": "int64"
    }
  },
  "row_count": 3,
  "schema_fingerprint": "e5ebc31bf1023e7340e641150db6248cc48da8723d9495b70b5abef50f6e588a",
  "store_format": 1
}
```

| Key | Value |
|---|---|
| `columns` | One object per column, in table order |
| `content_fingerprint` | The [content fingerprint](fingerprint-spec.md#fingerprints), 64 lower-case hexadecimal digits |
| `fingerprint_spec` | The version of the [fingerprint specification](fingerprint-spec.md) the hashes follow |
| `name` | The [name](#snapshot-names) of the snapshot, the same as in the name of the file |
| `options` | The capture options, all of them, defaults included |
| `row_count` | The number of rows |
| `schema_fingerprint` | The [schema fingerprint](fingerprint-spec.md#fingerprints), written as the content fingerprint is |
| `store_format` | The version of this page |

### Columns

`type` and `fingerprint` describe the column as it was hashed, after the capture options. `storage`,
`scale` and `time_zone` describe it as it arrived, before them; none of the three is hashed.

| Key | Value |
|---|---|
| `fingerprint` | The [column fingerprint](fingerprint-spec.md#fingerprints); absent when column fingerprints are off |
| `has_nulls` | Whether at least one value was hashed as [missing](fingerprint-spec.md#missing-values); a NaN counts when `nan_is_null` is true |
| `name` | The name of the column |
| `scale` | The decimal scale; only on a column that arrived as a decimal |
| `storage` | The [name](#type-names) of the Arrow type, without the precision and scale of a decimal or the time zone of a timestamp |
| `time_zone` | The time zone, never a [file path](fingerprint-spec.md#logical-types); only on a column that arrived as a zone-aware timestamp |
| `type` | The [logical type](fingerprint-spec.md#logical-types) |

In `storage`, an encoded column is written with the type of its values: `dictionary<string>` or
`run_end_encoded<int64>`.

### Options

| Key | Value |
|---|---|
| `column_order` | Whether the order of the columns is hashed |
| `index` | For pandas, whether the index is data; `null` when the caller did not say |
| `nan_is_null` | Whether a NaN counts as missing |
| `rounding` | An object from column name to number of decimal places, 0 to 15 |
| `row_order` | Whether the order of the rows is hashed |
| `schema` | The declared schema: an object from column name to [type name](#type-names); `null` when there is none |

The declared schema holds names and types only. A dictionary or run-end encoded type is recorded as the
type of its values, because the encoding is not hashed.

### Type names

A type is written with Arrow's own name for it, so a baseline reads the same under every pyarrow
version:

- `null`, `bool`, `int8`, `int16`, `int32`, `int64`, `uint8`, `uint16`, `uint32`, `uint64`;
- `halffloat`, `float` and `double`, for `float16`, `float32` and `float64`;
- `string`, `large_string`, `string_view`, `binary`, `large_binary`, `binary_view`, and
  `fixed_size_binary[16]` with its width in bytes;
- `date32[day]`, `date64[ms]`, `time32[s]`, `time32[ms]`, `time64[us]`, `time64[ns]`;
- `timestamp[us]`, `timestamp[us, tz=Europe/Paris]` and `duration[us]`, with the unit `s`, `ms`, `us`
  or `ns`;
- `decimal32(9, 2)`, `decimal64(18, 2)`, `decimal128(38, 2)` and `decimal256(76, 2)`, with the
  precision and the scale.

## Frozen copy

One Parquet file per snapshot that asked for one. **It holds the data itself**, so `.gitignore` leaves it
out of version control; to commit a small one, delete the line `/frozen/`. It is replaced with its
baseline, and deleted when the new baseline has no copy.

The columns are those of the table, in table order, followed by one more:

| Column | Value |
|---|---|
| Each column of the table | The values after the conversions of the declared schema and before rounding |
| `icecrown.row_hash` | The [row hash](fingerprint-spec.md#cells-and-rows), 32 bytes, computed after all the capture options |

A NaN is stored as a NaN, also when it counts as missing. The exceptions are in columns with a declared
type, where a NaN that counts as missing is stored as a null if the declared type is not a float, or if
the column holds nothing but NaN and nulls.

A table that already has a column named `icecrown.row_hash` is refused. The rows are in table order. The
metadata of the table and of its columns is not stored. The bytes of the file depend on the pyarrow
version that wrote it, unlike those of a baseline.

Parquet does not hold every Arrow type. These are stored as another type with the same logical type, and
the copy is refused when that type cannot hold every value exactly:

| Arrow type | Stored as |
|---|---|
| A dictionary or run-end encoded type, with no type declared | The type of its values, with `large_string` for `string`, `large_binary` for `binary` and `double` for `halffloat` |
| `string_view`, `binary_view` | `large_string`, `large_binary` |
| `date64[ms]` | `date32[day]` |
| `time32[s]` | `time64[us]` |
| `timestamp[s]`, with or without a time zone | `timestamp[ms]`, with the same time zone |
| A decimal with a negative scale | `decimal256(76, 0)` |

Two types have no such replacement, and a copy with a column of either is refused:
`fixed_size_binary[0]`, and a decimal whose scale is larger than its precision.

A copy is checked each time it is read: the content fingerprint of its values, under the options of the
baseline, must be the one in the baseline, and its row hashes must be those of its rows. A copy left
behind by a branch switch or an interrupted `accept` is therefore reported, unless the two fingerprints
are equal.

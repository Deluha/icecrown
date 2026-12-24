# Fingerprint specification

Version 1. This page defines, byte by byte, how Project Icecrown turns a table into fingerprints, so
that another implementation can reproduce them. A change to anything here is a new specification
version; what that means for an existing baseline is in the
[compatibility promise](../compatibility.md#the-two-format-versions).

The fingerprint detects accidental change; its limits are in
[what the fingerprint does not promise](../compatibility.md#what-the-fingerprint-does-not-promise).

## Notation

- Every number is little-endian. `u8`, `u32` and `u64` are unsigned integers of 1, 4 and 8 bytes;
  `i64` is a signed, two's complement integer of 8 bytes.
- `H(label, data)` is BLAKE2b with a 32-byte digest, no key and no salt, whose *personalisation*
  parameter is the ASCII text `icecrown1.` followed by the label, padded with zero bytes to 16. The
  labels are `cell`, `row`, `order`, `column`, `schema` and `table`, so a hash of one kind is never
  the hash of another.
- `SUM(hashes)` reads each 32-byte hash as an unsigned integer, adds them modulo 2^256 and writes the
  result as 32 bytes.
- `NAME` is a column name: its length in bytes (`u32`), then the name in UTF-8.
- *Name order* sorts columns by the Unicode code points of their names, which is also the order of
  their UTF-8 bytes.

## Logical types

A column has one logical type. The value is hashed, never its storage: the width of an integer, the
unit of a timestamp and dictionary or run-end encoding make no difference.

| Tag | Logical type | Arrow types | Value bytes |
|---|---|---|---|
| 1 | `integer` | every signed and unsigned integer | `i64`; above 2^63 − 1, 9 bytes in two's complement |
| 2 | `float` | `float16`, `float32`, `float64` | The value widened exactly to IEEE 754 binary64, 8 bytes |
| 3 | `boolean` | `bool` | One byte, `00` or `01` |
| 4 | `string` | `string`, `large_string`, `string_view` | The UTF-8 bytes as stored |
| 5 | `binary` | `binary`, `large_binary`, `binary_view`, `fixed_size_binary` | The bytes as stored |
| 6 | `date` | `date32`, `date64` | Days since 1970-01-01, `i64` |
| 7 | `time` | `time32`, `time64` | Nanoseconds since midnight, `i64` |
| 8 | `timestamp` | `timestamp` without a time zone | Seconds since 1970-01-01 00:00:00, `i64`, then nanoseconds, `u32` |
| 9 | `timestamp_aware` | `timestamp` with a time zone | As tag 8, for the instant in UTC |
| 10 | `duration` | `duration` | Seconds, `i64`, then nanoseconds, `u32` |
| 11 | `decimal` | every decimal width | The number in ASCII, as below |
| 12 | `null` | `null` | None: every value is missing |

- **Floats.** `-0.0` becomes `0.0`. A NaN that is not [missing](#missing-values) becomes the one
  pattern `7ff8000000000000` (most significant byte first).
- **Strings.** No Unicode normalisation: `é` written as one code point and as two are different
  values.
- **Times.** A `time` that is negative, or of 24 hours or more, is accepted and hashed as the number it
  is.
- **Seconds and nanoseconds.** The seconds are rounded down, so the nanoseconds are always between 0
  and 999 999 999, also before 1970 and in a negative duration.
- **Decimals.** An optional `-`, the digits of the coefficient without leading or trailing zeros, `E`,
  and the exponent as a plain integer: `1.10` is `11E-1` and `100` is `1E2`. Zero is `0E0`.

These are refused:

- nested types, interval types and extension types. A column whose Arrow field has the metadata key
  `ARROW:extension:name` is of an extension type, whatever its type and values, because a reader that
  does not know the type gives the storage type and usually leaves the key. Where a reader leaves
  neither the type nor the key, the column is an ordinary one. The metadata of a declared schema is not
  read;
- a `timestamp`, in the table or declared, whose time zone is a file path: one that starts with `/` or
  `\`, or with an ASCII letter, a colon and then `/` or `\`. Any other time zone is accepted;
- a `date64` that is not a whole number of days;
- a `time` whose number of nanoseconds does not fit in `i64`;
- a value of 4 GiB or more;
- a column name that is duplicated or is not a string.

## Before hashing

The capture options act on a column in this order.

1. **Declared schema.** Where the schema names the column, its values are converted to the declared
   Arrow type, and the declared type's logical type is the one hashed. Only these conversions exist,
   and each must keep every value exactly:
   - to another storage type of the same logical type;
   - between `integer` and `float`;
   - from `integer` to `decimal`;
   - from `date` to `timestamp`, at midnight, and back;
   - from any type to any other when every value is missing.
2. **Rounding.** A `float` column can be rounded to N decimal places, N from 0 to 15. In binary64
   arithmetic, the value is multiplied by 10^N, rounded to the nearest integer with ties to even, and
   divided by 10^N. Where the product is not finite, the value is left as it is. This is not decimal
   rounding: 2.675 to 2 places is 2.68, because the product is exactly 267.5.

### Missing values

A null is a missing value, and so is a NaN unless the capture option `nan_is_null` is false. This
holds in the steps above too: a NaN that counts as missing becomes a missing integer.

## Cells and rows

| Part | Bytes |
|---|---|
| Cell with a value | `NAME`, tag (`u8`), length of the value bytes (`u32`), value bytes |
| Cell with a missing value | `NAME`, `00`, length zero (`u32`) |
| Row | The row's cells, in name order |

The lengths make the encoding unambiguous: two different rows never have the same bytes.

- Cell hash: `H("cell", cell)`.
- Row hash: `H("row", row)`.

## Fingerprints

- **Schema fingerprint**: `H("schema", …)` over each column's `NAME` and tag (`u8`), in name order; in
  table order when the capture option `column_order` is true. A time zone, a decimal scale and a
  storage type are not part of it.
- **Content fingerprint**: `H("table", …)` over these parts, in this order:

  | Part | Bytes |
  |---|---|
  | Mode: `01` when the capture option `row_order` is true, else `00` | 1 |
  | Number of rows (`u64`) | 8 |
  | Schema fingerprint | 32 |
  | Mode `00`: `SUM(row hashes)`. Mode `01`: `H("order", …)` over the row hashes in row order | 32 |

- **Column fingerprint**: `H("column", …)` over the column's `NAME`, its tag (`u8`), the number of rows
  (`u64`) and `SUM(cell hashes)`. It never depends on row order or on another column.

A sum keeps duplicates, so a repeated row changes the fingerprint, while the order of the rows does
not.

## Test vectors

### Value bytes

| Logical type | Value | Tag | Length | Value bytes |
|---|---|---|---|---|
| integer | 0 | 1 | 8 | `0000000000000000` |
| integer | 1 | 1 | 8 | `0100000000000000` |
| integer | -1 | 1 | 8 | `ffffffffffffffff` |
| integer | 9223372036854775807 | 1 | 8 | `ffffffffffffff7f` |
| integer | -9223372036854775808 | 1 | 8 | `0000000000000080` |
| integer | 9223372036854775808 | 1 | 9 | `000000000000008000` |
| integer | 18446744073709551615 | 1 | 9 | `ffffffffffffffff00` |
| float | 0.0 | 2 | 8 | `0000000000000000` |
| float | -0.0 | 2 | 8 | `0000000000000000` |
| float | 1.5 | 2 | 8 | `000000000000f83f` |
| float | 0.1 | 2 | 8 | `9a9999999999b93f` |
| float | 0.1 stored as float32 | 2 | 8 | `000000a09999b93f` |
| float | 5e-324 | 2 | 8 | `0100000000000000` |
| float | inf | 2 | 8 | `000000000000f07f` |
| float | -inf | 2 | 8 | `000000000000f0ff` |
| float | NaN, kept distinct | 2 | 8 | `000000000000f87f` |
| float | 2.675 rounded to 2 places | 2 | 8 | `713d0ad7a3700540` |
| float | 0.5 rounded to 0 places | 2 | 8 | `0000000000000000` |
| float | -0.4 rounded to 0 places | 2 | 8 | `0000000000000000` |
| float | 1e300 rounded to 15 places | 2 | 8 | `9c7500883ce4377e` |
| boolean | false | 3 | 1 | `00` |
| boolean | true | 3 | 1 | `01` |
| string | (empty) | 4 | 0 | |
| string | é (U+00E9) | 4 | 2 | `c3a9` |
| string | é (U+0065 U+0301) | 4 | 3 | `65cc81` |
| binary | (empty) | 5 | 0 | |
| binary | bytes 00 ff | 5 | 2 | `00ff` |
| date | 1970-01-01 | 6 | 8 | `0000000000000000` |
| date | 1969-12-31 | 6 | 8 | `ffffffffffffffff` |
| date | 9999-12-31 | 6 | 8 | `a0c02c0000000000` |
| time | 00:00:00 | 7 | 8 | `0000000000000000` |
| time | 23:59:59.999999999 | 7 | 8 | `ffff4e91944e0000` |
| time | 24:00:00 | 7 | 8 | `00004f91944e0000` |
| time | -1 second | 7 | 8 | `003665c4ffffffff` |
| timestamp | 1970-01-01 00:00:00 | 8 | 12 | `000000000000000000000000` |
| timestamp | 1969-12-31 23:59:59.999999999 | 8 | 12 | `ffffffffffffffffffc99a3b` |
| timestamp | 2026-12-23 09:30:00.123456 | 8 | 12 | `98942b6b0000000000ca5b07` |
| timestamp | 9999-12-31 23:59:59 | 8 | 12 | `7f41f4ff3a00000000000000` |
| timestamp_aware | 2026-12-23 09:30:00 UTC | 9 | 12 | `98942b6b0000000000000000` |
| timestamp_aware | 2026-12-23 10:30:00 Europe/Paris | 9 | 12 | `98942b6b0000000000000000` |
| duration | 0 | 10 | 12 | `000000000000000000000000` |
| duration | -1 millisecond | 10 | 12 | `ffffffffffffffffc0878b3b` |
| duration | 1 day | 10 | 12 | `805101000000000000000000` |
| decimal | 0.00 | 11 | 3 | `304530` |
| decimal | 1.10 | 11 | 5 | `3131452d31` |
| decimal | 100 | 11 | 3 | `314532` |
| decimal | -0.05 | 11 | 5 | `2d35452d32` |

### A table

Two columns, in this table order, and three rows:

| `name` (`string`) | `id` (`integer`) |
|---|---|
| `ann` | 1 |
| `bob` | 2 |
| missing | 2 |

| Item | Bytes |
|---|---|
| Cell `id` of row 1 | `02000000696401080000000100000000000000` |
| Cell `name` of row 1 | `040000006e616d650403000000616e6e` |
| Cell `name` of row 3 | `040000006e616d650000000000` |
| Row hash 1 | `c4a293b7d275c46dade67abd8e8cdf8c64944fd4ecb6e88cbdbbd4de1c29fe9c` |
| Row hash 2 | `ba10f45d537b0efdf94b6320528edc08081be782653d9e1a7818bed51ee39fd6` |
| Row hash 3 | `f651c0c8603c347451f9f6b2c6ca44d3ca7d7567795aeb4380c22d0199be1bd1` |
| Sum of the row hashes | `740548de862d07dff82bd590a7e50069372dacbecb4e72ebb596c0b5d4cab944` |
| Schema fingerprint | `5b5e8412526b7b194d8c7bd9c4d11aafffcb7539661352acdfc2c2c34152ae98` |
| Schema fingerprint, `column_order` | `f16a50987e78b9698c7ea34b5b9754cddf3afe3930aa25a76d7993a100bc2c16` |
| Content fingerprint | `94b26384674dd1002d625b72ec3faea8ff6130510e8293dcea4462e020c0c7fa` |
| Content fingerprint, `row_order` | `2023a90af0b5bdbbdf47672183faf0e9de7b9fd1e079b6bf41096b0468197b60` |
| Content fingerprint, `column_order` | `b1894f94cb1211da9d8f334363c3f4bb8a887584276d694121412ac240918e74` |
| Content fingerprint, `row_order` and `column_order` | `97659ab3f6e786841e1801cb85221c9f2598fa5d80004f1de57abd0b4ca27aff` |
| Column fingerprint of `id` | `3cb92c4f45c4e49a58706b2d29fa934cfd3f38831d42cf9c71300f55255c30aa` |
| Column fingerprint of `name` | `04ad9a65ad92c7b291215d8eacf5a9b2b3955cdfb80e16160f868b46b7266d30` |
| Content fingerprint of the same columns with no rows | `d8dec506ad765185539eed22a1a70fb8245d05602e8fcf5c4731e16853b9c0d3` |

## Prior art

- The [Universal Numerical Fingerprint](https://guides.dataverse.org/en/latest/developers/unf/)
  (UNF) of the Dataverse project canonicalises each value by its type before hashing. Its fingerprint
  depends on the order of the rows and not on that of the columns, and it rounds numbers to 7
  significant digits by default.
- [idhash](https://github.com/lissahyacinth/idhash-py) builds on UNF and adds up row hashes, so the
  order of the rows does not matter; it uses MurmurHash with 128 bits.
- [df-fingerprint](https://github.com/hjk612/df-fingerprint) names its canonical form of a pandas
  DataFrame, "df-canon", as a versioned specification and hashes it with SHA-256.
- [dfhash](https://github.com/audivir/dfhash) hashes tabular files, sorting the rows by every column
  so that their order does not matter.

This specification takes canonical bytes per value from UNF, the sum of row hashes from idhash and the
versioned canonical form from df-fingerprint. Unlike UNF, it hashes floats exactly unless asked to
round. It binds every cell to its column name and type.

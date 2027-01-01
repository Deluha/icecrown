# JSON report

Version 1. This page defines the JSON form of the results of `verify`, `diff` and a schema diff, which
`icecrown verify` and `icecrown diff` write with [`--format json`](../user-guide.md#reports). It is for
programs; the [compatibility rule](#compatibility) says what one can rely on.

The report is one object in ASCII: any other character is written as an escape such as `\u00e9`. Every
field below is always there, and null where the tables say so. No field holds a row hash, and one that holds
a cell value is null unless the report was asked to show values, with `--show-values`.

## Example

A verification of three orders. One came, two have another amount, and there is a new column:

```json
{
  "schema_version": 1,
  "icecrown_version": "0.1.0",
  "passed": false,
  "values_shown": true,
  "results": [
    {
      "check": "verify",
      "snapshot": "orders",
      "outcome": "drift",
      "passed": false,
      "error": null,
      "key": [
        "id"
      ],
      "rows": {
        "before": 3,
        "after": 4,
        "added": 1,
        "removed": 0,
        "changed": 2,
        "within_tolerance": 0
      },
      "columns": [
        {
          "name": "amount",
          "rows_changed": 2,
          "largest_move": 4.5,
          "unit": null,
          "moves": [
            {
              "key": {
                "id": "17"
              },
              "before": "10.0",
              "after": "14.5",
              "size": 4.5
            },
            {
              "key": {
                "id": "42"
              },
              "before": "3.0",
              "after": "3.5",
              "size": 0.5
            }
          ]
        }
      ],
      "keys": {
        "added": [
          {
            "id": "1001"
          }
        ],
        "removed": [],
        "changed": [
          {
            "id": "17"
          },
          {
            "id": "42"
          }
        ]
      },
      "findings": [
        {
          "kind": "added",
          "severity": "breaking",
          "column": "discount",
          "before": null,
          "after": "integer",
          "message": null
        },
        {
          "kind": "changed",
          "severity": "breaking",
          "column": "amount",
          "before": null,
          "after": null,
          "message": null
        }
      ]
    }
  ]
}
```

## The report

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | The version of this form, now 1 |
| `icecrown_version` | string | The version of Project Icecrown that wrote the report |
| `passed` | boolean | Whether every result passed, so that the [exit code](../user-guide.md#exit-codes) is 0 |
| `values_shown` | boolean | Whether the report was asked to show cell values |
| `results` | array | One object for each [result](#a-result). Without a name, `icecrown verify` gives one for each declared snapshot, in the order of the file |

## A result

| Field | Type | Meaning |
|---|---|---|
| `check` | string | `verify`, `diff` or `schema` |
| `snapshot` | string or null | The name of the snapshot; null when two references were compared |
| `outcome` | string | For `verify` `match`, `drift` or `error`, for `diff` `equal` or `different`, for `schema` `equal`, `compatible` or `breaking` |
| `passed` | boolean | Whether the [exit code](../user-guide.md#exit-codes) is 0, so a warning counts under `--strict` |
| `error` | object or null | The [error](#an-error) that ended the check; null unless `outcome` is `error` |
| `key` | array of strings | The names of the key columns; empty when no key matched the rows |
| `rows` | object or null | The [counts of rows](#rows); null for `schema` and for an error |
| `columns` | array | One object for each [changed column](#a-changed-column), in the order of the first side; empty when no key matched the rows |
| `keys` | object or null | The [keys of the rows that differ](#keys) |
| `findings` | array | One object for each [finding](#a-finding) |

### An error

A run of every snapshot [goes on after an error](../user-guide.md#all-snapshots-at-once) of one. The result of
that one has no rows, keys, columns or findings, and this object:

| Field | Type | Meaning |
|---|---|---|
| `exit_code` | integer | The [exit code](../user-guide.md#exit-codes) for this error |
| `message` | string | The message that went to standard error, without the name in front; a URL in it is not shown |

A run that names its snapshot writes no report when it ends in an error.

### Rows

Each count is an integer, or null when it is unknown. Only `before` and `after` are always known.

| Field | Meaning |
|---|---|
| `before` | The rows of the first side or of the baseline |
| `after` | The rows of the second side or of the verified table |
| `added` | The rows that only the second side has |
| `removed` | The rows that only the first side has |
| `changed` | The rows with the same key and another value; null when no key matched the rows |
| `within_tolerance` | The other rows with the same key that differ, all within the tolerances; null when no key matched the rows |

The last four are null when the rows were not compared, as in a verification without tolerances.

### A changed column

| Field | Type | Meaning |
|---|---|---|
| `name` | string | The name of the column |
| `rows_changed` | integer | The number of rows in which it changed |
| `largest_move` | number, string or null | The [size](#sizes) of the largest move |
| `unit` | string or null | `s`, for seconds, when the column is a timestamp; null for any other type |
| `moves` | array or null | The largest moves, the largest first; null unless values are shown |

A move has these fields:

| Field | Type | Meaning |
|---|---|---|
| `key` | object | The [value](#values) of each key column, by its name |
| `before` | string or null | The [value](#values) of the first side |
| `after` | string or null | The [value](#values) of the second side |
| `size` | number, string or null | The [size](#sizes) of the move |

### Sizes

The size of a move is the distance between the two values, for timestamps in seconds. An infinite one is the
string `Infinity`, because JSON has no such number. It is null for a type that is not a number or a
timestamp, and when one of the values is a null or a NaN. It is a 64-bit float with all its digits, so
`largest_move` tells more than in the other forms, also when values are not shown.

### Keys

Null unless values are shown, and when no key matched the rows. Otherwise an object with the arrays `added`,
`removed` and `changed`. Each entry holds the [value](#values) of each key column by its name, as the `key` of
a move does.

### A finding

The fields are those of a [`Finding`](../user-guide.md#findings) in Python, and `message` is its sentence.

| Field | Type | Meaning |
|---|---|---|
| `kind` | string | A value of `FindingKind` |
| `severity` | string | `breaking`, `warning` or `info` |
| `column` | string or null | The name of the column; null for the whole table |
| `before` | string or null | What was there before, such as a logical type; null if there is nothing to name |
| `after` | string or null | What is there now, in the same form |
| `message` | string or null | The finding in words; null when the other fields say it all |

A changed column is a finding of `verify` too. In a `diff` only `columns` names it.

## Values

A null is null. Every other value is a string, because a JSON number holds neither a NaN nor every 64-bit
integer:

| Logical type | Form | Example |
|---|---|---|
| integer | Its digits | `17` |
| float | The shortest text that gives the same 64-bit float; `nan`, `inf` and `-inf` | `10.0` |
| decimal | With the scale of the column; with an exponent when that is negative or the number tiny | `12.50`, `1.2E+3` |
| boolean | `true` or `false` | `true` |
| string | As it is; a byte that is not UTF-8 as `\xff` | `north` |
| binary | `0x` and hexadecimal digits | `0x00ff` |
| date | Year, month and day | `2024-10-04` |
| time | With the decimal places of its unit | `08:30:00.000` |
| timestamp | The same, after the date | `2024-10-04 08:30:00` |
| timestamp with a time zone | In UTC, with a `Z` | `2024-10-04 06:30:00Z` |
| duration | A count and its unit: `s`, `ms`, `us` or `ns` | `1500 ms` |

A 32-bit float is shown as the 64-bit float that it is compared as, so 0.1 is `0.10000000149011612`.
A date or a timestamp outside the years -32767 to 32767, or a time outside one day, is
`<value out of range: N>`, where N is its stored count.

## Bounds

- `columns` and `findings` hold every entry, and names are never cut.
- `moves` holds at most ten moves of a column.
- Each array of `keys` holds the first 100 keys. The counts in `rows` are those of all rows.
- A value of more than 300 characters, in a key too, loses its middle, where `[...]` then stands.

## Compatibility

`schema_version` rises when a field goes or changes its meaning. It stays when a field is added, or a new
word in `kind`, `check` or `outcome`, so a program has to ignore a field that it does not know and expect
other words. The wording of each `message` is for people and may change in any release.

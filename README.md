# data-cleaner

A small command-line tool that cleans messy CSV or JSON files and reports
exactly what it changed. It is meant for the kind of tabular data you get
from exports, spreadsheets, and scraped forms: padded whitespace, empty
rows, duplicate records, and numbers with currency symbols or thousands
separators stuck inside them.

Standard library only. No dependencies. Python 3.9+.

## Why

Cleaning the same kind of mess by hand is repetitive and error-prone, and
a one-off script usually leaves no record of what was changed. This tool
applies a fixed, documented set of steps and writes a report next to the
cleaned file, so every change is auditable.

## What it does

For each input file it applies these steps, in order:

1. Strips leading/trailing whitespace from headers and string values.
2. Drops rows that are empty after stripping.
3. Normalizes numeric cells that carry formatting noise:
   `"$1,234.50"` -> `1234.5`, `"1,000"` -> `1000`. Plain numbers such as
   `"12.5"` or `"50"` are left untouched (no noise to remove).
4. Removes exact duplicate rows (first occurrence kept). Because
   normalization happens before deduplication, formatting variants of the
   same record (`"$50"` vs `"50"`) collapse into one row.

It then writes the cleaned file and a plain-text report listing every
change and the missing-value counts of the cleaned output.

## How to run

```
python clean_data.py INPUT [-o OUTPUT] [-r REPORT] [--dry-run]
```

- `INPUT` — a `.csv` file (header row required) or a `.json` file
  containing a list of flat objects.
- `-o OUTPUT` — cleaned output path. Default: `<input stem>_cleaned.<ext>`.
- `-r REPORT` — report path. Default: `<input stem>_report.txt`.
- `--dry-run` — print the report without writing any files.

Exit codes: `0` success, `1` input/usage error, `2` write error.

### Example

```
python clean_data.py sample_data.csv
```

Input (`sample_data.csv`) contains padded headers, a padded name, an empty
row, two duplicate rows, `$99.50`, `"1,000"`, and `"2,500.75"`. Output
report (abridged):

```
DATA QUALITY REPORT
==================

Input:  sample_data.csv (CSV, 8 data rows)
Output: sample_data_cleaned.csv (CSV, 5 data rows)

CLEANING STEPS
-------------
- Whitespace stripped from 2 cells
- Empty rows removed: 1 (data rows 4)
- Duplicate rows removed: 2 — 3 (dup of 1), 7 (dup of 2)
- Numeric cells normalized: 4
    Price: '1,000' -> 1000
    Price: '$99.50' -> 99.5
    Price: '2,500.75' -> 2500.75

MISSING VALUES (cleaned output)
-------------------------------
- Age: 1 of 5 rows empty
- Email: 1 of 5 rows empty
- Phone: 1 of 5 rows empty
```

The cleaned CSV:

```
Name,Age,Email,Price,Phone
Alice,30,alice@example.com,1000,555-0100
Bob,25,,50,
Carol,41,carol@example.com,99.5,555-0103
Dave,,dave@example.com,12.5,555-0104
Eve,28,eve@example.com,2500.75,555-0105
```

## Edge cases and limitations

- **CSV** must have a header row. Empty or duplicate column names (after
  stripping) are rejected with a clear error. Files are read as UTF-8 (a
  BOM is tolerated).
- **JSON** must be a list of flat objects. Nested objects/arrays are
  rejected; `null` becomes an empty string. If one object has two keys
  that collide after stripping (`"a"` and `" a "`), the last value wins.
- Numeric normalization is deliberately conservative: only currency
  symbols (`$`, `€`, `£`) and strict thousands grouping (`1,234`) trigger
  it. Ambiguous values like `"12,34"` (possibly a decimal comma) are left
  alone rather than guessed.
- Duplicate detection compares cleaned values as strings; `True` and `1`
  are treated as different values.
- Only top-level files are processed; there is no recursion and no
  in-place editing (the original is never modified).

## Tests

```
python -m unittest test_clean_data -v
```

24 tests cover each cleaning step, the report contents, CSV/JSON loading
and validation, the CLI end to end, dry-run behavior, and exit codes.
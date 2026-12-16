#!/usr/bin/env python3
"""Clean a messy CSV or JSON file and produce a quality report.

Reads tabular data (CSV with a header row, or JSON as a list of flat
objects), applies a fixed set of safe cleaning steps, writes the cleaned
data, and writes a plain-text report describing every change and flag.

Cleaning steps (all logged in the report):
  1. Strip leading/trailing whitespace from headers and string values.
  2. Drop rows that are empty after stripping.
  3. Remove exact duplicate rows (first occurrence kept).
  4. Normalize numeric cells that carry formatting noise:
     currency symbols and thousands separators ("$1,234.50" -> 1234.5,
     "1,234" -> 1234). Plain numbers are left untouched.

Usage:
    python clean_data.py INPUT [-o OUTPUT] [-r REPORT] [--dry-run]

INPUT must be a .csv (header row required) or .json file. Defaults:
OUTPUT = <input stem>_cleaned.<ext>, REPORT = <input stem>_report.txt.

Exit codes: 0 = success, 1 = input/usage error, 2 = write error.
Standard library only. Python 3.9+.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

# Numeric cell patterns. A cell is normalized only when it carries noise:
# a currency symbol, or thousands separators in strict 3-digit groups.
_MONEY_RE = re.compile(r"^\s*[$\u20ac\u00a3]\s*(-?[\d,]+(?:\.\d+)?)\s*$")
_GROUPED_RE = re.compile(r"^\s*(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?)\s*$")

SCALAR_TYPES = (str, int, float, bool)


def load(path: Path) -> tuple[str, list[str], list[dict]]:
    """Load tabular data from a .csv or .json file.

    Returns (format, columns, rows). Columns are stripped of whitespace.
    Raises ValueError with a human-readable message on bad input.
    """
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            columns = [(name or "").strip() for name in fieldnames]
            raw_rows = [dict(row) for row in reader]
        if not columns:
            raise ValueError("CSV has no header row")
        if any(not name for name in columns):
            raise ValueError("CSV header contains an empty column name")
        if len(set(columns)) != len(columns):
            raise ValueError("CSV header contains duplicate column names after stripping")
        # Re-key rows with the stripped column names so that load() output
        # is internally consistent (columns and row keys match).
        rows: list[dict] = []
        for row in raw_rows:
            mapped: dict = {}
            for original, name in zip(fieldnames, columns):
                value = row.get(original)
                mapped[name] = "" if value is None else value
            rows.append(mapped)
        return "csv", columns, rows

    if suffix == ".json":
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, list):
            raise ValueError("JSON input must be a list of objects")
        columns: list[str] = []
        rows: list[dict] = []
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("JSON input must be a list of objects (got a %s)" % type(item).__name__)
            normalized: dict = {}
            for key, value in item.items():
                if not isinstance(value, SCALAR_TYPES) and value is not None:
                    raise ValueError(
                        "JSON value for %r is a %s; only flat scalars are supported"
                        % (key, type(value).__name__)
                    )
                # Strip key padding; on a collision within one object the
                # last value wins (documented limitation).
                name = key.strip()
                normalized[name] = value
                if name not in columns:
                    columns.append(name)
            rows.append(normalized)
        if not columns:
            raise ValueError("JSON list is empty")
        return "json", columns, rows

    raise ValueError(
        "unsupported input format %r (expected .csv or .json)" % (path.suffix or "(none)")
    )


def normalize_numeric(value: str):
    """Return the numeric value of a noisy numeric cell, else None.

    Only cells with a currency symbol or strict thousands grouping are
    converted, so "12.5" and "12,34" (ambiguous) are left alone.
    """
    text = value.strip()
    if not text:
        return None
    match = _MONEY_RE.match(text)
    if match:
        digits = match.group(1)
    else:
        match = _GROUPED_RE.match(text)
        if not match:
            return None
        digits = match.group(1)
    digits = digits.replace(",", "")
    if "." in digits:
        return float(digits)
    return int(digits)


_MISSING = object()


def clean(rows: list[dict], columns: list[str]) -> tuple[list[dict], dict]:
    """Apply the cleaning steps. Returns (cleaned_rows, stats).

    Column names are stripped in the output rows, so cleaned rows and the
    stats are keyed consistently even when the input columns carry padding.
    Row numbers in stats are 1-based data-row numbers (header excluded).
    """
    stats = {
        "rows_in": len(rows),
        "rows_out": 0,
        "cells_stripped": 0,
        "empty_dropped": 0,
        "empty_row_numbers": [],
        "dupes_removed": 0,
        "dupe_pairs": [],  # (duplicate row number, first-seen row number)
        "numerics_normalized": 0,
        "numeric_examples": [],  # up to 5: (column, old, new)
        "missing_per_column": {},
    }

    # Map each input column to its stripped output name.
    names = [c if isinstance(c, str) else str(c) for c in columns]
    stripped_names = [c.strip() for c in names]

    cleaned: list[dict] = []
    seen: dict[tuple, int] = {}

    for number, raw in enumerate(rows, start=1):
        row: dict = {}
        for original, name in zip(names, stripped_names):
            value = raw.get(original, _MISSING)
            if value is _MISSING and name != original:
                value = raw.get(name, _MISSING)
            if value is _MISSING or value is None:
                value = ""
            if isinstance(value, str):
                stripped = value.strip()
                if stripped != value:
                    stats["cells_stripped"] += 1
                value = stripped
            row[name] = value

        # Step 2: drop fully empty rows.
        if all(value == "" for value in row.values()):
            stats["empty_dropped"] += 1
            stats["empty_row_numbers"].append(number)
            continue

        # Step 4: normalize noisy numeric cells (before dedupe so that
        # "$50" and "50" collapse into one row).
        for name in stripped_names:
            value = row[name]
            if isinstance(value, str):
                numeric = normalize_numeric(value)
                if numeric is not None:
                    row[name] = numeric
                    stats["numerics_normalized"] += 1
                    if len(stats["numeric_examples"]) < 5:
                        stats["numeric_examples"].append((name, value, numeric))

        # Step 3: exact duplicates. The key stringifies values so that
        # formatting variants that normalize to the same number ("$50" vs
        # "50") collapse into one row.
        key = tuple(str(row[name]) for name in stripped_names)
        if key in seen:
            stats["dupes_removed"] += 1
            stats["dupe_pairs"].append((number, seen[key]))
            continue
        seen[key] = number
        cleaned.append(row)

    stats["rows_out"] = len(cleaned)

    # Missing-value counts on the cleaned output.
    for name in stripped_names:
        count = sum(1 for row in cleaned if row[name] == "")
        if count:
            stats["missing_per_column"][name] = count

    return cleaned, stats


def render_report(stats: dict, input_path: Path, output_path: Path,
                  fmt: str, dry_run: bool) -> str:
    """Render the plain-text quality report."""
    lines: list[str] = []
    lines.append("DATA QUALITY REPORT")
    lines.append("==================")
    lines.append("")
    lines.append("Input:  %s (%s, %d data rows)" % (input_path, fmt.upper(), stats["rows_in"]))
    lines.append("Output: %s (%s, %d data rows)" % (output_path, fmt.upper(), stats["rows_out"]))
    if dry_run:
        lines.append("Mode:   dry run (no files written)")
    lines.append("")

    lines.append("CLEANING STEPS")
    lines.append("-------------")
    lines.append("- Whitespace stripped from %d cells" % stats["cells_stripped"])
    if stats["empty_dropped"]:
        lines.append("- Empty rows removed: %d (data rows %s)"
                     % (stats["empty_dropped"], _fmt_numbers(stats["empty_row_numbers"])))
    if stats["dupes_removed"]:
        pairs = ", ".join("%d (dup of %d)" % (a, b) for a, b in stats["dupe_pairs"])
        lines.append("- Duplicate rows removed: %d — %s" % (stats["dupes_removed"], pairs))
    if stats["numerics_normalized"]:
        lines.append("- Numeric cells normalized: %d" % stats["numerics_normalized"])
        for column, old, new in stats["numeric_examples"]:
            lines.append('    %s: %r -> %r' % (column, old, new))
    if not any([stats["cells_stripped"], stats["empty_dropped"],
                stats["dupes_removed"], stats["numerics_normalized"]]):
        lines.append("- No changes needed")
    lines.append("")

    lines.append("MISSING VALUES (cleaned output)")
    lines.append("-------------------------------")
    if stats["missing_per_column"]:
        for column, count in stats["missing_per_column"].items():
            lines.append("- %s: %d of %d rows empty" % (column, count, stats["rows_out"]))
    else:
        lines.append("- None")
    lines.append("")

    lines.append("NOTES")
    lines.append("-----")
    lines.append("- Numeric normalization applies only to cells with currency symbols")
    lines.append("  or strict thousands grouping (e.g. \"$1,234.50\" -> 1234.5).")
    lines.append("- Duplicate detection compares cleaned values; first occurrence kept.")
    lines.append("- Values are not type-inferred beyond the numeric normalization above.")
    return "\n".join(lines)


def _fmt_numbers(numbers: list[int]) -> str:
    if not numbers:
        return "-"
    if len(numbers) == 1:
        return str(numbers[0])
    return ", ".join(str(n) for n in numbers[:-1]) + " and %d" % numbers[-1]


def write_outputs(rows: list[dict], columns: list[str], fmt: str,
                  output_path: Path, report_text: str, report_path: Path) -> None:
    """Write the cleaned data file and the report file."""
    if fmt == "csv":
        with open(output_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
    else:
        with open(output_path, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=2)
            handle.write("\n")
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write(report_text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clean a messy CSV/JSON file and produce a quality report.",
    )
    parser.add_argument("input", help="path to a .csv or .json file")
    parser.add_argument("-o", "--output", help="cleaned output path "
                        "(default: <input stem>_cleaned.<ext>)")
    parser.add_argument("-r", "--report", help="report path "
                        "(default: <input stem>_report.txt)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the report without writing any files")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    if not input_path.is_file():
        print("error: input file not found: %s" % input_path, file=sys.stderr)
        return 1

    try:
        fmt, columns, rows = load(input_path)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1

    cleaned, stats = clean(rows, columns)
    output_path = Path(args.output) if args.output else \
        input_path.with_name(input_path.stem + "_cleaned" + input_path.suffix)
    report_path = Path(args.report) if args.report else \
        input_path.with_name(input_path.stem + "_report.txt")

    report_text = render_report(stats, input_path, output_path, fmt, args.dry_run)

    if args.dry_run:
        print(report_text)
        return 0

    try:
        write_outputs(cleaned, columns, fmt, output_path, report_text, report_path)
    except OSError as exc:
        print("error: could not write output: %s" % exc, file=sys.stderr)
        return 2

    print(report_text)
    print()
    print("Wrote: %s" % output_path)
    print("Wrote: %s" % report_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
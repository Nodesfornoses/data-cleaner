"""Tests for clean_data.py. Run: python -m unittest test_clean_data -v"""
from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import clean_data as cd

SAMPLE_CSV = (
    "Name , Age,Email,Price,Phone\n"
    " Alice ,30,alice@example.com,\"1,000\",555-0100\n"
    "Bob,25,,50,\n"
    "Alice,30,alice@example.com,\"1,000\",555-0100\n"
    ",,,,\n"
    "Carol,41,carol@example.com,$99.50,555-0103\n"
    "Dave,,dave@example.com,12.5,555-0104\n"
    " Bob ,25,,50,\n"
    "Eve,28,eve@example.com,\"2,500.75\",555-0105\n"
)


def write_csv_file(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def write_json_file(directory: Path, name: str, data) -> Path:
    path = directory / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class NormalizeNumericTests(unittest.TestCase):
    def test_currency_and_grouping_are_normalized(self):
        self.assertEqual(cd.normalize_numeric("$50"), 50)
        self.assertEqual(cd.normalize_numeric("1,234"), 1234)
        self.assertEqual(cd.normalize_numeric("$1,234.50"), 1234.5)
        self.assertEqual(cd.normalize_numeric("\u20ac99"), 99)
        self.assertEqual(cd.normalize_numeric(" 1,000 "), 1000)

    def test_plain_numbers_are_left_alone(self):
        # No noise -> no normalization; the caller keeps the original string.
        self.assertIsNone(cd.normalize_numeric("50"))
        self.assertIsNone(cd.normalize_numeric("12.5"))
        self.assertIsNone(cd.normalize_numeric("-7"))

    def test_ambiguous_grouping_is_left_alone(self):
        # "12,34" is not strict 3-digit grouping (could be a decimal comma).
        self.assertIsNone(cd.normalize_numeric("12,34"))
        self.assertIsNone(cd.normalize_numeric("1,2345"))

    def test_non_numeric_is_left_alone(self):
        self.assertIsNone(cd.normalize_numeric(""))
        self.assertIsNone(cd.normalize_numeric("abc"))
        self.assertIsNone(cd.normalize_numeric("5 apples"))


class CleanTests(unittest.TestCase):
    def test_strips_whitespace_from_values(self):
        rows = [{" Name ": " Alice ", "Age": "30"}]
        cleaned, stats = cd.clean(rows, [" Name ", "Age"])
        self.assertEqual(cleaned[0]["Name"], "Alice")
        self.assertEqual(stats["cells_stripped"], 1)

    def test_drops_fully_empty_rows(self):
        rows = [{"A": "1"}, {"A": "", "B": ""}, {"A": "2"}]
        cleaned, stats = cd.clean(rows, ["A", "B"])
        self.assertEqual([r["A"] for r in cleaned], ["1", "2"])
        self.assertEqual(stats["empty_dropped"], 1)
        self.assertEqual(stats["empty_row_numbers"], [2])

    def test_removes_exact_duplicates_keeping_first(self):
        rows = [{"A": "x"}, {"A": "x"}, {"A": "y"}]
        cleaned, stats = cd.clean(rows, ["A"])
        self.assertEqual([r["A"] for r in cleaned], ["x", "y"])
        self.assertEqual(stats["dupes_removed"], 1)
        self.assertEqual(stats["dupe_pairs"], [(2, 1)])

    def test_whitespace_variant_collapses_after_strip(self):
        rows = [{"A": "x"}, {"A": " x "}]
        cleaned, stats = cd.clean(rows, ["A"])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(stats["dupes_removed"], 1)

    def test_formatting_variant_collapses_after_numeric_normalization(self):
        # "$50" and "50" normalize to the same value, so they are duplicates.
        rows = [{"Price": "$50"}, {"Price": "50"}]
        cleaned, stats = cd.clean(rows, ["Price"])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["Price"], 50)
        self.assertEqual(stats["dupes_removed"], 1)

    def test_missing_values_counted_on_output(self):
        rows = [{"A": "1", "B": ""}, {"A": "2", "B": ""}, {"A": "", "B": "3"}]
        cleaned, stats = cd.clean(rows, ["A", "B"])
        self.assertEqual(stats["missing_per_column"], {"B": 2, "A": 1})

    def test_none_values_treated_as_empty(self):
        rows = [{"A": None, "B": "x"}, {"A": "y", "B": "z"}]
        cleaned, stats = cd.clean(rows, ["A", "B"])
        self.assertEqual(cleaned[0]["A"], "")
        self.assertEqual(cleaned[0]["B"], "x")
        self.assertEqual(stats["missing_per_column"], {"A": 1})

    def test_stats_row_counts(self):
        rows = [{"A": "1"}, {"A": "2"}, {"A": "1"}]
        cleaned, stats = cd.clean(rows, ["A"])
        self.assertEqual(stats["rows_in"], 3)
        self.assertEqual(stats["rows_out"], 2)


class ReportTests(unittest.TestCase):
    def test_report_mentions_all_counts(self):
        rows = [{"A": " x ", "B": ""}, {"A": "x", "B": ""}, {"A": "", "B": ""}]
        cleaned, stats = cd.clean(rows, ["A", "B"])
        report = cd.render_report(stats, Path("in.csv"), Path("out.csv"), "csv", False)
        self.assertIn("DATA QUALITY REPORT", report)
        self.assertIn("CSV, 3 data rows", report)
        self.assertIn("CSV, 1 data rows", report)
        self.assertIn("Whitespace stripped from 1 cells", report)
        self.assertIn("Empty rows removed: 1", report)
        self.assertIn("Duplicate rows removed: 1", report)
        self.assertIn("B: 1 of 1 rows empty", report)

    def test_dry_run_marked_in_report(self):
        rows = [{"A": "1"}]
        cleaned, stats = cd.clean(rows, ["A"])
        report = cd.render_report(stats, Path("in.csv"), Path("out.csv"), "csv", True)
        self.assertIn("dry run", report)


class LoadTests(unittest.TestCase):
    def test_csv_header_stripped_and_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv_file(Path(tmp), "t.csv", " A ,B\n1,2\n")
            fmt, columns, rows = cd.load(path)
            self.assertEqual(fmt, "csv")
            self.assertEqual(columns, ["A", "B"])
            self.assertEqual(rows, [{"A": "1", "B": "2"}])

    def test_csv_empty_header_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_csv_file(Path(tmp), "t.csv", " A ,\n1,2\n")
            with self.assertRaises(ValueError):
                cd.load(path)

    def test_json_flat_objects_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json_file(Path(tmp), "t.json", [{"a": 1}, {"b": "x"}])
            fmt, columns, rows = cd.load(path)
            self.assertEqual(fmt, "json")
            self.assertEqual(columns, ["a", "b"])
            self.assertEqual(len(rows), 2)

    def test_json_nested_value_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json_file(Path(tmp), "t.json", [{"a": {"b": 1}}])
            with self.assertRaises(ValueError):
                cd.load(path)

    def test_unsupported_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.txt"
            path.write_text("hello", encoding="utf-8")
            with self.assertRaises(ValueError):
                cd.load(path)


class MainTests(unittest.TestCase):
    def test_csv_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = write_csv_file(directory, "in.csv", SAMPLE_CSV)
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cd.main([str(source)])
            self.assertEqual(code, 0)

            cleaned_path = directory / "in_cleaned.csv"
            report_path = directory / "in_report.txt"
            self.assertTrue(cleaned_path.is_file())
            self.assertTrue(report_path.is_file())

            with open(cleaned_path, newline="", encoding="utf-8") as handle:
                cleaned_rows = list(csv.DictReader(handle))
            self.assertEqual(len(cleaned_rows), 5)
            self.assertEqual(cleaned_rows[0]["Name"], "Alice")
            self.assertEqual(cleaned_rows[0]["Price"], "1000")
            self.assertEqual(cleaned_rows[2]["Price"], "99.5")
            self.assertEqual(cleaned_rows[4]["Price"], "2500.75")

            report = report_path.read_text(encoding="utf-8")
            self.assertIn("Duplicate rows removed: 2", report)
            self.assertIn("Empty rows removed: 1", report)
            # Normalization runs before dedupe, so cells in rows later
            # removed as duplicates are counted too: rows 1, 3, 5, 8.
            self.assertIn("Numeric cells normalized: 4", report)

    def test_json_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = write_json_file(directory, "in.json", [
                {"Name": " Alice ", "Price": "$1,234.50"},
                {"Name": "Alice", "Price": 1234.5},
                {"Name": "Bob", "Price": None},
            ])
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cd.main([str(source)])
            self.assertEqual(code, 0)

            cleaned = json.loads((directory / "in_cleaned.json").read_text(encoding="utf-8"))
            self.assertEqual(len(cleaned), 2)
            self.assertEqual(cleaned[0]["Name"], "Alice")
            self.assertEqual(cleaned[0]["Price"], 1234.5)
            self.assertEqual(cleaned[1]["Price"], "")

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = write_csv_file(directory, "in.csv", SAMPLE_CSV)
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cd.main([str(source), "--dry-run"])
            self.assertEqual(code, 0)
            self.assertFalse((directory / "in_cleaned.csv").exists())
            self.assertFalse((directory / "in_report.txt").exists())
            self.assertIn("dry run", buffer.getvalue())

    def test_missing_input_file_exits_1(self):
        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            code = cd.main([str(Path(tmp) / "nope.csv")])
        self.assertEqual(code, 1)

    def test_bad_json_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "in.json"
            path.write_text('{"not": "a list"}', encoding="utf-8")
            code = cd.main([str(path)])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
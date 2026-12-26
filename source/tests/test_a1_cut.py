"""Check the A1 cut against hand-calculated examples, end to end with A0 as the reference."""

import csv
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source/data/preprocessing"))
sys.path.insert(0, str(ROOT / "source/data/analysis"))
import a0_profile as a0
import a1_cut as a1

DAY = 86400
HEADER = "user_id:token\ttracks_id:token\ttimestamp:float\n"
SETTINGS = {"source": "unused", "member": "unused", "protocol_sha256": "test", "end_date": "2012-05-31",
            "lengths": [5, 7], "range_start": "2005-02-14", "range_end": "2014-09-02"}


def at(day, seconds=0):
    return a1.midnight(dt.date.fromisoformat(day)) + seconds


def body(rows):
    return (HEADER + "".join(f"{u}\t{i}\t{float(t)}\n" for u, i, t in rows)).encode()


ROWS = [
    ("001", "x", at("2012-05-25")),            # first second of the 7-day window
    ("001", "x", at("2012-05-27", 10)),        # first listen of the same pair inside the 5-day window
    ("001", "x", at("2012-05-30")),
    ("002", "y", at("2012-05-31", DAY - 1)),   # last second of the end date
    ("002", "z", at("2012-06-01")),            # one second later: outside
    ("002", "z", at("2012-05-24", DAY - 1)),   # one second before the 7-day window
    ("003", "x", at("2012-05-27")),            # first second of the 5-day window
    ("003", "x", at("2033-01-01")),            # outside the plausible range
    ("003", "y", 0),                           # outside the plausible range
]


class CutTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=ROOT / "datasets/intermediate")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.raw = self.root / "raw.inter"
        self.raw.write_bytes(body(ROWS))
        a0.run(self.raw, "unused", self.root / "a0", a0.read_protocol(), batch_rows=2)

    def cut(self, name="a1", source=None, **kwargs):
        kwargs.setdefault("a0_dir", self.root / "a0")
        kwargs.setdefault("batch_rows", 2)
        output = self.root / name
        return output, a1.run(source or self.raw, "unused", output, SETTINGS, **kwargs)

    def pairs(self, output, days):
        with (output / f"pairs_{days}d.csv").open(newline="", encoding="utf-8") as stream:
            return [(r["user_id"], r["item_id"], float(r["ts"])) for r in csv.DictReader(stream)]

    def test_windows_use_the_earliest_listen_inside_each_window(self):
        output, manifest = self.cut()
        self.assertEqual(self.pairs(output, 7), [
            ("001", "x", at("2012-05-25")), ("003", "x", at("2012-05-27")),
            ("002", "y", at("2012-05-31", DAY - 1))])
        self.assertEqual(self.pairs(output, 5), [
            ("003", "x", at("2012-05-27")), ("001", "x", at("2012-05-27", 10)),
            ("002", "y", at("2012-05-31", DAY - 1))])
        self.assertEqual([(w["days"], w["start_date"], w["events"], w["pairs"]) for w in manifest["windows"]],
                         [(5, "2012-05-27", 4, 3), (7, "2012-05-25", 5, 3)])
        self.assertEqual((manifest["data_rows"], manifest["out_of_range_rows"]), (len(ROWS), 2))
        self.assertTrue(manifest["checked_against_a0"])
        for window in manifest["windows"]:
            self.assertEqual(window["sha256"], a0.file_hash(output / window["file"]))

    def test_batch_size_does_not_change_the_files(self):
        _, small = self.cut("small", batch_rows=1)
        _, large = self.cut("large", batch_rows=100)
        self.assertEqual([w["sha256"] for w in small["windows"]], [w["sha256"] for w in large["windows"]])

    def test_a_different_raw_file_is_refused_and_leaves_no_window(self):
        other = self.root / "other.inter"
        other.write_bytes(body(ROWS[:-1]))
        with self.assertRaisesRegex(ValueError, "not the one A0 profiled"):
            self.cut("bad", source=other)
        self.assertEqual(list((self.root / "bad").glob("pairs_*")), [])
        status = json.loads((self.root / "bad/run_status.json").read_text())
        self.assertEqual(status["status"], "failed")

    def test_full_run_needs_a0_and_a_sample_is_labelled(self):
        with self.assertRaisesRegex(ValueError, "--a0-dir"):
            self.cut("none", a0_dir=None)
        _, manifest = self.cut("sample", a0_dir=None, max_rows=3)
        self.assertEqual((manifest["scope"], manifest["data_rows"], manifest["checked_against_a0"]),
                         ("sample", 3, False))

    def test_malformed_row_stops_the_run(self):
        broken = self.root / "broken.inter"
        broken.write_bytes(body(ROWS) + b"001\tx\n")
        with self.assertRaises(ValueError):
            self.cut("broken", source=broken)

    def test_settings_come_from_the_protocol(self):
        settings = a1.read_settings()
        self.assertEqual((settings["end_date"], settings["lengths"]), ("2012-05-31", [5, 7, 10, 14]))
        self.assertEqual((settings["range_start"], settings["range_end"]), ("2005-02-14", "2014-09-02"))


if __name__ == "__main__":
    unittest.main()

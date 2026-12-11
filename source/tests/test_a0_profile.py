"""Check A0 counts against hand-calculated examples, including chunk boundaries."""

import csv
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source/data/analysis"))
import a0_profile as a0
from remote_zip import HTTPRangeFile


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=ROOT / "datasets/intermediate")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)

    def profile(self, body, **kwargs):
        path = self.root / "raw.inter"
        path.write_bytes(body)
        output = self.root / "reports"
        summary = a0.run(path, "unused", output, a0.read_protocol(), batch_rows=2, **kwargs)
        return output, summary

    def test_exact_global_counts_errors_utc_and_hash(self):
        # The pair's first input row is on day 3, but its earliest listen is on day 1.
        body = (b"user_id:token\ttracks_id:token\ttimestamp:float\r\n"
                b"001\tx\t172800\r\n001\tx\t0\r\n002\tx\t86400\r\n"
                b"001\ty\t86400\r\n001\tx\t86400\r\n001\tx\t86400\r\n"
                b"002\ty\t-0.5\r\n002\ty\t-0.0000001\r\n"
                b"bad\trow\r\n\tx\t0\r\nu\ti\tNaN\r\nu\ti\tinf\r\n"
                b"u\ti\t1e300\r\nu\ti\tnonsense\r\n\xff\ti\t0\r\n")
        output, summary = self.profile(body)
        with (output / "daily_stats.csv").open(newline="", encoding="utf-8") as stream:
            days = list(csv.DictReader(stream))
        self.assertEqual(days, [
            {"day": "1969-12-31", "listens": "2", "active_users": "1", "distinct_items": "1", "new_pairs": "1"},
            {"day": "1970-01-01", "listens": "1", "active_users": "1", "distinct_items": "1", "new_pairs": "1"},
            {"day": "1970-01-02", "listens": "4", "active_users": "2", "distinct_items": "2", "new_pairs": "2"},
            {"day": "1970-01-03", "listens": "1", "active_users": "1", "distinct_items": "1", "new_pairs": "0"},
        ])
        self.assertEqual((summary["data_rows"], summary["valid_rows"], summary["pairs"]), (15, 8, 4))
        self.assertEqual(summary["errors"], {"column_count": 1, "missing_id": 1, "invalid_timestamp": 3,
                                             "unsupported_timestamp": 1, "invalid_utf8": 1})
        with (output / "user_periods.csv").open(newline="", encoding="utf-8") as stream:
            users = {row["user_id"]: row for row in csv.DictReader(stream)}
        self.assertEqual((float(users["001"]["first_ts"]), float(users["001"]["last_ts"])), (0, 172800))
        self.assertEqual(float(users["002"]["first_ts"]), -0.5)
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertEqual(manifest["raw_file_sha256"], hashlib.sha256(body).hexdigest())
        self.assertIsNone(manifest["prefix_sha256"])
        for name, digest in manifest["reports"].items():
            self.assertEqual(a0.file_hash(output / name), digest)
        with a0.duckdb.connect() as db:
            self.assertEqual(db.execute("SELECT sum(listens) FROM read_parquet(?)",
                                       [str(output / "timestamp_counts.parquet")]).fetchone()[0], 8)
        self.assertFalse(list(output.glob("_work_*")))

    def test_sample_is_labeled_and_hashes_only_consumed_bytes(self):
        lines = [b"user_id:token\ttracks_id:token\ttimestamp:float\n", b"u\ti\t0\n", b"u\ti\t86400\n"]
        output, summary = self.profile(b"".join(lines), max_rows=1)
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertEqual(summary["scope"], "sample")
        self.assertIsNone(manifest["raw_file_sha256"])
        self.assertEqual(manifest["prefix_sha256"], hashlib.sha256(b"".join(lines[:2])).hexdigest())
        with self.assertRaises(FileExistsError):
            a0.run(self.root / "raw.inter", "", output, a0.read_protocol())

    def test_future_timestamps_are_kept_without_a_plausibility_filter(self):
        output, summary = self.profile(b"user_id:token\ttracks_id:token\ttimestamp:float\nu\ti\t2000000000\n")
        self.assertEqual(summary["valid_rows"], 1)
        report = json.loads((output / "timestamp_report.json").read_text())
        self.assertEqual(report["max_timestamp"], 2000000000)
        self.assertIsNone(report["plausible_range"])
        self.assertIsNone(report["out_of_range_rows"])

    def test_header_only_and_all_invalid_inputs(self):
        for index, tail in enumerate([b"", b"bad\n"]):
            source = self.root / f"input{index}.inter"
            source.write_bytes(b"user_id:token\ttracks_id:token\ttimestamp:float\n" + tail)
            summary = a0.run(source, "", self.root / str(index), a0.read_protocol())
            self.assertEqual((summary["valid_rows"], summary["pairs"]), (0, 0))

    def test_corrupt_zip_fails_without_a_success_manifest(self):
        source, output = self.root / "bad.zip", self.root / "failed"
        with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("raw.inter", b"user_id:token\ttracks_id:token\ttimestamp:float\nu\ti\t0\n")
        data = bytearray(source.read_bytes())
        data[30 + len("raw.inter") + 5] ^= 1
        source.write_bytes(data)
        with self.assertRaises(zipfile.BadZipFile):
            a0.run(source, "raw.inter", output, a0.read_protocol())
        self.assertFalse((output / "manifest.json").exists())
        self.assertEqual(json.loads((output / "run_status.json").read_text())["status"], "failed")
        self.assertFalse(list(output.glob("_work_*")))

    def test_protocol_changes_do_not_silently_use_stale_rules(self):
        path = self.root / "protocol.md"
        text = (ROOT / "knowledge/protocol.md").read_text(encoding="utf-8")
        path.write_text(text.replace("| A0 day timezone | UTC |", "| A0 day timezone | Asia/Ho_Chi_Minh |"), encoding="utf-8")
        with self.assertRaises(ValueError):
            a0.read_protocol(path)


class RangeTests(unittest.TestCase):
    def test_remote_zip_can_seek_and_read_without_a_full_download(self):
        # A small fake HTTP server is enough to check range offsets and cache boundaries.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("raw.inter", b"header\nu\ti\t0\n" * 100)
        payload = buffer.getvalue()
        requests = []

        def serve(request, **kwargs):
            start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
            requests.append((start, end))
            response = io.BytesIO(payload[start:end + 1])
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{end}/{len(payload)}", "ETag": '"fixed"'}
            return response

        with patch("urllib.request.urlopen", side_effect=serve):
            with HTTPRangeFile("https://example.test/data.zip", block_bytes=16) as remote:
                with zipfile.ZipFile(remote) as archive:
                    self.assertEqual(archive.read("raw.inter"), b"header\nu\ti\t0\n" * 100)
        self.assertTrue(all(end - start + 1 <= 16 for start, end in requests))

    def test_non_range_response_is_rejected(self):
        response = io.BytesIO(b"login page")
        response.status, response.headers = 200, {}
        with patch("urllib.request.urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "HTTP Range"):
                HTTPRangeFile("https://example.test/data.zip")

    def test_short_range_is_retried_without_duplicate_bytes(self):
        calls = []

        def serve(request, **kwargs):
            start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
            calls.append((start, end))
            body = b"abcd"[start:end + 1]
            response = io.BytesIO(body[:1] if len(calls) == 2 else body)
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{end}/4", "ETag": '"fixed"'}
            return response

        with patch("urllib.request.urlopen", side_effect=serve), patch("remote_zip.time.sleep"):
            with HTTPRangeFile("https://example.test/data.zip", block_bytes=4) as remote:
                self.assertEqual(remote.read(4), b"abcd")
        self.assertEqual(calls, [(0, 0), (0, 3), (0, 3)])

    def test_source_revision_changes_are_rejected(self):
        calls = []

        def serve(request, **kwargs):
            start, end = map(int, request.headers["Range"].removeprefix("bytes=").split("-"))
            calls.append((start, end))
            response = io.BytesIO(b"abcd"[start:end + 1])
            response.status = 206
            response.headers = {"Content-Range": f"bytes {start}-{end}/4", "ETag": str(len(calls))}
            return response

        with patch("urllib.request.urlopen", side_effect=serve):
            with HTTPRangeFile("https://example.test/data.zip", block_bytes=4) as remote:
                with self.assertRaisesRegex(ValueError, "revision changed"):
                    remote.read(4)


if __name__ == "__main__":
    unittest.main()

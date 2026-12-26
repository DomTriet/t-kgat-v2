"""Cut the A1 time windows from the raw LFM-1b interaction file (knowledge/protocol.md, section 2).

One streaming pass. For every window length N that ends on the protocol's end date, the pair timestamp is the earliest
listen of the (user, item) pair inside that window. The events of the longest window are kept from the raw stream and each
window is aggregated from those raw events, never from a longer window's pairs. No k-core, split or cold-start filtering
(that is A3).

A full run is checked against the A0 reports: same raw file (SHA-256), same number of events outside the plausible range,
and the same number of listens in every window. If a check fails, no window file is left behind.
"""

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
from contextlib import ExitStack
from itertools import islice
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time

import duckdb
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "analysis"))
import a0_profile as a0  # noqa: E402  (shared source reader, hashing and repository paths)


ROOT = a0.ROOT
COLUMNS = ["user_id", "item_id", "ts"]


def read_settings(path=ROOT / "knowledge/protocol.md"):
    """Window end date, lengths and plausible range come from the protocol, never from the command line."""
    base = a0.read_protocol(path)
    rows = {cells[1].strip(): cells[2].strip()
            for line in Path(path).read_text(encoding="utf-8").splitlines() if line.startswith("|")
            for cells in [line.split("|")] if len(cells) > 3}
    end = re.match(r"(\d{4}-\d{2}-\d{2})\b", rows.get("Window end date", ""))
    lengths = re.match(r"(\d+(?:, \d+)*);", rows.get("Window length N", ""))
    plausible = re.match(r"(\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2}) UTC",
                         rows.get("A0 settings: plausible timestamp range, density, abrupt change, "
                                  "collection coverage, minimum size", ""))
    if not (end and lengths and plausible):
        raise ValueError("Window end date, window lengths or plausible range is not set in the protocol")
    return {
        "source": base["source"], "member": base["member"], "protocol_sha256": base["protocol_sha256"],
        "end_date": end[1], "lengths": [int(n) for n in lengths[1].split(", ")],
        "range_start": plausible[1], "range_end": plausible[2],
    }


def midnight(day):
    """Epoch seconds of 00:00 UTC on a date."""
    return (day - dt.date(1970, 1, 1)).days * 86400


class HashingReader(io.RawIOBase):
    """Pass bytes through while hashing and counting them."""

    def __init__(self, stream):
        super().__init__()
        self.stream, self.digest, self.count = stream, hashlib.sha256(), 0

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.stream.read(len(buffer))
        buffer[:len(data)] = data
        self.digest.update(data)
        self.count += len(data)
        return len(data)


def scan(stream, db, settings, batch_rows, max_rows):
    end = dt.date.fromisoformat(settings["end_date"])
    start = midnight(end - dt.timedelta(days=max(settings["lengths"]) - 1))
    stop = midnight(end) + 86400
    low = midnight(dt.date.fromisoformat(settings["range_start"]))
    high = midnight(dt.date.fromisoformat(settings["range_end"])) + 86400
    if not low <= start < stop <= high:
        raise ValueError("The windows must lie inside the plausible timestamp range")

    reader = HashingReader(stream)
    buffered = io.BufferedReader(reader, buffer_size=8 * 1024**2)
    header = buffered.readline()
    if header.decode("utf-8-sig").rstrip("\r\n").split("\t") != a0.HEADER:
        raise ValueError(f"Unexpected header; expected {a0.HEADER}")
    source = io.BytesIO(b"".join(islice(buffered, max_rows))) if max_rows else buffered
    chunks = pd.read_csv(source, sep="\t", header=None, names=COLUMNS, index_col=False, quoting=csv.QUOTE_NONE,
                         dtype={"user_id": str, "item_id": str, "ts": "float64"}, chunksize=batch_rows,
                         keep_default_na=False, na_values={"ts": [""]})

    db.execute("CREATE TABLE events (user_id VARCHAR, item_id VARCHAR, ts DOUBLE)")
    rows = out_of_range = 0
    last_progress = began = time.monotonic()
    for chunk in chunks:
        # A full run is also pinned to the A0 file by SHA-256; these checks catch a broken row early.
        if chunk["ts"].isna().any() or not chunk["ts"].abs().lt(float("inf")).all() \
                or (chunk["user_id"].fillna("") == "").any() or (chunk["item_id"].fillna("") == "").any():
            raise ValueError(f"Malformed row near data row {rows + 1:,}")
        rows += len(chunk)
        out_of_range += int(((chunk["ts"] < low) | (chunk["ts"] >= high)).sum())
        kept = chunk[(chunk["ts"] >= start) & (chunk["ts"] < stop)]
        if len(kept):
            db.register("incoming", kept)
            db.execute("INSERT INTO events SELECT user_id, item_id, ts FROM incoming")
            db.unregister("incoming")
        if time.monotonic() - last_progress >= 30:
            print(f"Scanned {rows:,} rows | {time.monotonic() - began:.0f}s", flush=True)
            last_progress = time.monotonic()
    return {"data_rows": rows, "out_of_range_rows": out_of_range, "raw_bytes_processed": reader.count,
            "processed_bytes_sha256": reader.digest.hexdigest(), "scan_seconds": time.monotonic() - began}


def read_a0(a0_dir):
    a0_dir = Path(a0_dir)
    manifest = json.loads((a0_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("scope") != "full":
        raise ValueError("The A0 reference must be a full profile, not a sample")
    daily_path = a0_dir / "daily_stats.csv"
    if a0.file_hash(daily_path) != manifest["reports"]["daily_stats.csv"]:
        raise ValueError("A0 daily_stats.csv does not match its manifest")
    with daily_path.open(newline="", encoding="utf-8") as stream:
        daily = {dt.date.fromisoformat(r["day"]): (int(r["listens"]), int(r["new_pairs"]))
                 for r in csv.DictReader(stream)}
    return manifest["raw_file_sha256"], daily


def cut_windows(db, work, settings):
    end = dt.date.fromisoformat(settings["end_date"])
    windows = []
    for days in sorted(settings["lengths"]):
        first_day = end - dt.timedelta(days=days - 1)
        start = midnight(first_day)
        events = db.execute("SELECT count(*) FROM events WHERE ts >= ?", [start]).fetchone()[0]
        db.execute("CREATE OR REPLACE TABLE window_pairs AS SELECT user_id, item_id, min(ts) AS ts "
                   "FROM events WHERE ts >= ? GROUP BY user_id, item_id", [start])
        pairs, users, items, low, high = db.execute(
            "SELECT count(*), count(DISTINCT user_id), count(DISTINCT item_id), min(ts), max(ts) "
            "FROM window_pairs").fetchone()
        path = work / f"pairs_{days}d.csv"
        db.execute("COPY (SELECT user_id, item_id, ts FROM window_pairs ORDER BY ts, user_id, item_id) "
                   "TO ? (FORMAT CSV, HEADER true)", [str(path)])
        windows.append({"days": days, "start_date": first_day.isoformat(), "end_date": end.isoformat(),
                        "events": events, "pairs": pairs, "users": users, "items": items,
                        "min_ts": low, "max_ts": high, "file": path.name, "sha256": a0.file_hash(path)})
    return windows


def check_against_a0(summary, windows, settings, reference):
    raw_sha256, daily = reference
    if summary["processed_bytes_sha256"] != raw_sha256:
        raise ValueError("The raw file is not the one A0 profiled (SHA-256 differs)")
    low = dt.date.fromisoformat(settings["range_start"])
    high = dt.date.fromisoformat(settings["range_end"])
    outside = sum(listens for day, (listens, _) in daily.items() if not low <= day <= high)
    if summary["out_of_range_rows"] != outside:
        raise ValueError(f"Rows outside the plausible range: {summary['out_of_range_rows']} here, {outside} in A0")
    for window in windows:
        first = dt.date.fromisoformat(window["start_date"])
        span = [daily.get(first + dt.timedelta(days=i), (0, 0)) for i in range(window["days"])]
        listens, new_pairs = sum(s[0] for s in span), sum(s[1] for s in span)
        if window["events"] != listens:
            raise ValueError(f"{window['days']}-day window: {window['events']} listens here, {listens} in A0")
        if window["pairs"] < new_pairs:
            raise ValueError(f"{window['days']}-day window: fewer pairs than the A0 lower bound")


def run(source, member, output, settings, a0_dir=None, batch_rows=2_000_000, max_rows=None, memory_limit="4GB"):
    if batch_rows <= 0 or (max_rows is not None and max_rows <= 0):
        raise ValueError("Batch size and sample row limit must be positive")
    if max_rows is None and a0_dir is None:
        raise ValueError("A full run needs the A0 reports to check against (--a0-dir)")
    output = Path(output).resolve()
    if not output.is_relative_to(ROOT / "datasets"):
        raise ValueError("Generated outputs must stay under the repository's datasets directory")
    output.mkdir(parents=True, exist_ok=True)
    names = [f"pairs_{n}d.csv" for n in settings["lengths"]] + ["manifest.json"]
    if any((output / name).exists() for name in names):
        raise FileExistsError("Output already contains A1 files; choose a new --output directory")
    reference = read_a0(a0_dir) if max_rows is None else None
    began = time.monotonic()
    a0.write_json(output / "run_status.json", {"status": "running"})
    try:
        with tempfile.TemporaryDirectory(prefix="_work_", dir=output) as work_name, ExitStack() as stack:
            work = Path(work_name)
            db = stack.enter_context(duckdb.connect(str(work / "events.duckdb")))
            db.execute("SET memory_limit = ?", [memory_limit])
            db.execute("SET temp_directory = ?", [str(work / "spill")])
            stream, metadata = a0.open_interactions(stack, str(source), member)
            summary = scan(stream, db, settings, batch_rows, max_rows)
            if max_rows is None and summary["raw_bytes_processed"] != metadata["interaction_bytes"]:
                raise ValueError("Full scan did not consume the expected uncompressed size")
            windows = cut_windows(db, work, settings)
            if max_rows is None:
                check_against_a0(summary, windows, settings, reference)
            for window in windows:
                (work / window["file"]).replace(output / window["file"])
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        manifest = {
            "scope": "full" if max_rows is None else "sample", "source": metadata, "settings": settings,
            **summary, "windows": windows, "checked_against_a0": max_rows is None,
            "commit": revision.stdout.strip(), "script_sha256": a0.file_hash(Path(__file__)),
            "versions": {"python": platform.python_version(), "duckdb": duckdb.__version__, "pandas": pd.__version__},
            "total_seconds": time.monotonic() - began,
        }
        a0.write_json(output / "manifest.json", manifest)
        a0.write_json(output / "run_status.json", {"status": "complete", "scope": manifest["scope"]})
    except BaseException as error:
        a0.write_json(output / "run_status.json", {"status": "failed", "error": f"{type(error).__name__}: {error}"})
        raise
    for window in windows:
        print(f"{window['days']:>2} days from {window['start_date']}: {window['events']:,} listens, "
              f"{window['pairs']:,} pairs, {window['users']:,} users, {window['items']:,} items", flush=True)
    return manifest


def main():
    settings = read_settings()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default=settings["source"], help="Drive file URL, range-capable ZIP URL, local ZIP or raw file")
    parser.add_argument("--member", default=settings["member"], help="Raw interaction member inside the ZIP")
    parser.add_argument("--a0-dir", type=Path, help="Folder with the full A0 manifest.json and daily_stats.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "datasets/intermediate/a1")
    parser.add_argument("--max-rows", type=int, help="Read a prefix only, to test the setup; output is labeled a sample")
    parser.add_argument("--batch-rows", type=int, default=2_000_000)
    parser.add_argument("--memory-limit", default="4GB", help="DuckDB memory budget; it may spill to disk")
    args = parser.parse_args()
    run(args.source, args.member, args.output, settings, args.a0_dir, args.batch_rows, args.max_rows, args.memory_limit)


if __name__ == "__main__":
    main()

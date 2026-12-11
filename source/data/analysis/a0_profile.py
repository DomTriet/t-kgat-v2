"""Profile raw LFM-1b interactions. See knowledge/docs/a0-spec.md for the flow."""

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
from itertools import islice
import json
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import time
import zipfile

import duckdb
import pandas as pd
import psutil

from remote_zip import HTTPRangeFile


ROOT = Path(__file__).resolve().parents[3]
HEADER = ["user_id:token", "tracks_id:token", "timestamp:float"]
NEW_PAIR_RULE = "UTC day of the pair's minimum timestamp over the entire raw interaction file; count each pair once"
REPORTS = ("daily_stats.csv", "user_periods.csv", "timestamp_counts.parquet",
           "timestamp_report.json", "summary.json", "manifest.json", "run_status.json")


# 1. Read research settings from the protocol; keep resource settings in the CLI.
def read_protocol(path=ROOT / "knowledge/protocol.md"):
    text = Path(path).read_text(encoding="utf-8")
    table = {cells[1].strip(): cells[2].strip()
             for line in text.splitlines() if line.startswith("|")
             for cells in [line.split("|")] if len(cells) > 3}
    if table.get("A0 day timezone") != "UTC" or table.get("A0 new-pair day") != NEW_PAIR_RULE:
        raise ValueError("A0 statistical definitions changed; update the implementation before running")
    return {
        "source": re.search(r"Primary input archive: \[[^]]+\]\(([^)]+)\)", text)[1],
        "member": re.search(r"Raw interaction member verified inside the archive: `([^`]+)`", text)[1],
        "timezone": table["A0 day timezone"], "new_pair_rule": table["A0 new-pair day"],
        "protocol_sha256": file_hash(Path(path)),
    }


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def open_interactions(stack, source, member):
    # Google Drive's public download endpoint supports byte-range access to this ZIP.
    if source.startswith(("https://", "http://")):
        match = re.search(r"drive\.google\.com/file/d/([^/]+)", source)
        url = (f"https://drive.usercontent.google.com/download?id={match[1]}&export=download&confirm=t"
               if match else source)
        archive_file = stack.enter_context(HTTPRangeFile(url))
        metadata = {"location": source, "archive_bytes": archive_file.size,
                    "revision": archive_file.validator, "last_modified": archive_file.modified}
    else:
        archive_file = Path(source)
        metadata = {"location": str(archive_file.resolve())}
        if archive_file.suffix.lower() != ".zip":
            metadata["interaction_bytes"] = archive_file.stat().st_size
            return stack.enter_context(archive_file.open("rb")), metadata
    archive = stack.enter_context(zipfile.ZipFile(archive_file))
    info = archive.getinfo(member)
    metadata.update(member=member, interaction_bytes=info.file_size, zip_crc32=f"{info.CRC:08x}")
    return stack.enter_context(archive.open(info)), metadata


# 2. Aggregate each batch to disk; never save a table of all raw listening events.
def create_tables(db):
    definitions = {
        "daily": "day DATE, n BIGINT", "day_users": "day DATE, user_id VARCHAR",
        "day_items": "day DATE, item_id VARCHAR", "pairs": "user_id VARCHAR, item_id VARCHAR, ts DOUBLE",
        "users": "user_id VARCHAR, first_ts DOUBLE, last_ts DOUBLE", "times": "ts DOUBLE, n BIGINT",
    }
    for name, columns in definitions.items():
        db.execute(f"CREATE TABLE {name} ({columns})")


def aggregate_batch(db, rows, errors):
    if not rows:
        return 0
    frame = pd.DataFrame(rows, columns=["user_id", "item_id", "timestamp"])
    db.register("incoming", frame)
    # Floor to the UTC day before conversion, including for negative fractional seconds.
    db.execute("""
        CREATE OR REPLACE TEMP TABLE classified AS
        WITH parsed AS (SELECT user_id, item_id, TRY_CAST(timestamp AS DOUBLE) ts FROM incoming),
        dated AS (SELECT *, CAST(TRY(to_timestamp(floor(ts / 86400) * 86400)) AS DATE) AS day FROM parsed)
        SELECT *, CASE
            WHEN trim(user_id) = '' OR trim(item_id) = '' THEN 'missing_id'
            WHEN ts IS NULL OR NOT isfinite(ts) THEN 'invalid_timestamp'
            WHEN day IS NULL THEN 'unsupported_timestamp'
        END AS error FROM dated
    """)
    for reason, count in db.execute("SELECT error, count(*) FROM classified WHERE error IS NOT NULL GROUP BY error").fetchall():
        errors[reason] += count
    db.execute("CREATE OR REPLACE TEMP TABLE batch AS SELECT * EXCLUDE(error) FROM classified WHERE error IS NULL")
    count = db.execute("SELECT count(*) FROM batch").fetchone()[0]
    queries = {
        "daily": "SELECT day, count(*) FROM batch GROUP BY day",
        "day_users": "SELECT DISTINCT day, user_id FROM batch",
        "day_items": "SELECT DISTINCT day, item_id FROM batch",
        "pairs": "SELECT user_id, item_id, min(ts) FROM batch GROUP BY user_id, item_id",
        "users": "SELECT user_id, min(ts), max(ts) FROM batch GROUP BY user_id",
        "times": "SELECT ts, count(*) FROM batch GROUP BY ts",
    }
    for name, query in queries.items():
        db.execute(f"INSERT INTO {name} {query}")
    db.unregister("incoming")
    return count


# 3. Scan once, hashing every original byte and accounting for every physical row.
def scan(stream, db, batch_rows, max_rows):
    digest, errors = hashlib.sha256(), Counter()
    header = stream.readline()
    digest.update(header)
    if header.decode("utf-8-sig").rstrip("\r\n").split("\t") != HEADER:
        raise ValueError(f"Unexpected header; expected {HEADER}")
    total = valid = 0
    raw_bytes, peak_rss = len(header), 0
    process = psutil.Process()
    records = iter(stream) if max_rows is None else islice(stream, max_rows)
    started = last_progress = time.monotonic()
    while True:
        lines = list(islice(records, batch_rows))
        if not lines:
            break
        rows = []
        for line in lines:
            digest.update(line)
            raw_bytes += len(line)
            total += 1
            try:
                fields = line.decode("utf-8").rstrip("\r\n").split("\t")
            except UnicodeDecodeError:
                errors["invalid_utf8"] += 1
                continue
            if len(fields) != 3:
                errors["column_count"] += 1
            else:
                rows.append(fields)
        valid += aggregate_batch(db, rows, errors)
        memory = process.memory_info()
        peak_rss = max(peak_rss, getattr(memory, "peak_wset", memory.rss))
        if time.monotonic() - last_progress >= 10:
            print(f"Scanned {total:,} rows | {valid:,} valid | {time.monotonic() - started:.0f}s", flush=True)
            last_progress = time.monotonic()
    assert total == valid + sum(errors.values())
    return {"data_rows": total, "header_rows": 1, "valid_rows": valid, "errors": dict(errors),
            "raw_bytes_processed": raw_bytes, "processed_bytes_sha256": digest.hexdigest(),
            "peak_observed_rss_bytes": peak_rss, "scan_seconds": time.monotonic() - started}


# 4. Merge partial aggregates globally, then export only statistics.
def export_reports(db, output):
    db.execute("CREATE TABLE user_totals AS SELECT user_id, min(first_ts) first_ts, max(last_ts) last_ts FROM users GROUP BY user_id")
    db.execute("CREATE TABLE time_totals AS SELECT ts, sum(n)::BIGINT n FROM times GROUP BY ts")
    db.execute("CREATE TABLE user_counts AS SELECT day, count(*) n FROM (SELECT DISTINCT day, user_id FROM day_users) GROUP BY day")
    db.execute("CREATE TABLE item_counts AS SELECT day, count(*) n FROM (SELECT DISTINCT day, item_id FROM day_items) GROUP BY day")
    db.execute("""CREATE TABLE new_counts AS
        SELECT CAST(to_timestamp(floor(ts / 86400) * 86400) AS DATE) AS day, count(*) n
        FROM (SELECT user_id, item_id, min(ts) ts FROM pairs GROUP BY user_id, item_id) GROUP BY day""")
    queries = {
        "daily_stats.csv": """SELECT day, sum(daily.n)::BIGINT listens, first(u.n) active_users,
            first(i.n) distinct_items, coalesce(first(p.n), 0) new_pairs FROM daily
            JOIN user_counts u USING(day) JOIN item_counts i USING(day) LEFT JOIN new_counts p USING(day)
            GROUP BY day ORDER BY day""",
        "user_periods.csv": "SELECT user_id, first_ts, last_ts FROM user_totals ORDER BY user_id",
        "timestamp_counts.parquet": "SELECT ts AS timestamp, n listens FROM time_totals ORDER BY ts",
    }
    for name, query in queries.items():
        options = "FORMAT PARQUET" if name.endswith(".parquet") else "FORMAT CSV, HEADER true"
        db.execute(f"COPY ({query}) TO ? ({options})", [str(output / name)])
    minimum, maximum, distinct, listens = db.execute("SELECT min(ts), max(ts), count(*), coalesce(sum(n), 0)::BIGINT FROM time_totals").fetchone()
    write_json(output / "timestamp_report.json", {
        "min_timestamp": minimum, "max_timestamp": maximum, "distinct_timestamps": distinct,
        "listens": listens, "plausible_range": None, "out_of_range_rows": None,
        "exact_distribution": "timestamp_counts.parquet",
        "note": "Choose the plausible range from the initial profile and record it in the protocol before applying it.",
    })
    return {"users": db.execute("SELECT count(*) FROM user_totals").fetchone()[0],
            "pairs": db.execute("SELECT coalesce(sum(n), 0)::BIGINT FROM new_counts").fetchone()[0]}


# 5. Publish a manifest only after a successful run; leave clear failure status otherwise.
def run(source, member, output, settings, batch_rows=100_000, max_rows=None, memory_limit="4GB"):
    if batch_rows <= 0 or (max_rows is not None and max_rows <= 0):
        raise ValueError("Batch size and sample row limit must be positive")
    output = Path(output).resolve()
    if not output.is_relative_to(ROOT / "datasets"):
        raise ValueError("Generated outputs must stay under the repository's datasets directory")
    output.mkdir(parents=True, exist_ok=True)
    if any((output / name).exists() for name in REPORTS):
        raise FileExistsError("Output already contains A0 reports; choose a new --output directory")
    started = time.monotonic()
    write_json(output / "run_status.json", {"status": "running"})
    try:
        with tempfile.TemporaryDirectory(prefix="_work_", dir=output) as work, ExitStack() as stack:
            db = stack.enter_context(duckdb.connect(str(Path(work) / "partials.duckdb")))
            db.execute("SET TimeZone = 'UTC'")
            db.execute("SET memory_limit = ?", [memory_limit])
            db.execute("SET threads = 4")
            db.execute("SET preserve_insertion_order = false")
            db.execute("SET temp_directory = ?", [str(Path(work) / "spill")])
            create_tables(db)
            stream, metadata = open_interactions(stack, str(source), member)
            summary = scan(stream, db, batch_rows, max_rows)
            if max_rows is None and summary["raw_bytes_processed"] != metadata["interaction_bytes"]:
                raise ValueError("Full scan did not consume the expected uncompressed size")
            summary.update(export_reports(db, output))
            memory = psutil.Process().memory_info()
            summary["peak_observed_rss_bytes"] = max(
                summary["peak_observed_rss_bytes"], getattr(memory, "peak_wset", memory.rss))
        summary.update(scope="full" if max_rows is None else "sample", source=metadata,
                       batch_rows=batch_rows, max_rows=max_rows, memory_limit=memory_limit,
                       timezone=settings["timezone"], total_seconds=time.monotonic() - started,
                       zip_crc_verified=max_rows is None and "zip_crc32" in metadata)
        write_json(output / "summary.json", summary)
        revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        write_json(output / "run_status.json", {"status": "complete", "scope": summary["scope"]})
        write_json(output / "manifest.json", {
            "scope": summary["scope"], "source": metadata, "settings": settings,
            "commit": revision.stdout.strip(), "script_sha256": file_hash(Path(__file__)),
            "remote_reader_sha256": file_hash(Path(__file__).with_name("remote_zip.py")),
            "versions": {"python": platform.python_version(), "duckdb": duckdb.__version__, "pandas": pd.__version__},
            "raw_file_sha256": summary["processed_bytes_sha256"] if max_rows is None else None,
            "prefix_sha256": summary["processed_bytes_sha256"] if max_rows is not None else None,
            "reports": {name: file_hash(output / name) for name in REPORTS if name != "manifest.json"},
        })
    except BaseException as error:
        write_json(output / "run_status.json", {"status": "failed", "error": f"{type(error).__name__}: {error}"})
        raise
    print(f"Completed {summary['scope']} profile: {summary['data_rows']:,} rows -> {output}", flush=True)
    return summary


def main():
    settings = read_protocol()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=settings["source"], help="Drive file URL, range-capable ZIP URL, local ZIP or raw file")
    parser.add_argument("--member", default=settings["member"], help="Raw interaction member inside the ZIP")
    parser.add_argument("--output", type=Path, default=ROOT / "datasets/intermediate/a0")
    parser.add_argument("--max-rows", type=int, help="Profile a prefix only; all outputs are labeled as a sample")
    parser.add_argument("--batch-rows", type=int, default=100_000)
    parser.add_argument("--memory-limit", default="4GB", help="DuckDB memory budget; temporary aggregates may spill to disk")
    args = parser.parse_args()
    run(args.source, args.member, args.output, settings, args.batch_rows, args.max_rows, args.memory_limit)


if __name__ == "__main__":
    main()

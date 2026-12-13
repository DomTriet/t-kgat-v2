"""Extract and date a window-independent Freebase KG. See knowledge/docs/a2-spec.md."""

import argparse
from collections import Counter
from contextlib import ExitStack
import csv
import io
import json
from pathlib import Path
import platform
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile

import duckdb
import indexed_gzip
import pandas as pd
import psutil

from a2_io import ROOT, NS, RELATIONS, file_hash, normalize_mid, read_protocol, validate_rules, value_hash, write_json
from a2_graph import build_graph, plan_requests, refresh_views, select_records, unresolved_cvt_count
from a2_io import parse_record
from a2_time import assign_partition, prepare_assignment


CHECKPOINT_VERSION = 1
MODULES = (tuple(Path(__file__).parent.glob("a2_*.py"))
           + (Path(__file__).with_name("a2_kaggle.ipynb"), Path(__file__).with_name("requirements-a2.txt")))


# 1. Verify actual input bytes and bind them to the protocol before creating outputs.
def verify_sources(dump, mapping, settings, deadline=None):
    result = {}
    for name, path in (("dump", Path(dump)), ("mapping", Path(mapping))):
        expected = settings["sources"][name]
        before = path.stat()
        digest = file_hash(path, deadline=deadline)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f"{name} source changed during verification")
        if digest != expected["sha256"]:
            raise ValueError(f"{name} checksum mismatch")
        result[name] = dict(expected, bytes=path.stat().st_size, sha256=digest)
    if zipfile.is_zipfile(mapping):
        with zipfile.ZipFile(mapping) as archive:
            member = settings["sources"]["mapping"].get("member")
            if not member:
                raise ValueError("Protocol must identify the mapping archive member")
            import hashlib
            digest = hashlib.sha256()
            with archive.open(member) as stream:
                for block in iter(lambda: stream.read(1024 ** 2), b""):
                    digest.update(block)
            expected = settings["sources"]["mapping"].get("member_sha256")
            if not expected or digest.hexdigest() != expected:
                raise ValueError("Mapping member checksum mismatch")
            result["mapping"]["member_sha256"] = digest.hexdigest()
            metadata_member = member + ".meta.json"
            if metadata_member in archive.namelist():
                result["mapping"]["upstream_metadata"] = json.loads(archive.read(metadata_member))
    return result


def code_hashes():
    return {path.name: file_hash(path) for path in MODULES}


def versions():
    return {"python": platform.python_version(), "duckdb": duckdb.__version__,
            "pandas": pd.__version__, "psutil": psutil.__version__,
            "indexed_gzip": indexed_gzip.__version__}


def code_revision():
    """Retain Git provenance when an attached code bundle does not contain .git."""
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    if revision.returncode == 0:
        status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True)
        return {"commit": revision.stdout.strip(), "dirty": bool(status.stdout.strip())}
    path = ROOT / "code_revision.json"
    if not path.is_file():
        raise ValueError("Code Input needs .git or code_revision.json from --package-code")
    metadata = json.loads(path.read_text(encoding="utf-8"))
    if metadata["code_hashes"] != code_hashes():
        raise ValueError("Code bundle hashes do not match its revision metadata")
    return {"commit": metadata["commit"], "dirty": metadata["dirty"]}


def package_code(output, protocol=ROOT / "knowledge/protocol.md"):
    """Package code/protocol for Kaggle Input; never include datasets or checkpoints."""
    output = check_output_path(output)
    if output.exists():
        raise FileExistsError("Code bundle already exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = dict(code_revision(), code_hashes=code_hashes(), protocol_sha256=file_hash(protocol))
    temporary = output.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in MODULES:
            archive.write(path, path.relative_to(ROOT).as_posix())
        archive.write(protocol, "knowledge/protocol.md")
        archive.writestr("code_revision.json", json.dumps(metadata, indent=2) + "\n")
    temporary.replace(output)
    return output


def check_output_path(output):
    output = Path(output).resolve()
    allowed = [ROOT / "datasets/intermediate/a2"]
    if Path("/kaggle/working").exists():
        allowed.append(Path("/kaggle/working/datasets/intermediate/a2").resolve())
    if not any(output.is_relative_to(root.resolve()) for root in allowed):
        raise ValueError("A2 outputs must stay under datasets/intermediate/a2")
    return output


def artifact_resolver(output, parents, deadline=None):
    roots = [Path(output).resolve()] + [Path(parent).resolve() for parent in parents]
    verified = {}

    def resolve(part):
        key = (part["name"], part["sha256"])
        if key in verified:
            return verified[key]
        name = Path(part["name"])
        if name.is_absolute() or ".." in name.parts:
            raise ValueError("Unsafe artifact reference")
        candidates = [root / name for root in roots if (root / name).is_file()]
        if not candidates:
            raise ValueError(f"Missing ancestor artifact: {name}; attach its owning Output")
        for candidate in candidates:
            if file_hash(candidate, deadline=deadline) == part["sha256"]:
                verified[key] = candidate
                return candidate
        raise ValueError(f"Artifact checksum mismatch: {name}")

    return resolve


def discover_checkpoint(roots):
    """Select one unambiguous latest ancestor, never an unrelated run."""
    candidates = []
    for root in roots:
        path = Path(root) / "checkpoint.json"
        if path.is_file():
            candidates.append((path, json.loads(path.read_text(encoding="utf-8"))))
    if not candidates:
        return None
    if len({state["run_id"] for _, state in candidates}) != 1:
        raise ValueError("Multiple A2 runs found; configure explicit parent Inputs")
    leaves = [(path, state) for path, state in candidates if not any(
        state["checkpoint_id"] in other.get("ancestors", []) for _, other in candidates)]
    unique = {state["checkpoint_id"] for _, state in leaves}
    if len(unique) != 1:
        raise ValueError("Divergent checkpoint branches found; choose an explicit lineage")
    return leaves[0][0]


def validate_checkpoint(state, source, settings, layout, resolve):
    if state.get("version") != CHECKPOINT_VERSION:
        raise ValueError("Incompatible checkpoint schema")
    if state.get("source_fingerprint") != value_hash(source):
        raise ValueError("Checkpoint source is incompatible")
    if state.get("rules_sha256") != value_hash(settings["rules"]):
        raise ValueError("Checkpoint research rules are incompatible")
    if state.get("settings", {}).get("protocol_sha256") != settings["protocol_sha256"]:
        raise ValueError("Checkpoint protocol changed; review compatibility before continuation")
    if state.get("layout") != layout or state.get("code_hashes") != code_hashes():
        raise ValueError("Checkpoint code or execution layout is incompatible")
    if state.get("index_version") != indexed_gzip.__version__:
        raise ValueError("Checkpoint Gzip index version is incompatible")
    for part in state["artifacts"] + [state["work"], state.get("index")]:
        if part:
            resolve(part)


def save_table(db, query, output, kind):
    folder = output / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + ".parquet")
    temporary = path.with_suffix(".tmp")
    db.execute(f"COPY ({query}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary)])
    temporary.replace(path)
    return {"name": path.relative_to(output).as_posix(), "sha256": file_hash(path), "kind": kind}


def save_frame(db, rows, columns, output, kind):
    frame = pd.DataFrame(rows, columns=columns)
    db.register("frame_to_save", frame)
    try:
        return save_table(db, "SELECT * FROM frame_to_save", output, kind)
    finally:
        db.unregister("frame_to_save")


def read_mapping(db, path, settings, output, batch_rows):
    errors = Counter()
    parts, batch, total = [], [], 0
    with ExitStack() as stack:
        if zipfile.is_zipfile(path):
            archive = stack.enter_context(zipfile.ZipFile(path))
            binary = stack.enter_context(archive.open(settings["sources"]["mapping"]["member"]))
        else:
            binary = stack.enter_context(Path(path).open("rb"))
        stream = stack.enter_context(io.TextIOWrapper(binary, encoding="utf-8-sig", errors="strict", newline=""))
        reader = csv.reader(stream, delimiter="\t")
        if next(reader, None) != ["org_id", "freebase_id"]:
            raise ValueError("Mapping header must be org_id and freebase_id")
        rejected = output / "mapping_errors.jsonl"
        with rejected.open("w", encoding="utf-8") as log:
            for line_number, row in enumerate(reader, 2):
                total += 1
                reason = None
                try:
                    if len(row) != 2 or not row[0].strip():
                        raise ValueError("Invalid mapping row")
                    batch.append((row[0], normalize_mid(row[1]), row[1]))
                except ValueError as error:
                    reason = str(error)
                if reason:
                    errors[reason] += 1
                    log.write(json.dumps({"line": line_number, "row": row, "error": reason}) + "\n")
                if len(batch) >= batch_rows:
                    parts.append(save_frame(db, batch, ["item_id", "mid", "raw_mid"], output, "mapping"))
                    batch.clear()
            if batch:
                parts.append(save_frame(db, batch, ["item_id", "mid", "raw_mid"], output, "mapping"))
    parts.append({"name": rejected.relative_to(output).as_posix(), "sha256": file_hash(rejected),
                  "kind": "mapping_errors"})
    return parts, {"data_rows": total, "errors": dict(errors), "invalid_rows": sum(errors.values())}


# 2. Seal source batches, request frontiers and decoder indexes before publishing a checkpoint.
def commit_checkpoint(state, output, stream=None):
    previous_index = state.get("index")
    if stream is not None and state["compressed"]:
        folder = output / "indexes"
        folder.mkdir(exist_ok=True)
        path = folder / (uuid.uuid4().hex + ".gzidx")
        # indexed_gzip builds seek points on seek(), not on sequential read().
        # This stream closes immediately after the batch; bypass its read-ahead buffer.
        stream.raw.seek(state["offset"])
        stream.export_index(filename=str(path))
        state["index"] = {"name": path.relative_to(output).as_posix(), "sha256": file_hash(path),
                          "kind": "index"}
    previous_id = state.get("checkpoint_id")
    if previous_id:
        state["ancestors"].append(previous_id)
    state["checkpoint_id"] = uuid.uuid4().hex
    write_json(output / "checkpoint.json", state)
    # Only remove a superseded index owned by this writable Output, after commit succeeds.
    if previous_index and previous_index != state.get("index"):
        path = output / previous_index["name"]
        if path.is_file() and path.is_relative_to(output / "indexes"):
            path.unlink()


def open_dump(path, state, resolve):
    if not state["compressed"]:
        stream = Path(path).open("rb")
    else:
        stream = indexed_gzip.IndexedGzipFile(filename=str(path), spacing=4 * 1024 ** 2,
                                                readbuf_size=128 * 1024, buffer_size=128 * 1024)
        if state.get("index"):
            stream.import_index(filename=str(resolve(state["index"])))
    stream.seek(state["offset"])
    return stream


def read_batch(stream, offset, batch_rows, batch_bytes, remaining):
    rows, counts, size = [], Counter(), 0
    for _ in range(batch_rows if remaining is None else min(batch_rows, remaining)):
        raw = stream.readline(batch_bytes + 1)
        if len(raw) > batch_bytes:
            raise ValueError("RDF record exceeds the byte budget; increase --batch-bytes and resume")
        if not raw:
            break
        terms, error = parse_record(raw)
        counts[error or "parsed"] += 1
        if terms is not None:
            rows.append((offset, *terms, raw, None))
        elif error != "non_record":
            rows.append((offset, None, None, None, None, None, None, raw, error))
        offset += len(raw)
        size += len(raw)
        if size >= batch_bytes:
            break
    return rows, counts, offset


def output_bytes(output):
    return sum(path.stat().st_size for path in output.rglob("*") if path.is_file())


def publish_status(state, output, settings, execution, started, status, db=None, error=None):
    summary = {
        "scope": state["scope"], "source": state["source"], "status": status,
        "phase": state["phase"], "pass": state["pass"], "offset": state["offset"],
        "data_rows": sum(sum(counts.values()) for counts in state["pass_counts"].values()),
        "errors": {name: sum(counts.get(name, 0) for counts in state["pass_counts"].values())
                   for name in ("invalid_utf8", "invalid_rdf")},
        "pass_counts": state["pass_counts"], "mapping": state["mapping_summary"],
        "total_seconds": state.get("elapsed_seconds", 0) + time.monotonic() - started,
        "peak_observed_rss_bytes": max(state.get("peak_observed_rss_bytes", 0),
                                       psutil.Process().memory_info().rss),
        "batch_rows": execution["batch_rows"], "memory_limit": execution["memory_limit"],
        "output_bytes": output_bytes(output), "execution_settings": execution,
        "partial": status != "complete", "protocol_sha256": settings["protocol_sha256"],
        "timestamped_facts_so_far": state.get("timestamped_facts", 0),
    }
    if db is not None:
        summary["facts"] = db.execute("SELECT count(*) FROM facts").fetchone()[0]
    state["peak_observed_rss_bytes"] = summary["peak_observed_rss_bytes"]
    write_json(output / "summary.json", summary)
    if state["scope"] == "sample":
        write_json(output / "benchmark.json", {
            "scope": "sample", "status": status, "source": state["source"], "versions": versions(),
            "execution_settings": execution, "total_seconds": summary["total_seconds"],
            "rdf_record_visits": summary["data_rows"],
            "record_visits_per_second": summary["data_rows"] / max(summary["total_seconds"], .001),
            "peak_observed_rss_bytes": summary["peak_observed_rss_bytes"],
            "observed_directory_bytes": summary["output_bytes"],
            "note": "Prefix/fixture measurements are not full-graph coverage or a Kaggle feasibility sign-off.",
        })
    status_value = {"status": status, "scope": state["scope"], "phase": state["phase"],
                    "checkpoint": "checkpoint.json", "pass": state["pass"]}
    if error:
        status_value["error"] = error
    write_json(output / "run_status.json", status_value)
    ancestors = "\n".join(f"- {value}" for value in state.get("parent_outputs", []))
    next_step = ("No further execution is required for this declared scope.\n" if status == "complete" else
                 "Save this Notebook Output, then attach it and all required ancestor Outputs as Inputs. "
                 "Run the same notebook again.\n")
    (output / "next_session.md").write_text(
        f"Status: {status}\nPhase: {state['phase']}\nPass: {state['pass']}\n"
        f"Next RDF byte: {state['offset']}\n\n{next_step}\n"
        f"Recorded parent Output roots (rebind to actual versioned mounts):\n{ancestors}\n",
        encoding="utf-8")
    return summary


# 3. Aggregate only final assignments; RDF scan counts are never unique-fact counts.
def export_reports(db, state, resolve, output):
    paths = [str(resolve(part)) for part in state["artifacts"] if part["kind"] == "assignments"]
    db.fetchall()
    db.from_parquet(paths).create_view("final_assignments", replace=True)
    db.execute("CREATE OR REPLACE TEMP TABLE relation_names(p VARCHAR)")
    db.executemany("INSERT INTO relation_names VALUES (?)", [(NS + name,) for name in RELATIONS])
    queries = {
        "relation_stats.csv": """SELECT r.p relation,count(a.fact_id) facts,
            count(a.timestamp) dated,count(a.fact_id)-count(a.timestamp) undated,
            count(a.timestamp)::DOUBLE / nullif(count(a.fact_id),0) dated_fraction
            FROM relation_names r LEFT JOIN final_assignments a USING(p) GROUP BY r.p ORDER BY r.p""",
        "date_stats.csv": """SELECT p relation,date_source,"precision",count(*) facts,
            count(*)::DOUBLE / sum(count(*)) OVER (PARTITION BY p) share_of_relation,
            CASE WHEN date_source<>'none' THEN count(*)::DOUBLE /
                nullif(sum(count(*)) FILTER(WHERE date_source<>'none') OVER (PARTITION BY p),0) END share_of_dated
            FROM final_assignments GROUP BY p,date_source,"precision" ORDER BY p,date_source,"precision"
            """,
    }
    for name, query in queries.items():
        db.execute(f"COPY ({query}) TO ? (FORMAT CSV, HEADER true)", [str(output / name)])
    minimum, maximum, dated, count = db.execute("""SELECT min(timestamp),max(timestamp),
        count(timestamp),count(*) FROM final_assignments""").fetchone()
    invalid = 0
    for part in state["artifacts"]:
        if part["kind"] == "candidates":
            invalid += db.execute("SELECT count(*) FROM read_parquet(?) WHERE date_error IS NOT NULL",
                                  [str(resolve(part))]).fetchone()[0]
    write_json(output / "timestamp_report.json", {"facts": count, "dated": dated, "undated": count - dated,
               "min_timestamp": minimum, "max_timestamp": maximum, "invalid_candidates": invalid,
               "unresolved_routes": state.get("unresolved_routes", []),
               "unresolved_cvt_facts": state.get("unresolved_cvt_facts", 0),
               "evidence_complete_within_scope": True, "scope": state["scope"],
               "note": "Sample-domain absence is not absence in the full dump."})
    duplicate = db.execute("SELECT count(*)-count(DISTINCT fact_id) FROM final_assignments").fetchone()[0]
    expected = db.execute("SELECT count(*) FROM facts").fetchone()[0]
    if duplicate or expected != count:
        raise ValueError("Assignment uniqueness/count verification failed")
    state["final_counts"] = {"facts": count, "dated": dated, "undated": count - dated}
    mapping_rows, items, mids, pairs = db.execute("""SELECT count(*),count(DISTINCT item_id),
        count(DISTINCT mid),count(DISTINCT (item_id,mid)) FROM mapping""").fetchone()
    covered = db.execute("""SELECT count(DISTINCT item_id) FROM mapping
        WHERE mid IN (SELECT h FROM facts UNION SELECT t FROM facts)""").fetchone()[0]
    state["mapping_summary"].update(valid_rows=mapping_rows, unique_items=items, unique_mids=mids,
                                    duplicate_links=mapping_rows - pairs, items_with_facts=covered,
                                    mapped_item_fact_fraction=covered / items if items else None)


def finalize_manifest(state, output, settings, execution, summary, resolve):
    revision = code_revision()
    write_json(output / "manifest.json", {
        "scope": state["scope"], "source": state["source"], "settings": settings,
        "commit": revision["commit"], "git_dirty": revision["dirty"], "script_sha256": file_hash(Path(__file__)),
        "code_hashes": code_hashes(), "versions": versions(), "rules_sha256": state["rules_sha256"],
        "execution_settings": execution, "runtime": summary["total_seconds"],
        "peak_observed_rss_bytes": summary["peak_observed_rss_bytes"],
        "source_hashes": {name: value["sha256"] for name, value in state["source"].items()},
        "artifacts": state["artifacts"], "parent_outputs": state.get("parent_outputs", []),
        "reports": {name: file_hash(output / name) for name in (
            "summary.json", "run_status.json", "relation_stats.csv", "date_stats.csv",
            "timestamp_report.json", "next_session.md", "checkpoint.json", "benchmark.json")
                    if (output / name).is_file()},
    })


# 4. Resume exact committed work; extraction and assignment share this entry point on Kaggle/local.
def run(dump, mapping, output, settings, *, resume=None, parents=(), batch_rows=100_000,
        memory_limit="4GB", session_seconds=7 * 3600, reserve_seconds=300, max_batches=None,
        max_rows=None, assignment_partitions=16, batch_bytes=64 * 1024 ** 2,
        max_output_bytes=18_000_000_000, max_output_files=400):
    started = time.monotonic()
    if batch_rows <= 0 or batch_bytes <= 0 or assignment_partitions <= 0:
        raise ValueError("Batch sizes and assignment partitions must be positive")
    if max_output_files <= 0 or max_output_bytes <= 0 or (max_batches is not None and max_batches <= 0):
        raise ValueError("Output limits and work-unit limits must be positive")
    if session_seconds <= reserve_seconds or reserve_seconds < 0:
        raise ValueError("Session duration must exceed the nonnegative reserve")
    if max_rows is not None and max_rows <= 0:
        raise ValueError("Sample row limit must be positive")
    validate_rules(settings["rules"])
    if max_rows is None and settings.get("review_status") != "reviewed":
        raise ValueError("Full A2 extraction requires reviewed protocol rules")
    output = check_output_path(output)
    if (output / "manifest.json").exists():
        raise FileExistsError("A completed A2 run cannot be overwritten")
    if output.exists() and any(output.iterdir()) and resume is None:
        raise FileExistsError("Output exists; supply its checkpoint or choose a new run")
    deadline = started + session_seconds - reserve_seconds
    source = verify_sources(dump, mapping, settings, deadline=deadline)
    source_stat = {str(path): (Path(path).stat().st_size, Path(path).stat().st_mtime_ns)
                   for path in (dump, mapping)}
    layout = {"max_rows": max_rows, "assignment_partitions": assignment_partitions}
    parent_roots = list(map(Path, parents))
    if resume:
        parent_roots.append(Path(resume).parent)
    resolve = artifact_resolver(output, parent_roots, deadline=deadline)
    state = json.loads(Path(resume).read_text(encoding="utf-8")) if resume else None
    if state:
        validate_checkpoint(state, source, settings, layout, resolve)
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "run_status.json", {"status": "running", "scope": "sample" if max_rows else "full"})
    execution = {"batch_rows": batch_rows, "memory_limit": memory_limit, "session_seconds": session_seconds,
                 "reserve_seconds": reserve_seconds, "batch_bytes": batch_bytes,
                 "max_output_bytes": max_output_bytes, "max_output_files": max_output_files, **layout}
    deadline = started + session_seconds - reserve_seconds
    units = 0
    with tempfile.TemporaryDirectory(prefix="_a2_work_", dir=output) as work:
        with duckdb.connect(str(Path(work) / "staging.duckdb")) as db:
            db.execute("SET memory_limit=?", [memory_limit])
            db.execute("SET threads=4")
            db.execute("SET TimeZone='UTC'")
            db.execute("SET temp_directory=?", [str(Path(work) / "spill")])
            # Interrupt long SQL units before consuming the finalization reserve.
            timer = threading.Timer(max(0.01, deadline - time.monotonic()), db.interrupt)
            timer.daemon = True
            timer.start()
            try:
                if state is None:
                    parts, mapping_summary = read_mapping(db, mapping, settings, output, batch_rows)
                    state = {"version": CHECKPOINT_VERSION, "run_id": uuid.uuid4().hex,
                             "checkpoint_id": None, "ancestors": [], "phase": "scan", "pass": 0,
                             "offset": 0, "pass_rows": 0, "pass_counts": {}, "artifacts": parts,
                             "work": None, "index": None, "compressed": Path(dump).suffix == ".gz",
                             "source": source, "source_fingerprint": value_hash(source),
                             "rules_sha256": value_hash(settings["rules"]), "settings": settings,
                             "code_hashes": code_hashes(), "index_version": indexed_gzip.__version__,
                             "layout": layout, "scope": "sample" if max_rows is not None else "full",
                             "mapping_summary": mapping_summary, "partition": 0, "elapsed_seconds": 0,
                             "parent_outputs": [], "peak_observed_rss_bytes": 0}
                    refresh_views(db, state["artifacts"], resolve)
                    plan_requests(db, settings["rules"])
                    state["work"] = save_table(db, "SELECT * FROM requests", output, "work")
                    commit_checkpoint(state, output)
                else:
                    state["parent_outputs"] = sorted(set(state.get("parent_outputs", []) +
                                                         [str(root) for root in parent_roots]))
                    if state["phase"] == "complete":
                        if (Path(resume).parent / "manifest.json").is_file():
                            raise FileExistsError("This checkpoint is already complete")
                        state["phase"] = "report"
                publish_status(state, output, settings, execution, started, "running")
                last_progress = time.monotonic()
                initial_rows = sum(sum(counts.values()) for counts in state["pass_counts"].values())
                while state["phase"] != "complete":
                    if time.monotonic() >= deadline or (max_batches is not None and units >= max_batches):
                        break
                    if output_bytes(output) >= max_output_bytes:
                        break
                    if sum(path.is_file() for path in output.rglob("*")) >= max_output_files:
                        break
                    refresh_views(db, state["artifacts"], resolve)
                    if state["phase"] == "scan":
                        current = Path(dump).stat()
                        if (current.st_size, current.st_mtime_ns) != source_stat[str(dump)]:
                            raise ValueError("Dump source changed during extraction")
                        db.execute("CREATE OR REPLACE TEMP TABLE requests AS SELECT * FROM read_parquet(?)",
                                   [str(resolve(state["work"]))])
                        with open_dump(dump, state, resolve) as stream:
                            remaining = None if max_rows is None else max_rows - state["pass_rows"]
                            rows, counts, next_offset = read_batch(stream, state["offset"], batch_rows,
                                                                  batch_bytes, remaining)
                            if counts:
                                if rows:
                                    select_records(db, rows, settings["rules"])
                                    if db.execute("SELECT count(*) FROM selected").fetchone()[0]:
                                        part = save_table(db, "SELECT * FROM selected", output, "records")
                                        state["artifacts"].append(part)
                                state["offset"] = next_offset
                                state["pass_rows"] += sum(counts.values())
                                current = Counter(state["pass_counts"].get(str(state["pass"]), {}))
                                current.update(counts)
                                state["pass_counts"][str(state["pass"])] = dict(current)
                                commit_checkpoint(state, output, stream)
                            else:
                                state["scope_bytes"] = state["offset"]
                                completed = dict(state["work"], kind="done")
                                state["artifacts"].append(completed)
                                refresh_views(db, state["artifacts"], resolve)
                                needed = plan_requests(db, settings["rules"])
                                state["unresolved_routes"] = build_graph(db, settings["rules"])
                                if needed:
                                    state["work"] = save_table(db, "SELECT * FROM requests", output, "work")
                                    state["pass"] += 1
                                    state["offset"] = state["pass_rows"] = 0
                                else:
                                    state["phase"] = "assign"
                                commit_checkpoint(state, output, stream)
                    elif state["phase"] == "assign":
                        build_graph(db, settings["rules"])
                        state["unresolved_cvt_facts"] = unresolved_cvt_count(db, settings["rules"])
                        if state["unresolved_cvt_facts"] and state["scope"] == "full":
                            raise ValueError("Unresolved target CVT paths; preserve evidence and review schema routes")
                        prepare_assignment(db)
                        assign_partition(db, settings["rules"], state["partition"], assignment_partitions)
                        state["timestamped_facts"] = state.get("timestamped_facts", 0) + db.execute(
                            "SELECT count(timestamp) FROM assignments").fetchone()[0]
                        for table in ("assignments", "candidates"):
                            state["artifacts"].append(save_table(db, f"SELECT * FROM {table}", output, table))
                        state["partition"] += 1
                        if state["partition"] == assignment_partitions:
                            state["phase"] = "report"
                        commit_checkpoint(state, output)
                    else:
                        build_graph(db, settings["rules"])
                        export_reports(db, state, resolve, output)
                        state["phase"] = "complete"
                        commit_checkpoint(state, output)
                    units += 1
                    state["peak_observed_rss_bytes"] = max(
                        state["peak_observed_rss_bytes"], psutil.Process().memory_info().rss)
                    if time.monotonic() - last_progress >= 10:
                        seconds = time.monotonic() - started
                        records = sum(sum(counts.values()) for counts in state["pass_counts"].values())
                        errors = sum(sum(value for key, value in counts.items()
                                         if key not in ("parsed", "non_record"))
                                     for counts in state["pass_counts"].values())
                        staged = db.execute("SELECT count(*) FROM rdf WHERE p IN (SELECT unnest(?))",
                                            [[NS + name for name in RELATIONS]]).fetchone()[0]
                        fraction = (state["offset"] / state["scope_bytes"]
                                    if state.get("scope_bytes") else None)
                        print(f"Phase {state['phase']} | pass {state['pass']} | {records:,} RDF rows | "
                              f"{staged:,} staged target records | {state.get('timestamped_facts', 0):,} dated | "
                              f"{errors:,} errors | {(records - initial_rows) / max(seconds, .001):.0f} rows/s | "
                              f"{seconds:.0f}s | RSS {psutil.Process().memory_info().rss / 1024 ** 2:.0f} MiB | "
                              f"Output {output_bytes(output) / 1024 ** 2:.0f} MiB | "
                              f"pass fraction={fraction if fraction is not None else 'unknown'}", flush=True)
                        last_progress = time.monotonic()
                status = "complete" if state["phase"] == "complete" else "paused"
                summary = publish_status(state, output, settings, execution, started, status)
                summary.update(state.get("final_counts", {}))
                write_json(output / "summary.json", summary)
                state["elapsed_seconds"] = summary["total_seconds"]
                commit_checkpoint(state, output)
                if status == "complete":
                    finalize_manifest(state, output, settings, execution, summary, resolve)
                print(f"A2 {status}: phase={state['phase']}, pass={state['pass']}, "
                      f"checkpoint={output / 'checkpoint.json'}", flush=True)
                return summary
            except duckdb.InterruptException:
                if state and (output / "checkpoint.json").exists():
                    state = json.loads((output / "checkpoint.json").read_text(encoding="utf-8"))
                    return publish_status(state, output, settings, execution, started, "paused")
                raise
            except BaseException as error:
                if state:
                    publish_status(state, output, settings, execution, started, "failed",
                                   error=f"{type(error).__name__}: {error}")
                else:
                    write_json(output / "run_status.json", {"status": "failed",
                               "scope": "sample" if max_rows else "full",
                               "error": f"{type(error).__name__}: {error}"})
                raise
            finally:
                timer.cancel()


def recompute(evidence_root, output, settings, parents=(), memory_limit="4GB"):
    """Reassign from completed saved evidence with no dump or network dependency."""
    root = Path(evidence_root)
    state = json.loads((root / "checkpoint.json").read_text(encoding="utf-8"))
    if state["phase"] != "complete":
        raise ValueError("Evidence extraction must be complete before offline reassignment")
    if state["settings"]["sources"] != settings["sources"]:
        raise ValueError("Reassignment cannot relabel the evidence as a different source")
    validate_rules(settings["rules"])
    resolve = artifact_resolver(root, parents)
    for part in state["artifacts"]:
        resolve(part)
    output = check_output_path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Reassignment output already exists")
    output.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as db:
        db.execute("SET memory_limit=?", [memory_limit])
        refresh_views(db, state["artifacts"], resolve)
        if plan_requests(db, settings["rules"]):
            raise ValueError("Saved evidence does not cover the new research-rule dependencies")
        prepare_assignment(db)
        parts = []
        for partition in range(state["layout"]["assignment_partitions"]):
            assign_partition(db, settings["rules"], partition, state["layout"]["assignment_partitions"])
            parts.append(save_table(db, "SELECT * FROM assignments", output, "assignments"))
        write_json(output / "reassignment.json", {"parent_checkpoint": state["checkpoint_id"],
                   "source": state["source"], "settings": settings, "artifacts": parts,
                   "code_hashes": code_hashes(), "versions": versions()})
    return parts


# 5. Keep notebook orchestration thin and use the same run() as the CLI.
def find_one(root, filename):
    paths = list(Path(root).rglob(filename))
    if len(paths) != 1:
        raise ValueError(f"Expected one {filename}; configure its exact Input path, found {len(paths)}")
    return paths[0]


def notebook_run(*, code_root, input_root, output, dump=None, mapping=None, protocol=None,
                 parents=None, sample_rows=100_000, full_run_enabled=False, session_seconds=7 * 3600,
                 reserve_seconds=300, batch_rows=100_000, memory_limit="4GB", max_batches=None,
                 assignment_partitions=16, max_output_bytes=18_000_000_000, max_output_files=400,
                 notebook_started=None):
    settings = read_protocol(protocol or Path(code_root) / "knowledge/protocol.md")
    if sample_rows is None and not full_run_enabled:
        raise ValueError("Full extraction is disabled until research review and Kaggle sample benchmark pass")
    if parents is None:
        parents = []
        for path in Path(input_root).rglob("checkpoint.json"):
            state = json.loads(path.read_text(encoding="utf-8"))
            if "run_id" in state and "rules_sha256" in state:
                parents.append(path.parent)
    roots = [Path(output)] + [Path(root) for root in parents]
    checkpoint = discover_checkpoint(roots)
    if checkpoint:
        state = json.loads(checkpoint.read_text(encoding="utf-8"))
        if state["rules_sha256"] != value_hash(settings["rules"]):
            raise ValueError("Notebook Input checkpoint has incompatible research rules")
        if state["layout"]["max_rows"] != sample_rows:
            raise ValueError("Sample/full scope differs from the Input checkpoint; start a separate run")
        if state["settings"]["sources"] != settings["sources"]:
            raise ValueError("Notebook Input checkpoint has incompatible sources")
        manifest_path = checkpoint.parent / "manifest.json"
        if state["phase"] == "complete" and manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for name, digest in manifest["reports"].items():
                if file_hash(checkpoint.parent / name) != digest:
                    raise ValueError(f"Completed Output report checksum mismatch: {name}")
            resolve = artifact_resolver(checkpoint.parent, parents)
            for part in state["artifacts"]:
                resolve(part)
            print(f"A2 is already complete: {manifest_path}. No phase was rerun.")
            return json.loads((checkpoint.parent / "summary.json").read_text(encoding="utf-8"))
    dump = Path(dump) if dump else find_one(input_root, "freebase-rdf-latest.gz")
    mapping = Path(mapping) if mapping else find_one(input_root, "lastfm-links-recbole.zip")
    elapsed = time.monotonic() - notebook_started if notebook_started is not None else 0
    remaining = session_seconds - elapsed
    if remaining <= reserve_seconds:
        raise ValueError("Notebook setup exhausted the session budget; start a new session")
    return run(dump, mapping, output, settings, resume=checkpoint, parents=parents,
               batch_rows=batch_rows, memory_limit=memory_limit, session_seconds=remaining,
               reserve_seconds=reserve_seconds, max_rows=sample_rows, max_batches=max_batches,
               assignment_partitions=assignment_partitions, max_output_bytes=max_output_bytes,
               max_output_files=max_output_files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, default=ROOT / "knowledge/protocol.md")
    parser.add_argument("--package-code", type=Path, help="Create a code-only Kaggle Input ZIP; no extraction")
    parser.add_argument("--dump", type=Path, help="Verified local/Kaggle Input RDF or Gzip file")
    parser.add_argument("--mapping", type=Path, help="Verified mapping TSV or source ZIP")
    parser.add_argument("--output", type=Path, default=ROOT / "datasets/intermediate/a2/run_01")
    parser.add_argument("--resume", type=Path, help="Exact committed checkpoint JSON")
    parser.add_argument("--parent", type=Path, action="append", default=[],
                        help="Ancestor Output root; repeat as needed")
    parser.add_argument("--batch-rows", type=int, default=100_000)
    parser.add_argument("--batch-bytes", type=int, default=64 * 1024 ** 2)
    parser.add_argument("--memory-limit", default="4GB")
    parser.add_argument("--session-seconds", type=float, default=7 * 3600)
    parser.add_argument("--reserve-seconds", type=float, default=300)
    parser.add_argument("--max-rows", type=int, help="Restrict every scan to a prefix; labels outputs sample")
    parser.add_argument("--max-batches", type=int, help="Pause after this many committed work units")
    parser.add_argument("--assignment-partitions", type=int, default=16)
    parser.add_argument("--max-output-bytes", type=int, default=18_000_000_000)
    parser.add_argument("--max-output-files", type=int, default=400)
    args = parser.parse_args()
    if args.package_code:
        print(package_code(args.package_code, args.protocol))
        return
    if not args.dump or not args.mapping:
        parser.error("--dump and --mapping are required for extraction")
    settings = read_protocol(args.protocol)
    run(args.dump, args.mapping, args.output, settings, resume=args.resume, parents=args.parent,
        batch_rows=args.batch_rows, batch_bytes=args.batch_bytes, memory_limit=args.memory_limit,
        session_seconds=args.session_seconds, reserve_seconds=args.reserve_seconds,
        max_rows=args.max_rows, max_batches=args.max_batches, assignment_partitions=args.assignment_partitions,
        max_output_bytes=args.max_output_bytes, max_output_files=args.max_output_files)


if __name__ == "__main__":
    main()

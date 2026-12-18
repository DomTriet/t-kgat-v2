"""Extract and date a window-independent Freebase KG. See knowledge/docs/a2-spec.md."""

import argparse
import copy
from collections import Counter
from contextlib import ExitStack, contextmanager
import csv
import errno
import io
import json
from pathlib import Path
import platform
import shutil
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
from a2_graph import RECORD_COLUMNS, build_graph, plan_requests, refresh_views, select_records, unresolved_cvt_count
from a2_io import parse_record
from a2_time import assign_partition, prepare_assignment


CHECKPOINT_VERSION = 2
MODULES = (tuple(Path(__file__).parent.glob("a2_*.py"))
           + (Path(__file__).with_name("a2_kaggle.ipynb"), Path(__file__).with_name("requirements-a2.txt")))
# The only accepted legacy checkpoint is the immediately preceding build whose
# graph planner used the semantically equivalent OR-join.  Keeping this
# explicit, narrow migration allows S1-S7 lineage to resume after the query
# optimization while still rejecting arbitrary or stale code bundles.
LEGACY_EXTRACT_HASH = "4aaf0a86bde864402600e9ff764e82ebeb12c89961da1861e9595d7ad608e03e"
LEGACY_GRAPH_PLANNER_HASH = "f82f0793c06a950fb63ece8ab97ef2a35f2a007d3ce1161a44bbe535c770c8d6"
# Runtime-only DuckDB tuning migration.  The research rules and serialized
# evidence schema are unchanged, so checkpoints made by the immediately prior
# Kaggle bundle may resume with the bounded DuckDB settings below.
LEGACY_RUNTIME_TUNING_EXTRACT_HASH = "d83997ae7085abbd81c720c287873f48f5a0fc63cec95007db4df6a806c90ed"


class ResourceLimit(RuntimeError):
    """Stop at the last committed checkpoint without changing the research scope."""


def record_timing(state, name, seconds):
    metric = state.setdefault("timings", {}).setdefault(name, {"count": 0, "seconds": 0, "max_seconds": 0})
    metric["count"] += 1
    metric["seconds"] += seconds
    metric["max_seconds"] = max(metric["max_seconds"], seconds)


class RunBudget:
    """Admit measured files before publishing them; retain room for the final checkpoint."""

    def __init__(self, output, scratch, execution, started, state=None):
        self.output, self.scratch, self.execution = output, scratch, execution
        kaggle_root = Path("/kaggle/working")
        self.resource_root = kaggle_root if output.is_relative_to(kaggle_root) else output
        self.deadline = started + execution["session_seconds"]
        self.work_deadline = self.deadline - execution["reserve_seconds"]
        self.state = state
        self.index_reserve = 0
        self.created = []
        self.peaks = dict((state or {}).get("resource_peaks", {}))
        self.peak_lock = threading.Lock()

    def observe(self):
        output_size = output_bytes(self.resource_root)
        scratch_size = output_bytes(self.scratch)
        files = sum(path.is_file() for path in self.resource_root.rglob("*"))
        raw_bytes = (self.execution.get("source_preparation") or {}).get("raw_source_bytes", 0)
        process = psutil.Process()
        rss = process.memory_info().rss
        for child in process.children(recursive=True):
            try:
                rss += child.memory_info().rss
            except psutil.NoSuchProcess:
                pass
        with self.peak_lock:
            peaks = self.peaks
            for name, value in (("output_bytes", output_size), ("scratch_bytes", scratch_size),
                                ("raw_source_bytes", raw_bytes),
                                ("total_disk_bytes", output_size + scratch_size + raw_bytes), ("output_files", files),
                                ("rss_bytes", rss)):
                peaks[name] = max(peaks.get(name, 0), value)
        return output_size, files, scratch_size

    def check_work(self, estimate=0):
        largest = (self.state or {}).get("timings", {}).get("checkpoint", {}).get("max_seconds", 0)
        if time.monotonic() >= min(self.work_deadline, self.deadline - 2 * largest):
            raise ResourceLimit("Session processing budget reached; checkpoint reserve retained")
        self.check_capacity(estimate, 1)
        _, _, scratch_size = self.observe()
        if scratch_size + estimate > self.execution["max_scratch_bytes"]:
            raise ResourceLimit("Scratch budget reached; attach saved Output in a fresh session")

    def check_capacity(self, size, files, reserve_index=True):
        current_bytes, current_files, _ = self.observe()
        reserve = self.execution["output_reserve_bytes"] + (self.index_reserve if reserve_index else 0)
        if current_bytes + size + reserve > self.execution["max_output_bytes"]:
            raise ResourceLimit("Next work unit would exceed the Output byte budget")
        if current_files + files + 12 > self.execution["max_output_files"]:
            raise ResourceLimit("Next work unit would exceed the Output file budget")
        if min(shutil.disk_usage(self.output).free, shutil.disk_usage(self.scratch).free) < size + reserve:
            raise ResourceLimit("Insufficient filesystem free space for staging and checkpoint")
        if time.monotonic() >= self.deadline:
            raise ResourceLimit("Session closing deadline reached")

    def publish_file(self, staged, relative, reserve_index=True):
        self.check_capacity(staged.stat().st_size, 1, reserve_index)
        destination = self.output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.created.append(destination)
        shutil.copyfile(staged, destination)
        return destination

    def discard_uncommitted(self, state):
        keep = {part["name"] for part in state["artifacts"]}
        keep.update(part["name"] for part in (state.get("work"), state.get("index")) if part)
        for path in self.created:
            if path.relative_to(self.output).as_posix() not in keep:
                path.unlink(missing_ok=True)


@contextmanager
def interruptible_work(db, budget):
    """Interrupt long DuckDB queries on deadline, scratch pressure or low free space."""
    stop = threading.Event()

    def monitor():
        while not stop.wait(1):
            try:
                _, _, scratch_size = budget.observe()
                free = min(shutil.disk_usage(budget.output).free, shutil.disk_usage(budget.scratch).free)
                if (time.monotonic() >= budget.work_deadline
                        or scratch_size >= budget.execution["max_scratch_bytes"]
                        or free < budget.execution["output_reserve_bytes"]):
                    db.interrupt()
            except OSError:
                db.interrupt()

    timer = threading.Thread(target=monitor, daemon=True)
    timer.start()
    try:
        yield
    finally:
        stop.set()
        timer.join(timeout=2)


# 1. Verify actual input bytes and bind them to the protocol before creating outputs.
def verify_sources(dump, mapping, settings, deadline=None):
    result = {}
    for name, path in (("dump", Path(dump)), ("mapping", Path(mapping))):
        expected = settings["sources"][name]
        before = path.stat()
        if expected.get("bytes") is not None and before.st_size != expected["bytes"]:
            raise ValueError(f"{name} source byte size mismatch")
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


def checkpoint_code_compatible(saved_hashes):
    """Accept the current build or one explicit, semantics-preserving migration."""
    current = code_hashes()
    if saved_hashes == current:
        return True
    legacy = dict(current)
    legacy["a2_extract.py"] = LEGACY_EXTRACT_HASH
    legacy["a2_graph.py"] = LEGACY_GRAPH_PLANNER_HASH
    if saved_hashes == legacy:
        return True
    runtime_tuned = dict(current)
    runtime_tuned["a2_extract.py"] = LEGACY_RUNTIME_TUNING_EXTRACT_HASH
    return saved_hashes == runtime_tuned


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
        for name in ("a2-spec.md", "a2-kaggle-guide.md", "a2-source-audit.md"):
            path = ROOT / "knowledge/docs" / name
            archive.write(path, path.relative_to(ROOT).as_posix())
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
    if state.get("layout") != layout or not checkpoint_code_compatible(state.get("code_hashes", {})):
        raise ValueError("Checkpoint code or execution layout is incompatible")
    if state.get("index_version") != indexed_gzip.__version__:
        raise ValueError("Checkpoint Gzip index version is incompatible")
    for part in state["artifacts"] + [state["work"], state.get("index")]:
        if part:
            resolve(part)


def save_table(db, query, output, kind, budget=None):
    folder = output / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + ".parquet")
    temporary = ((budget.scratch / path.name) if budget else path.with_suffix(".tmp"))
    db.execute(f"COPY ({query}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary)])
    if budget:
        path = budget.publish_file(temporary, path.relative_to(output))
        temporary.unlink()
    else:
        temporary.replace(path)
    return {"name": path.relative_to(output).as_posix(),
            "sha256": file_hash(path, deadline=budget.deadline if budget else None), "kind": kind}


def save_frame(db, rows, columns, output, kind, budget=None):
    frame = pd.DataFrame(rows, columns=columns)
    db.register("frame_to_save", frame)
    try:
        return save_table(db, "SELECT * FROM frame_to_save", output, kind, budget)
    finally:
        db.unregister("frame_to_save")


def read_mapping(db, path, settings, output, batch_rows, budget=None):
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
        rejected = (budget.scratch if budget else output) / "mapping_errors.jsonl"
        with rejected.open("w", encoding="utf-8") as log:
            for line_number, row in enumerate(reader, 2):
                total += 1
                if budget and total % batch_rows == 0:
                    budget.check_work()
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
                    parts.append(save_frame(db, batch, ["item_id", "mid", "raw_mid"], output, "mapping", budget))
                    batch.clear()
            if batch:
                parts.append(save_frame(db, batch, ["item_id", "mid", "raw_mid"], output, "mapping", budget))
    if budget:
        staged = rejected
        rejected = budget.publish_file(staged, Path("mapping_errors.jsonl"))
        staged.unlink()
    parts.append({"name": rejected.relative_to(output).as_posix(), "sha256": file_hash(rejected),
                  "kind": "mapping_errors"})
    return parts, {"data_rows": total, "errors": dict(errors), "invalid_rows": sum(errors.values())}


# 2. Seal source batches, request frontiers and decoder indexes before publishing a checkpoint.
def commit_checkpoint(state, output, stream=None, budget=None):
    started = time.monotonic()
    if budget:
        with budget.peak_lock:
            state["resource_peaks"] = dict(budget.peaks)
    previous_index = state.get("index")
    if (stream is not None and state["compressed"] and
            (not state.get("index") or state["offset"] > state.get("index_coverage", -1))):
        folder = output / "indexes"
        folder.mkdir(exist_ok=True)
        name = uuid.uuid4().hex + ".gzidx"
        path = (budget.scratch if budget else folder) / name
        # indexed_gzip builds seek points on seek(), not on sequential read().
        # Discard this read-ahead buffer after committing; the raw decoder is reusable.
        before = time.monotonic()
        stream.raw.seek(state["offset"])
        record_timing(state, "index_build", time.monotonic() - before)
        before = time.monotonic()
        stream.raw.export_index(filename=str(path))
        record_timing(state, "index_export", time.monotonic() - before)
        if budget:
            staged = path
            path = budget.publish_file(staged, Path("indexes") / name, reserve_index=False)
            staged.unlink()
        state["index"] = {"name": path.relative_to(output).as_posix(), "sha256": file_hash(path),
                          "kind": "index"}
        state["index_coverage"] = state["offset"]
    previous_id = state.get("checkpoint_id")
    if previous_id:
        state["ancestors"].append(previous_id)
    state["checkpoint_id"] = uuid.uuid4().hex
    if budget:
        budget.check_capacity(len(json.dumps(state).encode("utf-8")) * 2, 1, reserve_index=False)
    record_timing(state, "checkpoint", time.monotonic() - started)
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
            before = time.monotonic()
            stream.import_index(filename=str(resolve(state["index"])))
            record_timing(state, "index_import", time.monotonic() - before)
    before = time.monotonic()
    stream.seek(state["offset"])
    record_timing(state, "index_seek", time.monotonic() - before)
    return stream


class SourceDecoder:
    """Reuse the indexed raw decoder, replacing its read-ahead buffer at each commit."""

    def __init__(self, dump, resolve):
        self.dump, self.resolve, self.raw = dump, resolve, None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.raw is not None:
            self.raw.close()

    @contextmanager
    def at_checkpoint(self, state):
        if self.raw is None:
            self.raw = open_dump(self.dump, state, self.resolve).detach()
        else:
            before = time.monotonic()
            self.raw.seek(state["offset"])
            record_timing(state, "index_seek", time.monotonic() - before)
        stream = io.BufferedReader(self.raw, buffer_size=128 * 1024)
        try:
            yield stream
        finally:
            stream.detach()


def scan_unit(db, state, settings, output, resolve, execution, budget, decoder):
    """Process bounded batches with one decoder, one data shard and one index export."""
    db.execute(f"CREATE OR REPLACE TEMP TABLE pending_records ({RECORD_COLUMNS})")
    db.execute("CREATE OR REPLACE TEMP TABLE requests AS SELECT * FROM read_parquet(?)",
               [str(resolve(state["work"]))])
    started, raw_bytes, eof = time.monotonic(), 0, False
    initial_rows = state["pass_rows"]
    with decoder.at_checkpoint(state) as stream:
        for _ in range(execution["checkpoint_batches"]):
            budget.check_work(execution["batch_bytes"] * 2)
            remaining = (None if execution["max_rows"] is None
                         else execution["max_rows"] - state["pass_rows"])
            before = time.monotonic()
            rows, counts, next_offset = read_batch(stream, state["offset"], execution["batch_rows"],
                                                  execution["batch_bytes"], remaining, budget)
            if not counts:
                eof = True
                break
            if rows:
                select_records(db, rows, settings["rules"])
                db.execute("INSERT INTO pending_records SELECT * FROM selected")
                db.execute("INSERT INTO retained_offsets SELECT byte_offset FROM selected")
            raw_bytes += next_offset - state["offset"]
            state["offset"] = next_offset
            state["pass_rows"] += sum(counts.values())
            current = Counter(state["pass_counts"].get(str(state["pass"]), {}))
            current.update(counts)
            state["pass_counts"][str(state["pass"])] = dict(current)
            record_timing(state, "processing_batch", time.monotonic() - before)
            budget.observe()
            if (raw_bytes >= execution["shard_bytes"]
                    or time.monotonic() - started >= execution["checkpoint_seconds"]):
                break
        retained = db.execute("SELECT count(*) FROM pending_records").fetchone()[0]
        if retained:
            state["artifacts"].append(save_table(db, "SELECT * FROM pending_records", output, "records", budget))
        state["retained_records"] = state.get("retained_records", 0) + retained
        state.setdefault("processing_samples", []).append({
            "pass": state["pass"], "source_offset": state["offset"],
            "record_visits": state["pass_rows"] - initial_rows,
            "retained_records": state["retained_records"], "seconds": time.monotonic() - started,
        })
        commit_checkpoint(state, output, stream, budget)
    return eof


def read_batch(stream, offset, batch_rows, batch_bytes, remaining, budget=None):
    rows, counts, size = [], Counter(), 0
    for index in range(batch_rows if remaining is None else min(batch_rows, remaining)):
        if budget and index % 1024 == 0 and time.monotonic() >= budget.work_deadline:
            raise ResourceLimit("RDF parsing reached the processing deadline")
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
    size = 0
    for path in output.rglob("*"):
        try:
            if path.is_file():
                size += path.stat().st_size
        except FileNotFoundError:
            pass  # A temporary file may be sealed or removed while monitoring.
    return size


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
                                       state.get("resource_peaks", {}).get("rss_bytes", 0),
                                       psutil.Process().memory_info().rss),
        "batch_rows": execution["batch_rows"], "memory_limit": execution["memory_limit"],
        "output_bytes": output_bytes(output), "execution_settings": execution,
        "partial": status != "complete", "protocol_sha256": settings["protocol_sha256"],
        "timestamped_facts_so_far": state.get("timestamped_facts", 0),
        "timings": state.get("timings", {}), "resource_peaks": state.get("resource_peaks", {}),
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
            "timings": state.get("timings", {}), "resource_peaks": state.get("resource_peaks", {}),
            "retained_records": state.get("retained_records", 0),
            "processing_samples": state.get("processing_samples", []),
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
def export_reports(db, state, resolve, output, budget=None):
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
        path = (budget.scratch if budget else output) / name
        db.execute(f"COPY ({query}) TO ? (FORMAT CSV, HEADER true)", [str(path)])
        if budget:
            budget.publish_file(path, Path(name))
            path.unlink()
    if budget:
        path = budget.scratch / "unresolved_cvt_facts.csv"
        db.execute("COPY unresolved_cvts TO ? (FORMAT CSV, HEADER true)", [str(path)])
        budget.publish_file(path, Path(path.name))
        path.unlink()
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
               "evidence_complete_within_scope": not state.get("unresolved_cvt_facts", 0), "scope": state["scope"],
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
            "timestamp_report.json", "next_session.md", "checkpoint.json", "benchmark.json",
            "unresolved_cvt_facts.csv")
                    if (output / name).is_file()},
    })


# 4. Resume exact committed work; extraction and assignment share this entry point on Kaggle/local.
def run(dump, mapping, output, settings, *, resume=None, parents=(), batch_rows=100_000,
        memory_limit="4GB", session_seconds=7 * 3600, reserve_seconds=300, max_batches=None,
        max_rows=None, assignment_partitions=16, batch_bytes=64 * 1024 ** 2,
        max_output_bytes=18_000_000_000, max_output_files=400, checkpoint_batches=10,
        checkpoint_seconds=600, shard_bytes=256 * 1024 ** 2, max_scratch_bytes=8_000_000_000,
        output_reserve_bytes=32 * 1024 ** 2, scratch_root=None, source_preparation=None):
    started = time.monotonic()
    if batch_rows <= 0 or batch_bytes <= 0 or assignment_partitions <= 0:
        raise ValueError("Batch sizes and assignment partitions must be positive")
    if max_output_files <= 0 or max_output_bytes <= 0 or (max_batches is not None and max_batches <= 0):
        raise ValueError("Output limits and work-unit limits must be positive")
    if min(checkpoint_batches, checkpoint_seconds, shard_bytes, max_scratch_bytes, output_reserve_bytes) <= 0:
        raise ValueError("Checkpoint, shard, scratch and reserve controls must be positive")
    if max_output_files < 16:
        raise ValueError("Output file budget cannot fit mandatory metadata and checkpoint files")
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
    before = time.monotonic()
    source = verify_sources(dump, mapping, settings, deadline=deadline)
    checksum_seconds = time.monotonic() - before
    source_stat = {str(path): (Path(path).stat().st_size, Path(path).stat().st_mtime_ns)
                   for path in (dump, mapping)}
    layout = {"max_rows": max_rows, "assignment_partitions": assignment_partitions}
    parent_roots = list(map(Path, parents))
    if resume:
        parent_roots.append(Path(resume).parent)
    resolve = artifact_resolver(output, parent_roots, deadline=deadline)
    state = json.loads(Path(resume).read_text(encoding="utf-8")) if resume else None
    before = time.monotonic()
    if state:
        validate_checkpoint(state, source, settings, layout, resolve)
    validation_seconds = time.monotonic() - before
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "run_status.json", {"status": "running", "scope": "sample" if max_rows else "full"})
    execution = {"batch_rows": batch_rows, "memory_limit": memory_limit, "session_seconds": session_seconds,
                 "reserve_seconds": reserve_seconds, "batch_bytes": batch_bytes,
                 "max_output_bytes": max_output_bytes, "max_output_files": max_output_files,
                 "checkpoint_batches": checkpoint_batches, "checkpoint_seconds": checkpoint_seconds,
                 "shard_bytes": shard_bytes, "max_scratch_bytes": max_scratch_bytes,
                 "output_reserve_bytes": output_reserve_bytes, "source_preparation": source_preparation, **layout}
    deadline = started + session_seconds - reserve_seconds
    units = 0
    temporary_root = (Path(scratch_root) if scratch_root else
                      Path(tempfile.gettempdir()) if Path("/kaggle/working").exists() else output.parent)
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="_a2_work_", dir=temporary_root) as work:
        budget = RunBudget(output, Path(work), execution, started, state)
        with (duckdb.connect(str(Path(work) / "staging.duckdb")) as db,
              SourceDecoder(dump, resolve) as decoder, interruptible_work(db, budget)):
            db.execute("SET memory_limit=?", [memory_limit])
            # Keep DuckDB's working set bounded on Kaggle's constrained RAM.
            db.execute("SET threads=2")
            db.execute("SET preserve_insertion_order=false")
            db.execute("SET TimeZone='UTC'")
            db.execute("SET temp_directory=?", [str(Path(work) / "spill")])
            spill_limit = min(max_scratch_bytes, max(1, shutil.disk_usage(work).free - output_reserve_bytes))
            db.execute("SET max_temp_directory_size=?", [f"{spill_limit}B"])
            try:
                if state is None:
                    budget.check_work()
                    parts, mapping_summary = read_mapping(db, mapping, settings, output, batch_rows, budget)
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
                    budget.state = state
                    refresh_views(db, state["artifacts"], resolve)
                    plan_requests(db, settings["rules"])
                    state["work"] = save_table(db, "SELECT * FROM requests", output, "work", budget)
                    commit_checkpoint(state, output, budget=budget)
                else:
                    state["parent_outputs"] = sorted(set(state.get("parent_outputs", []) +
                                                         [str(root) for root in parent_roots]))
                    if state["phase"] == "complete":
                        if (Path(resume).parent / "manifest.json").is_file():
                            raise FileExistsError("This checkpoint is already complete")
                        state["phase"] = "report"
                record_timing(state, "source_checksum", checksum_seconds)
                record_timing(state, "checkpoint_validation", validation_seconds)
                refresh_views(db, state["artifacts"], resolve)
                db.execute("CREATE OR REPLACE TEMP TABLE retained_offsets AS SELECT DISTINCT byte_offset FROM records")
                db.execute("CREATE INDEX retained_offset_lookup ON retained_offsets(byte_offset)")
                assignment_prepared = False
                publish_status(state, output, settings, execution, started, "running")
                last_progress = time.monotonic()
                initial_rows = sum(sum(counts.values()) for counts in state["pass_counts"].values())
                while state["phase"] != "complete":
                    if time.monotonic() >= deadline or (max_batches is not None and units >= max_batches):
                        break
                    index_size = resolve(state["index"]).stat().st_size if state.get("index") else 0
                    growth = (checkpoint_batches * batch_bytes // (4 * 1024 ** 2) + 2) * 32768
                    next_offset = state["offset"] + checkpoint_batches * batch_bytes
                    budget.index_reserve = (index_size + growth if state["compressed"]
                        and state["phase"] == "scan" and next_offset > state.get("index_coverage", -1) else 0)
                    budget.check_work()
                    if state["phase"] == "scan":
                        current = Path(dump).stat()
                        if (current.st_size, current.st_mtime_ns) != source_stat[str(dump)]:
                            raise ValueError("Dump source changed during extraction")
                        eof = scan_unit(db, state, settings, output, resolve, execution, budget, decoder)
                        if eof:
                            state["scope_bytes"] = state["offset"]
                            state["artifacts"].append(dict(state["work"], kind="done"))
                            refresh_views(db, state["artifacts"], resolve)
                            needed = plan_requests(db, settings["rules"])
                            if needed:
                                state["work"] = save_table(db, "SELECT * FROM requests", output, "work", budget)
                                state["pass"] += 1
                                state["offset"] = state["pass_rows"] = 0
                            else:
                                state["phase"] = "assign"
                            commit_checkpoint(state, output, budget=budget)
                    elif state["phase"] == "assign":
                        if not assignment_prepared:
                            refresh_views(db, state["artifacts"], resolve)
                            state["unresolved_routes"] = build_graph(db, settings["rules"])
                            state["unresolved_cvt_facts"] = unresolved_cvt_count(db, settings["rules"])
                            if state["unresolved_cvt_facts"] and state["scope"] == "full":
                                raise ValueError("Unresolved target CVT paths; preserve evidence and review schema routes")
                            prepare_assignment(db)
                            assignment_prepared = True
                        assign_partition(db, settings["rules"], state["partition"], assignment_partitions)
                        state["timestamped_facts"] = state.get("timestamped_facts", 0) + db.execute(
                            "SELECT count(timestamp) FROM assignments").fetchone()[0]
                        for table in ("assignments", "candidates"):
                            state["artifacts"].append(save_table(db, f"SELECT * FROM {table}", output, table, budget))
                        state["partition"] += 1
                        if state["partition"] == assignment_partitions:
                            state["phase"] = "report"
                        commit_checkpoint(state, output, budget=budget)
                    else:
                        if not assignment_prepared:
                            refresh_views(db, state["artifacts"], resolve)
                            state["unresolved_routes"] = build_graph(db, settings["rules"])
                            unresolved_cvt_count(db, settings["rules"])
                        export_reports(db, state, resolve, output, budget)
                        state["phase"] = "complete"
                        commit_checkpoint(state, output, budget=budget)
                    units += 1
                    state["peak_observed_rss_bytes"] = max(
                        state["peak_observed_rss_bytes"], psutil.Process().memory_info().rss)
                    if time.monotonic() - last_progress >= 10:
                        seconds = time.monotonic() - started
                        records = sum(sum(counts.values()) for counts in state["pass_counts"].values())
                        errors = sum(sum(value for key, value in counts.items()
                                         if key not in ("parsed", "non_record"))
                                     for counts in state["pass_counts"].values())
                        staged = state.get("retained_records", 0)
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
                commit_checkpoint(state, output, budget=budget)
                if status == "complete":
                    finalize_manifest(state, output, settings, execution, summary, resolve)
                print(f"A2 {status}: phase={state['phase']}, pass={state['pass']}, "
                      f"checkpoint={output / 'checkpoint.json'}", flush=True)
                return summary
            except (ResourceLimit, OSError, duckdb.InterruptException, duckdb.OutOfMemoryException,
                    duckdb.IOException) as error:
                disk_error = (isinstance(error, OSError) and not isinstance(error, TimeoutError)
                              and error.errno not in (errno.ENOSPC, errno.EDQUOT)
                              and getattr(error, "winerror", None) != 112)
                unknown_io = (isinstance(error, duckdb.IOException) and not any(marker in str(error).lower()
                              for marker in ("max_temp_directory_size", "no space", "disk full", "not enough space")))
                if disk_error or unknown_io:
                    if state:
                        publish_status(state, output, settings, execution, started, "failed", error=str(error))
                    raise
                checkpoint = output / "checkpoint.json"
                if not checkpoint.exists() and resume:
                    checkpoint = Path(resume)
                if state and checkpoint.exists():
                    state = json.loads(checkpoint.read_text(encoding="utf-8"))
                    budget.discard_uncommitted(state)
                    state["pause_reason"] = str(error) or "Processing deadline interrupted SQL"
                    budget.observe()
                    with budget.peak_lock:
                        state["resource_peaks"] = dict(budget.peaks)
                    summary = publish_status(state, output, settings, execution, started, "paused")
                    summary["pause_reason"] = state["pause_reason"]
                    state["elapsed_seconds"] = summary["total_seconds"]
                    # Metadata-only recovery uses the reserved space, even after work admission stops.
                    commit_checkpoint(state, output)
                    write_json(output / "summary.json", summary)
                    return summary
                write_json(output / "run_status.json", {"status": "failed", "error": str(error),
                           "scope": "sample" if max_rows else "full"})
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


def consolidate(checkpoint, output, parents=(), max_output_bytes=18_000_000_000,
                max_output_files=400, shard_bytes=256 * 1024 ** 2, memory_limit="4GB",
                session_seconds=7 * 3600, reserve_seconds=300):
    """Materialize one self-contained Output without changing facts or source position."""
    started = time.monotonic()
    checkpoint, output = Path(checkpoint), check_output_path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Consolidation output already exists")
    state = json.loads(checkpoint.read_text(encoding="utf-8"))
    if session_seconds <= reserve_seconds:
        raise ValueError("Consolidation duration must exceed its closing reserve")
    resolve = artifact_resolver(checkpoint.parent, parents, started + session_seconds - reserve_seconds)
    validate_checkpoint(state, state["source"], state["settings"], state["layout"], resolve)
    source_checkpoint = state["checkpoint_id"]
    output.mkdir(parents=True, exist_ok=True)
    execution = {"session_seconds": session_seconds, "reserve_seconds": reserve_seconds,
                 "max_output_bytes": max_output_bytes, "max_output_files": max_output_files,
                 "max_scratch_bytes": max_output_bytes, "output_reserve_bytes": 32 * 1024 ** 2}
    temporary_root = Path(tempfile.gettempdir()) if Path("/kaggle/working").exists() else output.parent
    with tempfile.TemporaryDirectory(prefix="_a2_compact_", dir=temporary_root) as work:
        budget = RunBudget(output, Path(work), execution, started, state)
        original = copy.deepcopy(state)
        try:
            with duckdb.connect() as db, interruptible_work(db, budget):
                db.execute("SET memory_limit=?", [memory_limit])
                db.execute("SET temp_directory=?", [str(Path(work) / "spill")])
                db.execute("SET max_temp_directory_size=?", [f"{max_output_bytes}B"])
                compacted = []
                for kind in sorted({part["kind"] for part in state["artifacts"]}):
                    parts = [part for part in state["artifacts"] if part["kind"] == kind]
                    group, size = [], 0
                    for part in parts + [None]:
                        if group and (part is None or size >= shard_bytes):
                            budget.check_work()
                            db.fetchall()
                            db.from_parquet(group).create_view("compact_input", replace=True)
                            compacted.append(save_table(db, "SELECT * FROM compact_input", output, kind, budget))
                            group, size = [], 0
                        if part:
                            path = resolve(part)
                            if path.suffix != ".parquet":
                                destination = Path(kind) / (uuid.uuid4().hex + path.suffix)
                                copied = budget.publish_file(path, destination)
                                compacted.append(dict(part, name=copied.relative_to(output).as_posix()))
                            else:
                                group.append(str(path))
                                size += path.stat().st_size
                for field in ("work", "index"):
                    if state.get(field):
                        part = state[field]
                        path = resolve(part)
                        copied = budget.publish_file(path, Path(field) / (uuid.uuid4().hex + path.suffix))
                        state[field] = dict(part, name=copied.relative_to(output).as_posix())
                state["artifacts"] = compacted
                state["consolidated_from"] = source_checkpoint
                state["parent_outputs"] = []
                if state["phase"] == "complete":
                    state["phase"] = "report"
                commit_checkpoint(state, output, budget=budget)
                summary = {"status": "paused", "scope": state["scope"], "phase": state["phase"],
                           "source": state["source"], "protocol_sha256": state["settings"]["protocol_sha256"],
                           "execution_settings": execution, "total_seconds": time.monotonic() - started,
                           "checkpoint": "checkpoint.json", "resource_peaks": state.get("resource_peaks", {}),
                           "consolidated_from": source_checkpoint, "self_contained": True}
                write_json(output / "summary.json", summary)
                write_json(output / "run_status.json", summary)
                (output / "next_session.md").write_text(
                    "Save this Output. For extraction, attach this compacted Output plus original code/raw Inputs.\n"
                    "Prior ancestor Outputs are no longer required. Set MODE='extract' in the same notebook.\n",
                    encoding="utf-8")
                return summary
        except BaseException:
            budget.discard_uncommitted(original)
            raise


def benchmark_run(*, output, input_root, sample_sizes=(100_000, 500_000), checkpoint_cadences=(1, 10),
                  **options):
    """Resume a sample-only cadence/retention matrix in the same Kaggle notebook."""
    if any(size is None or size <= 0 for size in sample_sizes):
        raise ValueError("Benchmark domains must be finite positive sample sizes")
    started = options.pop("notebook_started", time.monotonic())
    configured_parents = options.pop("parents", None)
    available = (list(map(Path, configured_parents)) if configured_parents is not None else
                 [path.parent for path in Path(input_root).rglob("checkpoint.json")])
    summaries = []
    for size in sample_sizes:
        for cadence in checkpoint_cadences:
            profile = f"n{size}_c{cadence}"
            parents = [path for path in available if profile in path.parts]
            summary = notebook_run(output=Path(output) / profile, input_root=input_root, parents=parents,
                                   sample_rows=size, checkpoint_batches=cadence,
                                   full_run_enabled=False, notebook_started=started, **options)
            summaries.append(dict(profile=profile, **summary))
            if summary["status"] != "complete":
                return dict(summary, profiles=summaries, benchmark_profile=profile)
    return {"status": "complete", "scope": "sample", "profiles": summaries, "benchmark_only": True}


def compare_outputs(left, right, output, parents=(), memory_limit="4GB", session_seconds=7 * 3600,
                    reserve_seconds=300, max_output_bytes=18_000_000_000, max_output_files=400,
                    max_scratch_bytes=8_000_000_000):
    """Compare logical multisets, including duplicate counts, across packaging/session layouts."""
    started = time.monotonic()
    if session_seconds <= reserve_seconds:
        raise ValueError("Comparison duration must exceed its closing reserve")
    roots = [Path(left), Path(right)]
    states = [json.loads((root / "checkpoint.json").read_text(encoding="utf-8")) for root in roots]
    if any(state["phase"] != "complete" for state in states):
        raise ValueError("Comparison requires two completed sample runs")
    if any(state["scope"] != "sample" for state in states):
        raise ValueError("Benchmark comparison is limited to sample runs")
    for field in ("source_fingerprint", "rules_sha256", "layout"):
        if states[0][field] != states[1][field]:
            raise ValueError(f"Benchmark comparison has different {field}")
    output = check_output_path(output)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Comparison output already exists")
    resolvers = [artifact_resolver(root, parents, started + session_seconds - reserve_seconds) for root in roots]
    for state, resolve in zip(states, resolvers):
        validate_checkpoint(state, state["source"], state["settings"], state["layout"], resolve)
    counts = {}
    output.mkdir(parents=True, exist_ok=True)
    execution = dict(session_seconds=session_seconds, reserve_seconds=reserve_seconds,
                     max_output_bytes=max_output_bytes, max_output_files=max_output_files,
                     max_scratch_bytes=max_scratch_bytes, output_reserve_bytes=32 * 1024 ** 2)
    temporary_root = Path(tempfile.gettempdir()) if Path("/kaggle/working").exists() else output.parent
    with tempfile.TemporaryDirectory(prefix="_a2_compare_", dir=temporary_root) as work:
        budget = RunBudget(output, Path(work), execution, started)
        with duckdb.connect() as db, interruptible_work(db, budget):
            db.execute("SET memory_limit=?", [memory_limit])
            db.execute("SET temp_directory=?", [work])
            db.execute("SET max_temp_directory_size=?", [f"{max_scratch_bytes}B"])
            for kind in ("mapping", "records", "assignments", "candidates"):
                budget.check_work()
                if not any(part["kind"] == kind for state in states for part in state["artifacts"]):
                    counts[kind] = 0
                    continue
                for name, state, resolve in zip(("a", "b"), states, resolvers):
                    paths = [str(resolve(part)) for part in state["artifacts"] if part["kind"] == kind]
                    if not paths:
                        raise ValueError(f"Benchmark differs in presence of {kind} artifacts")
                    db.fetchall()
                    db.from_parquet(paths).create_view(name, replace=True)
                counts[kind] = db.execute("""SELECT count(*) FROM (
                    (SELECT * FROM a EXCEPT ALL SELECT * FROM b)
                    UNION ALL (SELECT * FROM b EXCEPT ALL SELECT * FROM a))""").fetchone()[0]
    result = {"status": "complete", "scope": "sample", "equal": not any(counts.values()),
              "differing_rows": counts, "checkpoints": [state["checkpoint_id"] for state in states]}
    write_json(output / "comparison.json", result)
    return result


# 5. Keep notebook orchestration thin and use the same run() as the CLI.
def find_one(root, filename):
    paths = list(Path(root).rglob(filename))
    if len(paths) != 1:
        raise ValueError(f"Expected one {filename}; configure its exact Input path, found {len(paths)}. "
                         "Attach original compressed bytes, or use notebook RAW_SOURCE_MODE='scratch_download'.")
    return paths[0]


def notebook_run(*, code_root, input_root, output, dump=None, mapping=None, protocol=None,
                 parents=None, sample_rows=100_000, full_run_enabled=False, session_seconds=7 * 3600,
                 reserve_seconds=300, batch_rows=100_000, memory_limit="4GB", max_batches=None,
                 assignment_partitions=16, max_output_bytes=18_000_000_000, max_output_files=400,
                 notebook_started=None, checkpoint_batches=10, checkpoint_seconds=600,
                 shard_bytes=256 * 1024 ** 2, max_scratch_bytes=8_000_000_000,
                 output_reserve_bytes=32 * 1024 ** 2, scratch_root=None, source_preparation=None):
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
            validate_checkpoint(state, state["source"], settings, state["layout"], resolve)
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
               max_output_files=max_output_files, checkpoint_batches=checkpoint_batches,
               checkpoint_seconds=checkpoint_seconds, shard_bytes=shard_bytes,
               max_scratch_bytes=max_scratch_bytes, output_reserve_bytes=output_reserve_bytes,
               scratch_root=scratch_root, source_preparation=source_preparation)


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
    parser.add_argument("--checkpoint-batches", type=int, default=10)
    parser.add_argument("--checkpoint-seconds", type=float, default=600)
    parser.add_argument("--shard-bytes", type=int, default=256 * 1024 ** 2)
    parser.add_argument("--max-scratch-bytes", type=int, default=8_000_000_000)
    parser.add_argument("--output-reserve-bytes", type=int, default=32 * 1024 ** 2)
    parser.add_argument("--scratch-root", type=Path)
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
        max_output_bytes=args.max_output_bytes, max_output_files=args.max_output_files,
        checkpoint_batches=args.checkpoint_batches, checkpoint_seconds=args.checkpoint_seconds,
        shard_bytes=args.shard_bytes, max_scratch_bytes=args.max_scratch_bytes,
        output_reserve_bytes=args.output_reserve_bytes, scratch_root=args.scratch_root)


if __name__ == "__main__":
    main()

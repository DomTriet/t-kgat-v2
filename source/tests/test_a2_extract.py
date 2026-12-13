"""Check A2 against hand-computed RDF graphs and interrupted executions."""

import copy
from datetime import datetime, timezone
import gzip
import io
import json
from pathlib import Path
import subprocess
import random
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import duckdb


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source/data/extraction"))
import a2_extract as a2
from a2_io import ASSIGNMENT_MODES, NS, SUPPORTED_RULES, file_hash, normalize_mid, read_protocol
from a2_io import parse_record
from a2_time import normalize_date


def resource(subject, predicate, obj):
    return f"<{NS + subject}> <{NS + predicate}> <{NS + obj}> .\n".encode()


def literal(subject, predicate, value, datatype="date"):
    suffix = f"^^<http://www.w3.org/2001/XMLSchema#{datatype}>" if datatype else ""
    return f'<{NS + subject}> <{NS + predicate}> "{value}"{suffix} .\n'.encode()


def epoch(year, month, day):
    return (datetime(year, month, day, 23, 59, 59, tzinfo=timezone.utc)
            - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds()


def fixture_rules():
    return dict(SUPPORTED_RULES, timestamp_rules=dict(ASSIGNMENT_MODES),
                type_expansion="terminal", cvt_routes=[])


class A2Tests(unittest.TestCase):
    def setUp(self):
        base = ROOT / "datasets/intermediate/a2"
        base.mkdir(exist_ok=True)
        self.work = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.mapping = self.root / "links.tsv"
        self.mapping.write_text("org_id\tfreebase_id\n001\t/m/seed\n001\tm.seed\n", encoding="utf-8")
        self.dump = self.root / "source.nt"

    def settings(self, rules=None):
        data = {"version": 1, "review_status": "pending", "rules": rules or fixture_rules(),
                "sources": {name: {"url": f"fixture://{name}", "revision": "fixture-v1", "sha256": file_hash(path)}
                            for name, path in (("dump", self.dump), ("mapping", self.mapping))}}
        protocol = self.root / "protocol.md"
        protocol.write_text("Fixture protocol; not the research protocol.\n\n```a2-settings\n"
                            + json.dumps(data) + "\n```\n", encoding="utf-8")
        return read_protocol(protocol)

    def execute(self, output="result", settings=None, **kwargs):
        return a2.run(self.dump, self.mapping, self.root / output, settings or self.settings(),
                      max_rows=10000, assignment_partitions=2, batch_rows=kwargs.pop("batch_rows", 5),
                      reserve_seconds=0, session_seconds=120, **kwargs)

    def graph_fixture(self):
        edges = [
            ("m.seed", "common.topic.notable_types", "music.recording"),
            ("m.seed", "music.recording.releases", "m.release1"),
            ("m.seed", "music.recording.releases", "m.release2"),
            ("m.seed", "music.recording.artist", "m.artist"),
            ("m.seed", "music.recording.engineer", "m.engineer"),
            ("m.seed", "music.recording.producer", "m.producer"),
            ("m.seed", "music.recording.canonical_version", "m.single"),
            ("m.seed", "music.recording.song", "m.composition"),
            ("m.seed", "music.recording.featured_artists", "m.featured"),
            ("m.single", "music.single.versions", "m.seed"),
            ("m.other", "music.recording.artist", "m.artist"),
            ("m.other", "music.recording.releases", "m.release3"),
            ("m.other", "music.recording.producer", "m.outside"),
            ("m.unrelated", "common.topic.notable_types", "music.recording"),
            ("m.seed", "music.recording.artist", "m.artist"),
        ]
        dates = [literal("m.seed", "music.recording.date", "1999-02", "gYearMonth"),
                 literal("m.release1", "music.release.release_date", "2000", "gYear"),
                 literal("m.release2", "music.release.release_date", "2001-01-01"),
                 literal("m.other", "music.recording.date", "2001-02-30"),
                 literal("m.release3", "music.release.release_date", "2002", "gYear"),
                 literal("m.artist", "people.person.date_of_birth", "1950", "gYear")]
        return dates + [resource(*edge) for edge in edges] + [b"broken RDF\n", b"\xff\n"]

    def assignments(self, root):
        files = list((root / "assignments").glob("*.parquet"))
        with duckdb.connect() as db:
            return db.execute("""SELECT h,p,t,hop,timestamp,date_source,"precision",missing_reason
                FROM read_parquet(?) ORDER BY h,p,t""", [[str(path) for path in files]]).fetchall()

    def test_all_relations_two_hops_dates_errors_and_output_contract(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        summary = self.execute(batch_rows=3)
        rows = self.assignments(self.root / "result")
        self.assertEqual((summary["status"], summary["facts"], summary["dated"], summary["undated"]),
                         ("complete", 11, 8, 3))
        self.assertEqual(len(rows), 11)
        artist = next(row for row in rows if row[:3] == (NS + "m.seed", NS + "music.recording.artist", NS + "m.artist"))
        self.assertEqual(artist[4:7], (epoch(1999, 2, 28), "semantic_inferred", "month"))
        other = next(row for row in rows if row[0] == NS + "m.other")
        self.assertEqual(other[3:7], (2, epoch(2002, 12, 31), "entity_existence", "year"))
        self.assertFalse(any(row[0] == NS + "m.unrelated" or row[2] == NS + "m.outside" for row in rows))
        for row in rows:
            if row[1] in (NS + "common.topic.notable_types", NS + "music.recording.canonical_version",
                          NS + "music.single.versions"):
                self.assertIsNone(row[4])
        manifest = json.loads((self.root / "result/manifest.json").read_text())
        for name, digest in manifest["reports"].items():
            self.assertEqual(file_hash(self.root / "result" / name), digest)
        self.assertEqual(manifest["scope"], "sample")
        self.assertEqual(summary["mapping"]["duplicate_links"], 1)
        with self.assertRaises(FileExistsError):
            self.execute()
        self.assertGreater(summary["errors"]["invalid_rdf"], 0)
        self.assertGreater(summary["errors"]["invalid_utf8"], 0)

    def test_batch_and_input_order_invariance(self):
        lines = self.graph_fixture()
        self.dump.write_bytes(b"".join(lines))
        self.execute("forward", batch_rows=2)
        self.dump.write_bytes(b"".join(reversed(lines)))
        self.execute("reverse", batch_rows=30)
        self.assertEqual(self.assignments(self.root / "forward"), self.assignments(self.root / "reverse"))

    def test_multiple_recording_dates_use_earliest_same_semantics(self):
        self.dump.write_bytes(b"".join(self.graph_fixture())
                              + literal("m.seed", "music.recording.date", "1998", "gYear")
                              + literal("m.seed", "music.recording.date", "2010-01-01"))
        self.execute(batch_rows=30)
        row = next(row for row in self.assignments(self.root / "result")
                   if row[:2] == (NS + "m.seed", NS + "music.recording.artist"))
        self.assertEqual(row[4:7], (epoch(1998, 12, 31), "semantic_inferred", "year"))

    def test_empty_mapping_and_invalid_rdf_reconcile_zero_facts(self):
        self.mapping.write_text("org_id\tfreebase_id\n", encoding="utf-8")
        self.dump.write_bytes(b"invalid RDF\n")
        summary = self.execute()
        self.assertEqual((summary["facts"], summary["dated"], summary["undated"]), (0, 0, 0))
        self.assertEqual(summary["mapping"]["unique_items"], 0)

    def test_gzip_resume_new_output_and_offline_reassignment(self):
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        settings = self.settings()
        self.execute("continuous", settings=settings, batch_rows=9)
        output, parents, checkpoint = "paused", [], None
        for index in range(80):
            summary = self.execute(output, settings=settings, batch_rows=7, max_batches=5,
                                   resume=checkpoint, parents=parents)
            path = self.root / output
            if summary["status"] == "complete":
                break
            self.assertFalse((path / "manifest.json").exists())
            parents.append(path)
            checkpoint = path / "checkpoint.json"
            output = f"continuation_{index}"
        else:
            self.fail("Resume did not converge")
        resolver = a2.artifact_resolver(path, parents)
        state = json.loads((path / "checkpoint.json").read_text())
        assignment_paths = [str(resolver(part)) for part in state["artifacts"] if part["kind"] == "assignments"]
        with duckdb.connect() as db:
            resumed = db.execute("""SELECT h,p,t,hop,timestamp,date_source,"precision",missing_reason
                FROM read_parquet(?) ORDER BY h,p,t""", [assignment_paths]).fetchall()
        self.assertEqual(resumed, self.assignments(self.root / "continuous"))
        self.dump.unlink()
        self.mapping.unlink()
        with patch.object(a2, "verify_sources", side_effect=AssertionError("No source access allowed")):
            a2.recompute(path, self.root / "recomputed", settings, parents=parents)
        self.assertEqual(resumed, self.assignments(self.root / "recomputed"))

    def test_resume_rejects_source_and_rules_before_writes(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        self.execute(settings=settings, max_batches=1)
        output = self.root / "result"
        before = {path.name: path.read_bytes() for path in output.glob("*.json")}
        changed = copy.deepcopy(settings)
        changed["rules"]["type_expansion"] = "unrestricted"
        with self.assertRaisesRegex(ValueError, "research rules"):
            self.execute(settings=changed, resume=output / "checkpoint.json")
        self.dump.write_bytes(self.dump.read_bytes() + b"# changed\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.execute(settings=settings, resume=output / "checkpoint.json")
        changed["sources"]["dump"]["sha256"] = file_hash(self.dump)
        with self.assertRaisesRegex(ValueError, "source is incompatible"):
            self.execute(settings=changed, resume=output / "checkpoint.json")
        self.assertEqual(before, {path.name: path.read_bytes() for path in output.glob("*.json")})

    def test_publication_failure_replays_uncommitted_data(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        self.execute(settings=settings, max_batches=1)
        original = a2.write_json
        failed = False

        def fail_checkpoint(path, value):
            nonlocal failed
            if Path(path).name == "checkpoint.json" and not failed:
                failed = True
                raise OSError("Injected checkpoint publication failure")
            return original(path, value)

        with patch.object(a2, "write_json", side_effect=fail_checkpoint):
            with self.assertRaises(OSError):
                self.execute(settings=settings, resume=self.root / "result/checkpoint.json")
        self.assertFalse((self.root / "result/manifest.json").exists())
        result = self.execute(settings=settings, resume=self.root / "result/checkpoint.json", batch_rows=13)
        self.assertEqual((result["facts"], result["dated"]), (11, 8))

    def test_cvt_semantic_hop_role_and_direct_date(self):
        rules = fixture_rules()
        route = {"relation": "music.recording.artist", "entry": "music.recording.artist",
                 "exit": "test.credit.artist", "cvt_type": "test.credit", "from": "test.credit.from",
                 "to": "test.credit.to", "mode": "relation", "filters": {"test.credit.role": "m.performer"}}
        rules["cvt_routes"] = [route]
        lines = [
            literal("test.credit", "freebase.type_hints.mediator", "true", "boolean"),
            resource("music.recording.artist", "type.property.expected_type", "test.credit"),
            resource("m.credit", "type.object.type", "test.credit"),
            resource("m.wrong", "type.object.type", "test.credit"),
            resource("m.seed", "music.recording.artist", "m.credit"),
            resource("m.seed", "music.recording.artist", "m.wrong"),
            resource("m.credit", "test.credit.artist", "m.artist"),
            resource("m.credit", "test.credit.role", "m.performer"),
            resource("m.wrong", "test.credit.artist", "m.artist"),
            resource("m.wrong", "test.credit.role", "m.other_role"),
            literal("m.credit", "test.credit.from", "2000", "gYear"),
            literal("m.credit", "test.credit.to", "2001", "gYear"),
            literal("m.wrong", "test.credit.from", "1900", "gYear"),
            literal("m.seed", "music.recording.date", "1990", "gYear"),
            resource("m.artist", "music.recording.producer", "m.second"),
        ]
        for predicate in ("test.credit.artist", "test.credit.from", "test.credit.to", "test.credit.role"):
            lines.append(resource(predicate, "type.property.schema", "test.credit"))
        lines.append(resource("test.credit.from", "type.property.expected_type", "type.datetime"))
        self.dump.write_bytes(b"".join(reversed(lines)))
        result = self.execute(settings=self.settings(rules), batch_rows=2)
        rows = self.assignments(self.root / "result")
        self.assertEqual(result["facts"], 2)
        artist = next(row for row in rows if row[0] == NS + "m.seed")
        self.assertEqual(artist[2:7], (NS + "m.artist", 1, epoch(2000, 12, 31), "direct", "year"))
        self.assertEqual(next(row[3] for row in rows if row[2] == NS + "m.second"), 2)

    def test_mapping_zip_integrity_and_invalid_rows(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        body = b"org_id\tfreebase_id\n001\t/m/seed\nbad\tnot-a-mid\n"
        self.mapping = self.root / "links.zip"
        with zipfile.ZipFile(self.mapping, "w") as archive:
            archive.writestr("item_links.tsv", body)
        settings = self.settings()
        import hashlib
        settings["sources"]["mapping"].update(member="item_links.tsv", member_sha256=hashlib.sha256(body).hexdigest())
        result = self.execute(settings=settings)
        self.assertEqual(result["mapping"]["invalid_rows"], 1)
        settings["sources"]["mapping"]["member_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "member checksum"):
            self.execute("bad_member", settings=settings)

    def test_current_protocol_and_unreviewed_full_run_are_blocked(self):
        with self.assertRaisesRegex(ValueError, "a2-settings"):
            read_protocol()
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        with self.assertRaisesRegex(ValueError, "reviewed"):
            a2.run(self.dump, self.mapping, self.root / "blocked", self.settings())
        self.assertFalse((self.root / "blocked").exists())

    def test_code_bundle_contains_code_provenance_and_no_data(self):
        path = a2.package_code(self.root / "code.zip")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("source/data/extraction/a2_kaggle.ipynb", archive.namelist())
            self.assertIn("knowledge/protocol.md", archive.namelist())
            self.assertFalse(any(name.startswith("datasets/") for name in archive.namelist()))
            metadata = json.loads(archive.read("code_revision.json"))
            self.assertEqual(metadata["code_hashes"], a2.code_hashes())
            self.assertTrue(metadata["commit"])
        with self.assertRaises(FileExistsError):
            a2.package_code(path)

    def test_corrupted_saved_index_is_rejected(self):
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        settings = self.settings()
        self.execute(settings=settings, max_batches=1)
        checkpoint = self.root / "result/checkpoint.json"
        state = json.loads(checkpoint.read_text())
        (self.root / "result" / state["index"]["name"]).write_bytes(b"corrupted index")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.execute(settings=settings, resume=checkpoint)

    def test_failure_during_final_publication_can_be_recovered(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        original = a2.write_json

        def fail_manifest(path, value):
            if Path(path).name == "manifest.json":
                raise OSError("Injected final manifest failure")
            return original(path, value)

        with patch.object(a2, "write_json", side_effect=fail_manifest):
            with self.assertRaises(OSError):
                self.execute(settings=settings, batch_rows=50)
        summary = self.execute(settings=settings, resume=self.root / "result/checkpoint.json")
        self.assertEqual((summary["status"], summary["facts"]), ("complete", 11))

    def test_notebook_cells_in_fresh_processes_resume_from_input(self):
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        self.settings()
        notebook = ROOT / "source/data/extraction/a2_kaggle.ipynb"
        configuration = {
            "INPUT_ROOT": str(self.root), "CODE_ROOT": str(ROOT),
            "PROTOCOL_PATH": str(self.root / "protocol.md"), "DUMP_PATH": str(self.dump),
            "MAPPING_PATH": str(self.mapping), "OUTPUT_ROOT": str(self.root / "book_first"),
            "SAMPLE_ROWS": 10000, "MAX_WORK_UNITS": 2, "BATCH_ROWS": 8,
            "ASSIGNMENT_PARTITIONS": 2, "RESERVE_SECONDS": 0, "SESSION_SECONDS": 120,
        }
        script = """
import json, sys
from pathlib import Path
notebook = json.loads(Path(sys.argv[1]).read_text())
configuration = json.loads(sys.argv[2])
namespace = {}
for cell in notebook['cells']:
    if cell['cell_type'] != 'code':
        continue
    assert cell['execution_count'] is None and not cell['outputs']
    exec(compile(''.join(cell['source']), '<a2-notebook>', 'exec'), namespace)
    if 'a2-config' in cell['metadata'].get('tags', []):
        namespace.update({key: Path(value) if key.endswith(('_ROOT', '_PATH')) else value
                          for key, value in configuration.items()})
"""
        for name, limit in (("book_first", 2), ("book_second", None)):
            configuration.update(OUTPUT_ROOT=str(self.root / name), MAX_WORK_UNITS=limit)
            result = subprocess.run([sys.executable, "-c", script, str(notebook), json.dumps(configuration)],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        summary = json.loads((self.root / "book_second/summary.json").read_text())
        self.assertEqual((summary["status"], summary["facts"]), ("complete", 11))


class ParsingTests(unittest.TestCase):
    def test_exported_gzip_index_seeks_without_replaying_the_prefix(self):
        import indexed_gzip

        base = ROOT / "datasets/intermediate/a2"
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            root = Path(directory)
            data = random.Random(7).randbytes(8 * 1024 ** 2)
            path = root / "source.gz"
            compressed = gzip.compress(data, mtime=0)
            path.write_bytes(compressed)
            state = {"compressed": True, "index": None, "offset": 0, "ancestors": []}
            resolve = a2.artifact_resolver(root, [])
            with a2.open_dump(path, state, resolve) as stream:
                stream.read(6 * 1024 ** 2)
                state["offset"] = stream.tell()
                a2.commit_checkpoint(state, root, stream)

            class CountedReader(io.BytesIO):
                received = 0

                def read(self, size=-1):
                    value = super().read(size)
                    self.received += len(value)
                    return value

                def readinto(self, buffer):
                    count = super().readinto(buffer)
                    self.received += count
                    return count

            counted = CountedReader(compressed)
            original = indexed_gzip.IndexedGzipFile

            def reopen(**kwargs):
                kwargs.pop("filename")
                return original(fileobj=counted, **kwargs)

            with patch.object(a2.indexed_gzip, "IndexedGzipFile", side_effect=reopen):
                with a2.open_dump(path, state, resolve) as stream:
                    self.assertEqual(stream.read(100), data[state["offset"]:state["offset"] + 100])
                    self.assertLess(counted.received, state["offset"])

    def test_mid_and_rdf_lexical_preservation(self):
        for value in ("m.abc", "/m/abc", NS + "m.abc"):
            self.assertEqual(normalize_mid(value), NS + "m.abc")
        with self.assertRaises(ValueError):
            normalize_mid("m.bad id")
        terms, error = parse_record(literal("m.a", "test.date", "2000", "gYear"))
        self.assertIsNone(error)
        self.assertEqual(terms[2], "2000")
        terms, error = parse_record(f'<{NS}m.a> <{NS}test.name> "line\\nquote\\\""@en .\n'.encode())
        self.assertEqual(terms[2], 'line\nquote"')
        self.assertEqual(terms[5], "en")
        self.assertEqual(parse_record(b"\xff\n")[1], "invalid_utf8")
        self.assertEqual(parse_record(b"# comment\n")[1], "non_record")

    def test_partial_dates_invalid_dates_january_and_utc(self):
        cases = [("2000", epoch(2000, 12, 31), "year"),
                 ("2000-02", epoch(2000, 2, 29), "month"),
                 ("1900-02", epoch(1900, 2, 28), "month"),
                 ("2000-01-01", epoch(2000, 1, 1), "day"),
                 ("1969-12-31", -1, "day")]
        for value, expected, precision in cases:
            result = normalize_date(value)
            self.assertEqual((result["timestamp"], result["precision"]), (expected, precision))
        self.assertEqual(normalize_date("1970-01-01T01:00:00+01:00")["timestamp"], 0)
        self.assertEqual(normalize_date("2001-02-29")["error"], "invalid_date")
        self.assertEqual(normalize_date("2000-01-01T00:00:00")["error"], "ambiguous_timezone")


if __name__ == "__main__":
    unittest.main()

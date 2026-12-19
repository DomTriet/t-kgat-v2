"""Check A2 against hand-computed RDF graphs and interrupted executions."""

import copy
import errno
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import random
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import duckdb


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "source/data/extraction"))
import a2_extract as a2
from a2_io import ASSIGNMENT_MODES, NS, SUPPORTED_RULES, file_hash, normalize_mid, read_protocol
from a2_io import parse_record
from a2_io import download_sources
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
        return (dates + [resource(*edge) for edge in edges]
                + [literal("m.seed", "type.object.name", "Fake Flowers R.I.P. #3", ""),
                   b"broken RDF\n", b"\xff\n"])

    def test_rdf_literal_punctuation_is_not_a_comment(self):
        values = [
            ('Fake Flowers R.I.P. #3', 'Fake Flowers R.I.P. #3'),
            ('A . # comment-looking text', 'A . # comment-looking text'),
            ('A.#3', 'A.#3'),
            (r'A \"quoted . # title\"', 'A "quoted . # title"'),
        ]
        suffixes = [("", "", ""), ("@en", "", "en"), ("@en-GB", "", "en-GB"),
                    ('^^<http://www.w3.org/2001/XMLSchema#string>',
                     'http://www.w3.org/2001/XMLSchema#string', "")]
        for encoded, value in values:
            for suffix, datatype, language in suffixes:
                for comment in ("", ' # Real comment. # "unclosed'):
                    with self.subTest(value=encoded, suffix=suffix, comment=comment):
                        raw = (f'<{NS}m.seed>\t<{NS}type.object.name>\t'
                               f'"{encoded}"{suffix}\t.{comment}\n').encode()
                        self.assertEqual(parse_record(raw),
                                         ((NS + "m.seed", NS + "type.object.name", value,
                                           "literal", datatype, language), None))

    def test_rdf_comments_preserve_other_terms_and_reject_malformed_literals(self):
        for token, value, kind in ((f'<{NS}m.target#part>', NS + "m.target#part", "resource"),
                                   ("_:target", "_:target", "resource"),
                                   ("1.25", "1.25", "bare"), ("true", "true", "bare")):
            with self.subTest(token=token):
                raw = f'<{NS}m.seed> <{NS}test.value> {token} . # Comment. # trailing\n'.encode()
                self.assertEqual(parse_record(raw),
                                 ((NS + "m.seed", NS + "test.value", value, kind, "", ""), None))
        for token in ('"unclosed . # text', '"ok"@en garbage', '"ok"^^<unclosed',
                      '"ok"@', '"ok" "another literal"', r'"bad\q . # text"'):
            with self.subTest(token=token):
                raw = f'<{NS}m.seed> <{NS}test.value> {token} .\n'.encode()
                self.assertEqual(parse_record(raw), (None, "invalid_rdf"))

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
        changed["rules"]["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "test.credit",
                                          "exit": "test.artist", "cvt_type": "test.credit",
                                          "from": None, "to": None, "mode": "relation", "filters": {}}]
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

    def test_cvt_resolution_is_per_instance_and_path(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "music.recording.artist",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": "test.credit.from", "to": None, "mode": "relation",
                                "filters": {"test.credit.role": "m.performer"}}]
        lines = [literal("test.credit", "freebase.type_hints.mediator", "true", "boolean"),
                 literal("test.other", "freebase.type_hints.mediator", "true", "boolean"),
                 resource("music.recording.artist", "type.property.expected_type", "test.credit"),
                 resource("test.credit.artist", "type.property.schema", "test.credit"),
                 resource("test.credit.role", "type.property.schema", "test.credit"),
                 resource("test.credit.from", "type.property.schema", "test.credit"),
                 resource("test.credit.from", "type.property.expected_type", "type.datetime")]
        for name in ("good", "bad_type", "bad_nonmediator", "missing_exit", "bad_role", "literal_exit", "literal_entry"):
            cvt = "m." + name
            entry = (literal("m.seed", "music.recording.artist", NS + cvt, "") if name == "literal_entry"
                     else resource("m.seed", "music.recording.artist", cvt))
            type_id = "test.nonmediator" if name == "bad_nonmediator" else (
                "test.other" if name == "bad_type" else "test.credit")
            lines += [entry, resource(cvt, "type.object.type", type_id),
                      resource(cvt, "test.credit.role", "m.wrong" if name == "bad_role" else "m.performer"),
                      literal(cvt, "test.credit.from", "2000", "gYear")]
            if name != "missing_exit":
                lines.append(literal(cvt, "test.credit.artist", "m.artist", "") if name == "literal_exit"
                             else resource(cvt, "test.credit.artist", "m.artist"))
        lines.append(resource("m.outside", "test.references", "m.bad_type"))
        self.dump.write_bytes(b"".join(reversed(lines)))
        self.execute(settings=self.settings(rules), batch_rows=4)
        report = json.loads((self.root / "result/timestamp_report.json").read_text())
        self.assertEqual(report["unresolved_cvt_facts"], 6)
        self.assertFalse(report["evidence_complete_within_scope"])
        self.assertEqual(len(self.assignments(self.root / "result")), 1)
        with duckdb.connect() as db:
            paths = [str(path) for path in (self.root / "result/records").glob("*.parquet")]
            count = db.execute("SELECT count(*) FROM read_parquet(?) WHERE p=? AND o=?", [
                paths, NS + "test.references", NS + "m.bad_type"]).fetchone()[0]
            self.assertEqual(count, 1)

    def test_incoming_cvt_and_temporal_dependency_beyond_graph_boundary(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "music.recording.artist",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": None, "to": None, "mode": "relation", "filters": {}}]
        lines = [literal("test.credit", "freebase.type_hints.mediator", "true", "boolean"),
                 resource("music.recording.artist", "type.property.expected_type", "test.credit"),
                 resource("test.credit.artist", "type.property.schema", "test.credit"),
                 resource("m.credit", "type.object.type", "test.credit"),
                 resource("m.other", "music.recording.artist", "m.credit"),
                 resource("m.credit", "test.credit.artist", "m.seed"),
                 resource("m.track", "music.release_track.recording", "m.other"),
                 resource("m.track", "music.release_track.release", "m.release"),
                 resource("music.release_track.recording", "type.property.expected_type", "music.recording"),
                 resource("music.release_track.release", "type.property.expected_type", "music.release"),
                 literal("m.release", "music.release.release_date", "1998", "gYear")]
        self.dump.write_bytes(b"".join(lines))
        self.execute(settings=self.settings(rules), batch_rows=3)
        row = self.assignments(self.root / "result")[0]
        self.assertEqual(row[:4], (NS + "m.other", NS + "music.recording.artist", NS + "m.seed", 1))
        self.assertEqual(row[4:7], (epoch(1998, 12, 31), "entity_existence", "year"))

    def test_checkpoint_cadence_reduces_index_exports_without_changing_results(self):
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        settings = self.settings()
        self.execute("frequent", settings=settings, checkpoint_batches=1, batch_rows=2)
        self.execute("grouped", settings=settings, checkpoint_batches=10, batch_rows=2)
        self.assertEqual(self.assignments(self.root / "frequent"), self.assignments(self.root / "grouped"))
        states = [json.loads((self.root / name / "checkpoint.json").read_text()) for name in ("frequent", "grouped")]
        self.assertGreater(states[0]["timings"]["index_export"]["count"],
                           states[1]["timings"]["index_export"]["count"] * 2)
        self.assertEqual(states[0]["timings"].get("index_import", {}).get("count", 0), 0)
        self.assertGreater(len(list((self.root / "frequent/records").glob("*.parquet"))),
                           len(list((self.root / "grouped/records").glob("*.parquet"))))

    def test_output_admission_pauses_without_publishing_oversized_part(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        self.execute(settings=settings, max_batches=1, checkpoint_batches=1)
        previous = self.root / "result/checkpoint.json"
        new_output = self.root / "limited"
        original = a2.RunBudget.publish_file

        def reject_records(budget, staged, relative, reserve_index=True):
            if Path(relative).parts[0] == "records":
                raise a2.ResourceLimit("Injected measured Output admission failure")
            return original(budget, staged, relative, reserve_index)

        with patch.object(a2.RunBudget, "publish_file", new=reject_records):
            result = self.execute("limited", settings=settings, resume=previous, checkpoint_batches=1)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(a2.discover_checkpoint([self.root / "result", new_output]), new_output / "checkpoint.json")
        saved = json.loads((new_output / "checkpoint.json").read_text())
        self.assertEqual(saved["elapsed_seconds"], result["total_seconds"])
        self.assertFalse(list(new_output.glob("records/*.parquet")))
        self.assertFalse((new_output / "manifest.json").exists())
        recovered = self.execute("recovered", settings=settings, resume=new_output / "checkpoint.json",
                                 parents=[self.root / "result", new_output])
        self.assertEqual((recovered["facts"], recovered["dated"]), (11, 8))

    def test_cvt_route_type_must_itself_be_a_mediator(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "music.recording.artist",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": None, "to": None, "mode": "relation", "filters": {}}]
        self.dump.write_bytes(b"".join([
            literal("test.other", "freebase.type_hints.mediator", "true", "boolean"),
            resource("music.recording.artist", "type.property.expected_type", "test.credit"),
            resource("test.credit.artist", "type.property.schema", "test.credit"),
            resource("m.credit", "type.object.type", "test.credit"),
            resource("m.credit", "type.object.type", "test.other"),
            resource("m.seed", "music.recording.artist", "m.credit"),
            resource("m.credit", "test.credit.artist", "m.artist")]))
        settings = self.settings(rules)
        self.execute(settings=settings)
        report = json.loads((self.root / "result/timestamp_report.json").read_text())
        self.assertEqual((report["facts"], report["unresolved_cvt_facts"]), (0, 1))
        reviewed_fixture = dict(settings, review_status="reviewed")
        with self.assertRaisesRegex(ValueError, "Unresolved target CVT"):
            a2.run(self.dump, self.mapping, self.root / "fixture_full", reviewed_fixture,
                   reserve_seconds=0, session_seconds=120, batch_rows=5)
        self.assertFalse((self.root / "fixture_full/manifest.json").exists())

    def test_disk_full_during_copy_removes_partial_part_and_resumes(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        self.execute(settings=settings, max_batches=1, checkpoint_batches=1)
        original = a2.shutil.copyfile

        def fail_copy(source, destination):
            if "records" in Path(destination).parts:
                Path(destination).write_bytes(b"partial")
                raise OSError(errno.ENOSPC, "Injected disk full during copy")
            return original(source, destination)

        with patch.object(a2.shutil, "copyfile", side_effect=fail_copy):
            paused = self.execute("disk_full", settings=settings,
                                  resume=self.root / "result/checkpoint.json", checkpoint_batches=1)
        self.assertEqual(paused["status"], "paused")
        self.assertFalse(list((self.root / "disk_full").glob("records/*")))
        resumed = self.execute("recovered", settings=settings, resume=self.root / "disk_full/checkpoint.json",
                               parents=[self.root / "result"])
        self.assertEqual((resumed["facts"], resumed["dated"]), (11, 8))

    def test_incoming_wrong_role_cvt_is_unresolved(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "music.recording.artist",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": None, "to": None, "mode": "relation",
                                "filters": {"test.credit.role": "m.performer"}}]
        self.dump.write_bytes(b"".join([
            literal("test.credit", "freebase.type_hints.mediator", "true", "boolean"),
            resource("music.recording.artist", "type.property.expected_type", "test.credit"),
            resource("test.credit.artist", "type.property.schema", "test.credit"),
            resource("test.credit.role", "type.property.schema", "test.credit"),
            resource("m.credit", "type.object.type", "test.credit"),
            resource("m.other", "music.recording.artist", "m.credit"),
            resource("m.credit", "test.credit.artist", "m.seed"),
            resource("m.credit", "test.credit.role", "m.wrong")]))
        self.execute(settings=self.settings(rules), batch_rows=2)
        report = json.loads((self.root / "result/timestamp_report.json").read_text())
        self.assertEqual((report["facts"], report["unresolved_cvt_facts"]), (0, 1))

    def test_custom_entry_route_does_not_hide_unmatched_instances(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "test.recording.credit",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": None, "to": None, "mode": "relation", "filters": {}}]
        self.dump.write_bytes(b"".join([
            literal("test.credit", "freebase.type_hints.mediator", "true", "boolean"),
            resource("test.recording.credit", "type.property.expected_type", "test.credit"),
            resource("test.credit.artist", "type.property.schema", "test.credit"),
            resource("m.credit", "type.object.type", "test.credit"),
            resource("m.seed", "test.recording.credit", "m.credit"),
            resource("m.credit", "test.credit.artist", "m.artist"),
            resource("m.seed", "test.recording.credit", "m.missing"),
            resource("m.missing", "type.object.type", "test.credit")]))
        self.execute(settings=self.settings(rules))
        report = json.loads((self.root / "result/timestamp_report.json").read_text())
        self.assertEqual((report["facts"], report["unresolved_cvt_facts"]), (1, 1))

    def test_resource_admission_counts_files_index_scratch_and_free_space(self):
        output, scratch = self.root / "output", self.root / "scratch"
        output.mkdir()
        scratch.mkdir()
        execution = dict(session_seconds=120, reserve_seconds=5, max_output_bytes=1000,
                         max_output_files=16, max_scratch_bytes=500, output_reserve_bytes=100)
        budget = a2.RunBudget(output, scratch, execution, time.monotonic())
        (output / "existing").write_bytes(b"x" * 100)
        budget.index_reserve = 200
        with self.assertRaisesRegex(a2.ResourceLimit, "byte budget"):
            budget.check_capacity(601, 1)
        for index in range(3):
            (output / str(index)).touch()
        with self.assertRaisesRegex(a2.ResourceLimit, "file budget"):
            budget.check_capacity(1, 1)
        execution["max_output_files"] = 30
        (scratch / "spill").write_bytes(b"x" * 501)
        with self.assertRaisesRegex(a2.ResourceLimit, "Scratch budget"):
            budget.check_work()
        (scratch / "spill").unlink()
        with patch.object(a2.shutil, "disk_usage", return_value=SimpleNamespace(free=10)):
            with self.assertRaisesRegex(a2.ResourceLimit, "free space"):
                budget.check_capacity(1, 1)
        budget.work_deadline = time.monotonic() - 1
        with duckdb.connect() as db, a2.interruptible_work(db, budget):
            with self.assertRaises(duckdb.InterruptException):
                db.execute("SELECT sum(sin(i)) FROM range(1000000000000) t(i)")

    def test_consolidation_is_self_contained_and_resumes_without_ancestors(self):
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        settings = self.settings()
        self.execute("continuous", settings=settings)
        self.execute("first", settings=settings, max_batches=1, checkpoint_batches=1)
        self.execute("second", settings=settings, max_batches=1, checkpoint_batches=1,
                     resume=self.root / "first/checkpoint.json")
        original = (self.root / "second/checkpoint.json").read_bytes()
        compact = self.root / "compact"
        summary = a2.consolidate(self.root / "second/checkpoint.json", compact,
                                 parents=[self.root / "first"], reserve_seconds=0, session_seconds=120)
        self.assertTrue(summary["self_contained"])
        state = json.loads((compact / "checkpoint.json").read_text())
        for part in state["artifacts"] + [state["work"], state["index"]]:
            self.assertTrue((compact / part["name"]).is_file())
        self.assertEqual(state["offset"], json.loads(original)["offset"])
        self.assertEqual((self.root / "second/checkpoint.json").read_bytes(), original)
        resumed = self.execute("resumed", settings=settings, resume=compact / "checkpoint.json")
        self.assertEqual(resumed["facts"], 11)
        comparison = a2.compare_outputs(self.root / "continuous", self.root / "resumed",
                                        self.root / "compare", parents=[compact])
        self.assertTrue(comparison["equal"])
        with self.assertRaises(a2.ResourceLimit):
            a2.consolidate(compact / "checkpoint.json", self.root / "too_small",
                           max_output_bytes=1, reserve_seconds=0, session_seconds=120)
        self.assertTrue((compact / "checkpoint.json").is_file())
        a2.consolidate(self.root / "continuous/checkpoint.json", self.root / "complete_compact",
                       reserve_seconds=0, session_seconds=120)
        with patch.object(a2, "scan_unit", side_effect=AssertionError("Completed phases must not rescan")):
            final = self.execute("refinalized", settings=settings,
                                 resume=self.root / "complete_compact/checkpoint.json")
        self.assertEqual(final["facts"], 11)
        with self.assertRaises(a2.ResourceLimit):
            a2.compare_outputs(self.root / "continuous", self.root / "resumed", self.root / "limited_compare",
                                parents=[compact], max_output_bytes=1)

    def test_benchmark_matrix_resume_and_continuous_comparison(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        self.settings()
        options = dict(code_root=ROOT, input_root=self.root, protocol=self.root / "protocol.md",
                       dump=self.dump, mapping=self.mapping, sample_sizes=(10000,), checkpoint_cadences=(2,),
                       batch_rows=5, assignment_partitions=2, reserve_seconds=0, session_seconds=120)
        first = a2.benchmark_run(output=self.root / "bench_first", max_batches=1, **options)
        self.assertEqual(first["status"], "paused")
        second = a2.benchmark_run(output=self.root / "bench_second", **options)
        self.assertTrue(second["benchmark_only"])
        self.execute("continuous", batch_rows=7)
        compared = a2.compare_outputs(self.root / "continuous", self.root / "bench_second/n10000_c2",
                                      self.root / "compare", parents=[self.root / "bench_first/n10000_c2"])
        self.assertTrue(compared["equal"])
        metrics = json.loads((self.root / "bench_second/n10000_c2/benchmark.json").read_text())
        self.assertIn("checkpoint_validation", metrics["timings"])
        self.assertTrue(metrics["processing_samples"])
        self.assertGreater(metrics["resource_peaks"]["scratch_bytes"], 0)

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

    def test_reviewed_protocol_and_missing_or_unreviewed_configuration(self):
        approved = read_protocol()
        self.assertEqual(approved["review_status"], "reviewed")
        self.assertEqual(approved["rules"]["type_expansion"], "terminal")
        mapping = approved["sources"]["mapping"]
        self.assertEqual(mapping["revision"], "sha256:" + mapping["sha256"])
        missing = self.root / "missing.md"
        missing.write_text("No A2 settings here.", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "a2-settings"):
            read_protocol(missing)
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        with self.assertRaisesRegex(ValueError, "reviewed"):
            a2.run(self.dump, self.mapping, self.root / "blocked", self.settings())
        self.assertFalse((self.root / "blocked").exists())

    def test_graph_planner_migration_accepts_only_immediately_previous_build(self):
        current = a2.code_hashes()
        self.assertTrue(a2.checkpoint_code_compatible(current))
        legacy = dict(current)
        legacy["a2_extract.py"] = a2.LEGACY_EXTRACT_HASH
        legacy["a2_graph.py"] = a2.LEGACY_GRAPH_PLANNER_HASH
        self.assertTrue(a2.checkpoint_code_compatible(legacy))
        legacy["a2_io.py"] = "0" * 64
        self.assertFalse(a2.checkpoint_code_compatible(legacy))
        runtime_tuned = dict(current)
        runtime_tuned["a2_extract.py"] = a2.LEGACY_RUNTIME_TUNING_EXTRACT_HASH
        self.assertTrue(a2.checkpoint_code_compatible(runtime_tuned))
        runtime_tuned["a2_graph.py"] = "0" * 64
        self.assertFalse(a2.checkpoint_code_compatible(runtime_tuned))

    def test_content_revision_terminal_rule_and_source_size_guards(self):
        self.dump.write_bytes(b"".join(self.graph_fixture()))
        settings = self.settings()
        settings["sources"]["mapping"]["revision"] = "sha256:" + settings["sources"]["mapping"]["sha256"]
        path = self.root / "revision.md"

        def write_settings():
            path.write_text("```a2-settings\n" + json.dumps(settings) + "\n```\n", encoding="utf-8")

        write_settings()
        valid = read_protocol(path)
        a2.verify_sources(self.dump, self.mapping, valid)
        settings["sources"]["mapping"]["revision"] = "sha256:" + "0" * 64
        write_settings()
        with self.assertRaisesRegex(ValueError, "content revision"):
            read_protocol(path)
        settings["sources"]["mapping"] = valid["sources"]["mapping"]
        settings["rules"]["type_expansion"] = "unrestricted"
        write_settings()
        with self.assertRaisesRegex(ValueError, "reviewed rule is terminal"):
            read_protocol(path)
        valid["sources"]["dump"]["bytes"] = self.dump.stat().st_size + 1
        with self.assertRaisesRegex(ValueError, "byte size mismatch"):
            a2.verify_sources(self.dump, self.mapping, valid)

    def test_original_source_download_checks_bytes_hash_cache_and_disk(self):
        with self.assertRaisesRegex(ValueError, "outside saved Notebook Output"):
            download_sources({}, Path("/kaggle/working/raw"))
        self.dump.write_bytes(gzip.compress(b"".join(self.graph_fixture()), mtime=0))
        tsv = self.mapping.read_bytes()
        self.mapping = self.root / "mapping.zip"
        with zipfile.ZipFile(self.mapping, "w") as archive:
            archive.writestr("item_links.tsv", tsv)
        settings = self.settings()
        settings["sources"]["mapping"].update(member="item_links.tsv", member_sha256=hashlib.sha256(tsv).hexdigest())
        payloads = {name: path.read_bytes() for name, path in (("dump", self.dump), ("mapping", self.mapping))}
        for name in payloads:
            settings["sources"][name].update(url=f"https://fixture.invalid/{name}", bytes=len(payloads[name]))

        def response(request, timeout):
            body = payloads[request.full_url.rsplit("/", 1)[-1]]
            stream = io.BytesIO(body)
            stream.headers = {"Content-Length": str(len(body))}
            return stream

        with patch("a2_io.urllib.request.urlopen", side_effect=response) as opening:
            paths = download_sources(settings, self.root / "raw_scratch", reserve_bytes=100)
            a2.verify_sources(paths["dump"], paths["mapping"], settings)
            download_sources(settings, self.root / "raw_scratch")
            self.assertEqual(opening.call_count, 2)
        paths["dump"].write_bytes(b"corrupt cache")
        with self.assertRaisesRegex(ValueError, "Cached dump checksum"):
            download_sources(settings, self.root / "raw_scratch")
        with patch("a2_io.urllib.request.urlopen", side_effect=response), patch("a2_io.shutil.disk_usage",
                return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(ValueError, "Insufficient scratch disk"):
                download_sources(settings, self.root / "no_disk")
        payloads["dump"] = b"x" * len(payloads["dump"])
        with patch("a2_io.urllib.request.urlopen", side_effect=response):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                download_sources(settings, self.root / "bad_download")
        self.assertFalse(list((self.root / "bad_download").rglob("*.download")))
        self.assertFalse(list((self.root / "bad_download").rglob("*.gz")))

    def test_schema_mid_identity_resolves_cvt_without_inventing_target_relations(self):
        lines = [resource("m.seed", "music.recording.artist", "m.artist"),
                 literal("m.seed", "music.recording.date", "2000", "gYear"),
                 resource("m.seed", "music.recording.contributions", "m.credit"),
                 resource("music.recording.contributions", "type.property.expected_type", "music.track_contribution"),
                 resource("m.credit", "type.object.type", "music.track_contribution"),
                 resource("m.credit", "music.track_contribution.contributor", "m.backing"),
                 resource("m.credit", "music.track_contribution.role", "m.role"),
                 resource("m.outside", "test.reference", "m.credit"),
                 literal("m.03zf72x", "type.object.id", "/music/track_contribution", ""),
                 literal("m.03zf72x", "freebase.type_hints.mediator", "true", "boolean")]
        self.dump.write_bytes(b"".join(reversed(lines)))
        summary = self.execute(batch_rows=2)
        self.assertEqual((summary["facts"], summary["dated"]), (1, 1))
        paths = [str(path) for path in (self.root / "result/records").glob("*.parquet")]
        with duckdb.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM read_parquet(?) WHERE s=? OR o=?",
                                       [paths, NS + "m.credit", NS + "m.credit"]).fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT count(*) FROM read_parquet(?) WHERE s=? AND p=?", [
                paths, NS + "m.03zf72x", NS + "type.object.id"]).fetchone()[0], 1)

    def test_explicit_cvt_route_uses_schema_mid_identity_for_mediator_flag(self):
        rules = fixture_rules()
        rules["cvt_routes"] = [{"relation": "music.recording.artist", "entry": "music.recording.artist",
                                "exit": "test.credit.artist", "cvt_type": "test.credit",
                                "from": "test.credit.from", "to": None, "mode": "relation", "filters": {}}]
        self.dump.write_bytes(b"".join([
            literal("m.schema", "freebase.type_hints.mediator", "true", "boolean"),
            literal("m.schema", "type.object.id", "/test/credit", ""),
            resource("music.recording.artist", "type.property.expected_type", "test.credit"),
            resource("test.credit.artist", "type.property.schema", "test.credit"),
            resource("test.credit.from", "type.property.schema", "test.credit"),
            resource("test.credit.from", "type.property.expected_type", "type.datetime"),
            resource("m.seed", "music.recording.artist", "m.credit"),
            resource("m.credit", "type.object.type", "test.credit"),
            resource("m.credit", "test.credit.artist", "m.artist"),
            literal("m.credit", "test.credit.from", "2001", "gYear")]))
        self.execute(settings=self.settings(rules), batch_rows=2)
        row = self.assignments(self.root / "result")[0]
        self.assertEqual(row[4:7], (epoch(2001, 12, 31), "direct", "year"))

    def test_concatenated_gzip_members_cross_rdf_record_boundaries(self):
        raw = b"".join(self.graph_fixture())
        split = raw.index(b"music.recording.artist") + 7
        self.dump = self.root / "source.gz"
        self.dump.write_bytes(gzip.compress(raw[:split], mtime=0) + gzip.compress(raw[split:], mtime=0))
        settings = self.settings()
        paused = self.execute("first", settings=settings, max_batches=1, checkpoint_batches=1, batch_rows=3)
        self.assertEqual(paused["status"], "paused")
        final = self.execute("second", settings=settings, resume=self.root / "first/checkpoint.json", batch_rows=2)
        self.assertEqual((final["facts"], final["dated"]), (11, 8))

    def test_code_bundle_contains_code_provenance_and_no_data(self):
        path = a2.package_code(self.root / "code.zip")
        with zipfile.ZipFile(path) as archive:
            self.assertIn("source/data/extraction/a2_kaggle.ipynb", archive.namelist())
            self.assertIn("knowledge/protocol.md", archive.namelist())
            self.assertIn("knowledge/docs/a2-kaggle-guide.md", archive.namelist())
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
            "SAMPLE_ROWS": 10000, "MAX_WORK_UNITS": 2, "BATCH_ROWS": 8, "MODE": "extract",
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
    def test_reusable_decoder_preserves_read_ahead_and_reuses_full_index(self):
        base = ROOT / "datasets/intermediate/a2"
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            root = Path(directory)
            data = random.Random(17).randbytes(8 * 1024 ** 2)
            path = root / "source.gz"
            path.write_bytes(gzip.compress(data, mtime=0))
            state = {"compressed": True, "index": None, "offset": 0, "ancestors": []}
            resolve = a2.artifact_resolver(root, [])
            with patch.object(a2, "open_dump", wraps=a2.open_dump) as opening:
                with a2.SourceDecoder(path, resolve) as decoder:
                    for size in (1_100_003, 3_200_007, len(data) - 4_300_010):
                        start = state["offset"]
                        with decoder.at_checkpoint(state) as stream:
                            self.assertEqual(stream.read(size), data[start:start + size])
                            state["offset"] += size
                            a2.commit_checkpoint(state, root, stream)
                    index, exports = dict(state["index"]), state["timings"]["index_export"]["count"]
                    state["offset"] = 0
                    with decoder.at_checkpoint(state) as stream:
                        self.assertEqual(stream.read(123_457), data[:123_457])
                        state["offset"] = 123_457
                        a2.commit_checkpoint(state, root, stream)
                    self.assertEqual(state["index"], index)
                    self.assertEqual(state["timings"]["index_export"]["count"], exports)
                self.assertEqual(opening.call_count, 1)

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

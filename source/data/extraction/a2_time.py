"""Normalize lexical dates and assign timestamps from retained RDF evidence."""

import calendar
from datetime import datetime, timezone
import json
import re

from a2_io import NS, RELATIONS


def normalize_date(value, datatype=""):
    """Use period ends without changing the original precision or January 1 dates."""
    result = {"timestamp": None, "precision": None, "error": None}
    try:
        if re.fullmatch(r"\d{4}", value):
            instant = datetime(int(value), 12, 31, 23, 59, 59, tzinfo=timezone.utc)
            precision = "year"
        elif re.fullmatch(r"\d{4}-\d{2}", value):
            year, month = map(int, value.split("-"))
            instant = datetime(year, month, calendar.monthrange(year, month)[1],
                               23, 59, 59, tzinfo=timezone.utc)
            precision = "month"
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}Z?", value):
            year, month, day = map(int, value.rstrip("Z").split("-"))
            instant = datetime(year, month, day, 23, 59, 59, tzinfo=timezone.utc)
            precision = "day"
        elif "T" in value:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                return dict(result, error="ambiguous_timezone")
            instant = instant.astimezone(timezone.utc)
            precision = "datetime"
        else:
            return dict(result, error="unsupported_date")
        declared = datatype.rsplit("#", 1)[-1]
        allowed = {"gYear": "year", "gYearMonth": "month", "date": "day", "dateTime": "datetime"}
        if declared in allowed and allowed[declared] != precision:
            return dict(result, error="datatype_precision_mismatch")
        seconds = (instant - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds()
        return dict(result, timestamp=seconds, precision=precision)
    except (ValueError, OverflowError):
        return dict(result, error="invalid_date")


def prepare_assignment(db):
    db.fetchall()
    try:
        db.remove_function("a2_date_info")
    except Exception:
        pass
    db.create_function("a2_date_info", lambda value, datatype: json.dumps(normalize_date(value, datatype)),
                       ["VARCHAR", "VARCHAR"], "VARCHAR")
    db.execute("""CREATE OR REPLACE TEMP TABLE release_membership AS
        SELECT DISTINCT s recording,o release_entity,to_json(list_value(s,p,o)) path FROM rdf
        WHERE p=? AND kind='resource'
        UNION SELECT h,t,to_json(list_value(h,p,cvt,t)) FROM events WHERE p=? AND graph_edge
        UNION SELECT a.o,b.o,to_json(list_value(a.o,a.p,a.s,b.p,b.o)) FROM rdf a JOIN rdf b ON a.s=b.s
        WHERE a.p=? AND b.p=? AND a.kind='resource' AND b.kind='resource'
        AND EXISTS (SELECT 1 FROM rdf WHERE s=? AND p=? AND o=?)
        AND EXISTS (SELECT 1 FROM rdf WHERE s=? AND p=? AND o=?)""", [
            NS + RELATIONS[1], NS + RELATIONS[1], NS + "music.release_track.recording",
            NS + "music.release_track.release", NS + "music.release_track.recording",
            NS + "type.property.expected_type", NS + "music.recording",
            NS + "music.release_track.release", NS + "type.property.expected_type", NS + "music.release",
        ])


def assign_partition(db, rules, partition, partitions):
    """Build bounded assignment partitions; all raw evidence remains independently usable."""
    db.execute("""CREATE OR REPLACE TEMP TABLE partition_facts AS SELECT * FROM facts
        WHERE ('0x' || substr(fact_id,1,8))::UBIGINT % ? = ?""", [partitions, partition])
    recording_relations = [NS + relation for relation, mode in rules["timestamp_rules"].items()
                           if mode == "recording_head"]
    db.execute("""CREATE OR REPLACE TEMP TABLE candidates AS
        SELECT DISTINCT f.fact_id,0 priority,'direct' date_source,'relation_start' date_semantics,
            f.p || ':direct:' || e.route_id rule_id,d.o raw_date,d.datatype,
            d.s source_entity,d.p source_predicate,e.cvt,
            to_json(list_value(f.h,f.p,f.t,e.cvt,d.p,d.o)) provenance
        FROM partition_facts f JOIN events e ON f.h=e.h AND f.p=e.p AND f.t=e.t
        JOIN rdf d ON d.s=e.cvt AND d.p=e.from_predicate
        WHERE f.p<>? AND d.kind='literal'
        UNION ALL SELECT DISTINCT f.fact_id,1,'semantic_inferred','release_event',
            f.p || ':release_tail',d.o,d.datatype,d.s,d.p,NULL,
            to_json(list_value(f.h,f.p,f.t,d.p,d.o))
        FROM partition_facts f JOIN rdf d ON d.s=f.t WHERE f.p=? AND d.p=? AND d.kind='literal'
        UNION ALL SELECT DISTINCT f.fact_id,1,'semantic_inferred','recording_date_proxy',
            f.p || ':recording_date',d.o,d.datatype,d.s,d.p,NULL,
            to_json(list_value(f.h,f.p,f.t,d.p,d.o))
        FROM partition_facts f JOIN rdf d ON d.s=f.h
        WHERE f.p IN (SELECT unnest(?)) AND d.p=? AND d.kind='literal'
        UNION ALL SELECT DISTINCT f.fact_id,2,'entity_existence','recording_first_release_proxy',
            f.p || ':first_release',d.o,d.datatype,d.s,d.p,NULL,
            to_json(list_value(f.h,f.p,f.t,m.path::VARCHAR,d.p,d.o))
        FROM partition_facts f JOIN release_membership m ON m.recording=f.h
        JOIN rdf d ON d.s=m.release_entity WHERE f.p IN (SELECT unnest(?)) AND d.p=? AND d.kind='literal'
        """, [NS + RELATIONS[0], NS + RELATIONS[1], NS + rules["release_date"],
              recording_relations, NS + rules["recording_date"],
              recording_relations, NS + rules["release_date"]])
    db.execute("""CREATE OR REPLACE TEMP TABLE candidates AS
        SELECT *,json_extract_string(info,'$.timestamp')::DOUBLE AS "timestamp",
        json_extract_string(info,'$.precision') AS "precision",json_extract_string(info,'$.error') date_error
        FROM (SELECT *,a2_date_info(raw_date,datatype) info FROM candidates)""")
    db.execute("""CREATE OR REPLACE TEMP TABLE assignments AS
        WITH chosen AS (SELECT * FROM candidates WHERE timestamp IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY fact_id ORDER BY priority,timestamp,
                raw_date,source_entity,source_predicate,provenance)=1)
        SELECT f.*,c.timestamp,coalesce(c.date_source,'none') date_source,
            coalesce(c.date_semantics,'undated') date_semantics,
            coalesce(c.rule_id,f.p || ':null') rule_id,c.precision,c.raw_date,c.datatype,
            c.source_entity,c.source_predicate,c.cvt,c.provenance,
            CASE WHEN c.timestamp IS NOT NULL THEN NULL
                WHEN EXISTS(SELECT 1 FROM candidates candidate WHERE candidate.fact_id=f.fact_id)
                    THEN 'invalid_or_unsupported_date'
                WHEN f.p IN (?,?) THEN 'no_relation_time_evidence'
                WHEN f.p=? THEN 'notable_types_always_null' ELSE 'missing_evidence' END missing_reason
        FROM partition_facts f LEFT JOIN chosen c USING(fact_id)""",
               [NS + RELATIONS[5], NS + RELATIONS[7], NS + RELATIONS[0]])

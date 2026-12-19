"""Disk-backed semantic neighborhoods and explicit schema-confirmed CVT routes."""

from a2_io import NS, RELATIONS


SCHEMA_PREDICATES = tuple(NS + name for name in (
    "freebase.type_hints.mediator", "type.property.expected_type",
    "type.property.schema", "type.type.properties", "type.property.reverse_property",
    "type.property.master_property",
))
TYPE = NS + "type.object.type"
NOTABLE = NS + RELATIONS[0]
RECORD_COLUMNS = ("byte_offset BIGINT, s VARCHAR, p VARCHAR, o VARCHAR, kind VARCHAR, "
                  "datatype VARCHAR, literal_language VARCHAR, raw BLOB, parse_error VARCHAR")


def iri(value):
    return value if value.startswith(("http://", "https://", "_:")) else NS + value


def sql_text(value):
    return "'" + value.replace("'", "''") + "'"


def refresh_views(db, artifacts, resolve):
    """Query immutable source parts directly instead of restoring a giant database."""
    definitions = {
        "records": RECORD_COLUMNS,
        "mapping": "item_id VARCHAR, mid VARCHAR, raw_mid VARCHAR",
        "done": "node VARCHAR, expand BOOLEAN, cvt BOOLEAN",
    }
    for name, columns in definitions.items():
        paths = [str(resolve(part)) for part in artifacts if part["kind"] == name]
        if paths:
            db.fetchall()
            db.from_parquet(paths).create_view(name, replace=True)
        else:
            db.execute(f"CREATE OR REPLACE TEMP TABLE empty_{name} ({columns})")
            db.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT * FROM empty_{name}")
    db.execute("""CREATE OR REPLACE VIEW rdf AS
        SELECT DISTINCT s, p, o, kind, datatype, literal_language FROM records WHERE parse_error IS NULL""")


def property_in_type(db, predicate, type_id):
    return bool(db.execute("""SELECT count(*) FROM rdf WHERE kind='resource' AND
        ((s=? AND p=? AND o=?) OR (s=? AND p=? AND o=?))""", [
            predicate, NS + "type.property.schema", type_id,
            type_id, NS + "type.type.properties", predicate,
        ]).fetchone()[0])


def make_edges(db, rules):
    # The dump can store type hints on a schema MID rather than its named type IRI.
    db.execute("""CREATE OR REPLACE TEMP TABLE mediator_types AS
        SELECT s node FROM rdf WHERE p=? AND o='true' AND kind IN ('literal','bare')
        UNION SELECT ? || replace(substr(identity.o,2),'/','.') FROM rdf identity
        JOIN rdf hint ON identity.s=hint.s WHERE identity.p=? AND identity.kind='literal'
        AND regexp_full_match(identity.o,'(/[A-Za-z0-9_]+)+')
        AND hint.p=? AND hint.o='true' AND hint.kind IN ('literal','bare')""", [
            NS + "freebase.type_hints.mediator", NS, NS + "type.object.id", NS + "freebase.type_hints.mediator"])
    db.execute("""CREATE OR REPLACE TEMP TABLE cvt_nodes AS SELECT DISTINCT instance.s node
        FROM rdf instance JOIN mediator_types types ON instance.o=types.node
        WHERE instance.p=? AND instance.kind='resource'
        UNION SELECT DISTINCT edge.o FROM rdf edge JOIN rdf expected ON edge.p=expected.s
        JOIN mediator_types types ON expected.o=types.node
        WHERE edge.kind='resource' AND expected.kind='resource' AND expected.p=?""",
               [TYPE, NS + "type.property.expected_type"])
    db.execute("""CREATE OR REPLACE TEMP TABLE events (
        h VARCHAR, p VARCHAR, t VARCHAR, cvt VARCHAR, from_predicate VARCHAR,
        to_predicate VARCHAR, route_id INTEGER, graph_edge BOOLEAN,
        entry_predicate VARCHAR, exit_predicate VARCHAR, cvt_type VARCHAR)""")
    unresolved = []
    for index, route in enumerate(rules["cvt_routes"]):
        entry, exit_predicate, type_id = map(iri, (route["entry"], route["exit"], route["cvt_type"]))
        schema_ok = db.execute("""SELECT count(*) FROM rdf WHERE s=? AND p=? AND o=? AND kind='resource'""",
                               [entry, NS + "type.property.expected_type", type_id]).fetchone()[0]
        schema_ok = schema_ok and property_in_type(db, exit_predicate, type_id)
        schema_ok = schema_ok and db.execute("SELECT count(*) FROM mediator_types WHERE node=?", [type_id]).fetchone()[0]
        for predicate in route["filters"]:
            schema_ok = schema_ok and property_in_type(db, iri(predicate), type_id)
        if not schema_ok:
            unresolved.append(index)
            continue
        from_predicate = None
        if route["from"] and property_in_type(db, iri(route["from"]), type_id):
            if db.execute("SELECT count(*) FROM rdf WHERE s=? AND p=? AND o=? AND kind='resource'", [
                iri(route["from"]), NS + "type.property.expected_type", NS + "type.datetime",
            ]).fetchone()[0]:
                from_predicate = iri(route["from"])
        filters = "".join(
            f" AND EXISTS (SELECT 1 FROM rdf role WHERE role.s=a.o AND role.p={sql_text(iri(key))} "
            f"AND role.o={sql_text(iri(value))} AND role.kind='resource')"
            for key, value in route["filters"].items())
        db.execute(f"""INSERT INTO events
            SELECT DISTINCT a.s, ?, b.o, a.o, ?, ?, ?, ?, ?, ?, ? FROM rdf a
            JOIN rdf b ON a.o=b.s JOIN cvt_nodes cvt ON a.o=cvt.node
            JOIN rdf types ON types.s=a.o AND types.p=? AND types.o=? AND types.kind='resource'
            WHERE a.p=? AND a.kind='resource' AND b.p=? AND b.kind='resource' {filters}""", [
                iri(route["relation"]), from_predicate,
                iri(route["to"]) if route["to"] else None, index,
                route["mode"] == "relation", entry, exit_predicate, type_id,
                TYPE, type_id, entry, exit_predicate,
            ])
    db.execute("""CREATE OR REPLACE TEMP TABLE edges AS
        SELECT DISTINCT s h, p, o t FROM rdf WHERE p IN (SELECT unnest(?)) AND kind='resource'
        AND s NOT IN (SELECT node FROM cvt_nodes) AND o NOT IN (SELECT node FROM cvt_nodes)
        UNION SELECT h,p,t FROM events WHERE graph_edge""", [[NS + value for value in RELATIONS]])
    return unresolved


def build_graph(db, rules):
    unresolved = make_edges(db, rules)
    db.execute("CREATE OR REPLACE TEMP TABLE reached AS SELECT DISTINCT mid node, 0 depth, true expand FROM mapping")
    db.execute("CREATE OR REPLACE TEMP TABLE facts (h VARCHAR, p VARCHAR, t VARCHAR, hop INTEGER)")
    for depth in range(rules["hops"]):
        # Split the bidirectional join into two equi-joins.  The previous
        # ``n.node=e.h OR n.node=e.t`` join forced DuckDB to build a broad
        # intermediate relation at full-dump scale.  The two branches retain
        # the same terminal notable_types semantics while allowing hash joins
        # on each endpoint.  DISTINCT over the union preserves self-loop and
        # duplicate-edge behaviour of the original query.
        incoming_condition = ("" if rules["type_expansion"] == "unrestricted"
                              else f"AND e.p<>{sql_text(NOTABLE)}")
        db.execute(f"""CREATE OR REPLACE TEMP TABLE step AS
            SELECT DISTINCT * FROM (
                SELECT e.*, e.t node,
                    CASE WHEN e.p={sql_text(NOTABLE)} THEN false ELSE true END expand
                FROM edges e JOIN reached n ON n.node=e.h
                WHERE n.depth=? AND n.expand
                UNION ALL
                SELECT e.*, e.h node, true expand
                FROM edges e JOIN reached n ON n.node=e.t
                WHERE n.depth=? AND n.expand {incoming_condition}
            ) candidates""", [depth, depth])
        if rules["type_expansion"] == "unrestricted":
            db.execute("UPDATE step SET expand=true")
        db.execute("INSERT INTO facts SELECT h,p,t,? FROM step", [depth + 1])
        db.execute("INSERT INTO reached SELECT node,?,bool_or(expand) FROM step GROUP BY node", [depth + 1])
        db.execute("""CREATE OR REPLACE TEMP TABLE reached AS
            WITH nearest AS (SELECT node,min(depth) depth FROM reached GROUP BY node)
            SELECT r.node,n.depth::INTEGER depth,bool_or(r.expand) expand FROM reached r
            JOIN nearest n ON r.node=n.node AND r.depth=n.depth GROUP BY r.node,n.depth""")
    db.execute("""CREATE OR REPLACE TEMP TABLE facts AS
        SELECT h,p,t,min(hop)::INTEGER hop,sha256(to_json(list_value(h,p,t))) fact_id
        FROM facts GROUP BY h,p,t""")
    return unresolved


def unresolved_cvt_count(db, rules):
    """Require a matched event for this instance and physical relation path."""
    db.execute("""CREATE OR REPLACE TEMP TABLE unresolved_cvts AS
        SELECT DISTINCT r.s,r.p,r.o,c.node cvt FROM rdf r
        JOIN cvt_nodes c ON (r.s=c.node OR r.o=c.node)
        WHERE r.p IN (SELECT unnest(?)) AND
        (EXISTS (SELECT 1 FROM reached n WHERE n.depth<2 AND n.expand AND (r.s=n.node OR r.o=n.node))
         OR EXISTS (SELECT 1 FROM rdf exit_record JOIN reached n ON exit_record.o=n.node
            WHERE exit_record.s=c.node AND exit_record.p IN (SELECT unnest(?))
                AND exit_record.kind='resource' AND n.depth<2 AND n.expand))
        AND NOT EXISTS (SELECT 1 FROM events e WHERE e.graph_edge AND
            e.cvt=c.node AND ((e.h=r.s AND e.cvt=r.o AND e.entry_predicate=r.p)
             OR (e.cvt=r.s AND e.t=r.o AND e.exit_predicate=r.p)))""",
               [[NS + value for value in RELATIONS] + [iri(route["entry"]) for route in rules["cvt_routes"]
                                                     if route["mode"] == "relation"],
                [iri(route["exit"]) for route in rules["cvt_routes"]]])
    return db.execute("SELECT count(*) FROM unresolved_cvts").fetchone()[0]


def plan_requests(db, rules):
    """Freeze new description/expansion requests before starting another source pass."""
    build_graph(db, rules)
    db.execute("""CREATE OR REPLACE TEMP TABLE needed AS
        SELECT node,depth<2 AND expand expand FROM reached
        UNION ALL SELECT cvt,false FROM events
        UNION ALL SELECT o,false FROM rdf WHERE p=? AND s IN (SELECT node FROM reached)
        UNION ALL SELECT o,false FROM rdf WHERE p=? AND s IN (SELECT node FROM reached)
        UNION ALL SELECT s,false FROM rdf WHERE p=? AND o IN (SELECT node FROM reached)
        UNION ALL SELECT o,false FROM rdf WHERE p=? AND s IN (
            SELECT o FROM rdf WHERE p=? AND s IN (SELECT node FROM reached)
            UNION SELECT s FROM rdf WHERE p=? AND o IN (SELECT node FROM reached))""", [
                NS + "music.recording.releases", NS + "music.recording.tracks",
                NS + "music.release_track.recording", NS + "music.release_track.release",
                NS + "music.recording.tracks", NS + "music.release_track.recording",
            ])
    # Fetch schema-MID identity evidence and complete mediator descriptions, without model expansion.
    db.execute("""INSERT INTO needed SELECT s,false FROM rdf WHERE p=? AND o='true'
        UNION SELECT c.node,false FROM rdf edge JOIN cvt_nodes c ON edge.o=c.node
        WHERE edge.kind='resource' AND edge.s IN (SELECT node FROM reached)""",
               [NS + "freebase.type_hints.mediator"])
    # Resolve mediator identity even when its semantic exit has not been fetched yet.
    for route in rules["cvt_routes"]:
        db.execute("""INSERT INTO needed SELECT o,false FROM rdf
            WHERE p=? AND s IN (SELECT node FROM reached)
            UNION SELECT s,false FROM rdf WHERE p=? AND o IN (SELECT node FROM reached)""",
                   [iri(route["entry"]), iri(route["exit"])])
    # Unknown routes still need the complete instance description and incoming links.
    db.execute("""INSERT INTO needed SELECT DISTINCT c.node,false FROM rdf r
        JOIN cvt_nodes c ON (r.s=c.node OR r.o=c.node)
        JOIN reached n ON (r.s=n.node OR r.o=n.node)
        WHERE n.depth<2 AND n.expand AND r.p IN (SELECT unnest(?))""",
               [[NS + value for value in RELATIONS]])
    db.execute("""INSERT INTO needed SELECT r.o,false FROM rdf r JOIN cvt_nodes c ON r.s=c.node
        WHERE r.kind='resource' AND r.s IN (SELECT node FROM needed)""")
    db.execute("""CREATE OR REPLACE TEMP TABLE needed AS SELECT node,bool_or(expand) expand
        FROM needed WHERE node IS NOT NULL GROUP BY node""")
    db.execute("""CREATE OR REPLACE TEMP TABLE requests AS
        SELECT n.node,n.expand, EXISTS(SELECT 1 FROM cvt_nodes c WHERE c.node=n.node) cvt
        FROM needed n LEFT JOIN (SELECT node,bool_or(expand) expand,bool_or(cvt) cvt FROM done GROUP BY node) d
        USING(node) WHERE d.node IS NULL OR (n.expand AND NOT d.expand)
        OR (EXISTS(SELECT 1 FROM cvt_nodes c WHERE c.node=n.node) AND NOT d.cvt)""")
    return db.execute("SELECT count(*) FROM requests").fetchone()[0]


def select_records(db, rows, rules):
    import pandas as pd

    columns = ["byte_offset", "s", "p", "o", "kind", "datatype", "literal_language", "raw", "parse_error"]
    frame = pd.DataFrame(rows, columns=columns)
    db.register("incoming_frame", frame)
    db.execute("""CREATE OR REPLACE TEMP TABLE incoming AS SELECT byte_offset::BIGINT byte_offset,
        s::VARCHAR s,p::VARCHAR p,o::VARCHAR o,kind::VARCHAR kind,datatype::VARCHAR datatype,
        literal_language::VARCHAR literal_language,raw::BLOB raw,parse_error::VARCHAR parse_error
        FROM incoming_frame""")
    db.unregister("incoming_frame")
    inbound = [NS + name for name in ("music.release_track.recording", "music.release.track")]
    inbound += [iri(route["exit"]) for route in rules["cvt_routes"]]
    db.execute("""CREATE OR REPLACE TEMP TABLE selected AS SELECT i.* FROM incoming i WHERE
        (i.parse_error IS NOT NULL OR i.p IN (SELECT unnest(?))
        OR EXISTS (SELECT 1 FROM requests r WHERE r.node=i.s)
        OR EXISTS (SELECT 1 FROM requests r WHERE r.node=i.o AND
            (r.cvt OR i.p IN (SELECT unnest(?)) OR (r.expand AND i.p IN (SELECT unnest(?))))))
        AND NOT EXISTS (SELECT 1 FROM retained_offsets old
            WHERE old.byte_offset=i.byte_offset AND old.byte_offset BETWEEN
                (SELECT min(byte_offset) FROM incoming) AND (SELECT max(byte_offset) FROM incoming))""",
               [list(SCHEMA_PREDICATES), inbound, [NS + value for value in RELATIONS]])

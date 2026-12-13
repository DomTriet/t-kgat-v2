# A2: Freebase Extraction and Timestamp Assignment

Status: implementation and local fixture tests available; research/protocol review and a real Kaggle benchmark are
still pending. No full-dump extraction has been run.

This document records the A2 decisions agreed with the author, identifies the remaining review proposal, and selects
an implementation design. [protocol.md](../protocol.md), especially sections 3, 4, 7 and 9, remains the research source
of truth. It is still DRAFT v0. This specification does not amend it or mark these decisions as protocol **[FIXED]**.
The protocol changes listed below need independent review and incorporation before the production A2 run; code must
not silently substitute this document for missing protocol settings. No interaction window or model score is needed.

## Decision Status

| Category | Meaning in this document |
| --- | --- |
| Agreed | Confirmed by the author in the A2 discussion; pending incorporation into the protocol. |
| Review proposal | Not yet an approved research setting; explicitly identified below. |
| Technical decision | Execution/storage choices that must preserve the agreed facts and timestamp rules. Resource controls can change following benchmarks without changing the research scope. |

**Agreed:** use the full mapping, nine original KGAT Last-FM relations, two semantic hops in both directions,
schema-confirmed CVT handling, extraction plus timestamp assignment, the date rules below, and Kaggle Notebook Output
as the input to subsequent sessions. Keep undated facts. Do not apply temporal cutoffs in A2.

**Review proposal:** retain `common.topic.notable_types` facts, but do not use a shared type node to discover other
entities. For example, `recording A -> musical recording type <- recording B` must not introduce B solely through
that path. B can still be reached independently through other allowed paths or already be a seed. This changes
traversal, not the fact's timestamp rule, which is always NULL. The production run must record the reviewed choice;
the implementation must not silently enable the proposal or silently run unrestricted type expansion instead.

## Scope

A2 builds a reusable, window-independent KG and its time evidence. It does not extract interactions, choose dates or
window lengths, split data, apply k-core, select pruning thresholds, train models, or generate test scores. Building
`KG_t1` and `KG_t2` remains downstream of A2. NULL timestamps do not remove facts.

## Input

| Input | Identity and required verification |
| --- | --- |
| Mapping archive | [lastfm-links-recbole.zip](https://drive.google.com/file/d/1SqoD1_3VgqjrsOo4TJfoR_AeKe_jHl6x/view); record archive and member SHA-256. |
| Mapping member | `lastfm-links-recbole/item_links.tsv`; tab-separated `org_id`, `freebase_id`; normalize MID syntax for joins while retaining original values. |
| Mapping metadata | `lastfm-links-recbole/item_links.tsv.meta.json`; retain as upstream provenance, not as new-repository measurements or protocol decisions. |
| Freebase dump | [alex999819/freebase](https://huggingface.co/datasets/alex999819/freebase), `freebase-rdf-latest.gz`; mirror identifies snapshot `2015-08-09`. |
| Dump provenance | Pin a repository revision, retain its `SHA256SUMS`, and verify the entire compressed file before extraction, as protocol section 3.1 requires. Do not substitute the Internet Archive snapshot. |

The earlier source inspection observed 1,254,923 nonblank mapping data rows. This is a row count, not an independently
verified unique-item or unique-MID count. Reconcile the actual mapping in A2: raw rows, parsed rows, duplicate pairs,
distinct items, distinct MIDs, one-to-many links and invalid records. Preserve IDs as strings. Do not silently pick one
MID for a conflicting item; retain valid source links, report conflicts, and expose any unresolved mapping ambiguity.

Observed source hashes, to be verified again against the actual inputs used:

| Object | SHA-256 |
| --- | --- |
| Mapping ZIP | `d263440fd427618424d63b94a706d46f00f95e6b081a1b522fa7b51e5bbf7ef5` |
| Mapping TSV bytes | `ec6783bfae5c17b1495fcd244eabc58cf69af2ac9067bbab352ef948bb46705f` |
| Compressed Freebase dump, published by mirror | `b3d21c80dc512c8ed3c37279516340ef7a77027d593932c7c3fb22d40dfd47f4` |

The dump is 32,191,685,487 compressed bytes according to the mirror. That complete hash was not independently
computed during the discussion. Revision `6e01f784a8255f14b264e0aec99320ad3a1dc97c` was inspected; verify and pin the
revision actually used, rather than resolving a moving `main` at every session. Label compressed-file hashes,
uncompressed-byte hashes, member hashes and sample hashes separately.

## Graph Extraction

The relation IDs and order follow the original
[KGAT Last-FM relation list](https://raw.githubusercontent.com/xiangwang1223/knowledge_graph_attention_network/master/Data/last-fm/relation_list.txt).
All namespaces below abbreviate `http://rdf.freebase.com/ns/`.

1. Seed the graph with all valid MIDs in the mapping, independently of interactions.
2. Expand the first and second semantic neighborhoods through the nine target relations, considering both subject
   and object matches. Preserve original RDF direction. Do not create inverse predicates or remap model IDs here.
3. Include target facts traversed within this two-hop expansion. Merely having two boundary entities does not cause
   an unrelated edge between them to be added. Retain the minimum discovered semantic distance and path provenance.
4. Where schema confirms a mediated relation, crossing its CVT counts as one semantic hop. Preserve every RDF edge
   in that relation's representation, its CVT identity, and the schema evidence for the interpretation. RDF edge count
   and semantic hop count must be separate fields.
5. Apply the reviewed `notable_types` traversal choice explicitly. The review proposal above must not erase a type
   fact incident to an independently reached entity, nor prevent an entity reached by another allowed path.
6. Do not cap neighbors, sample facts, filter by entity popularity or prune rare relations to meet resource limits.

For a schema-confirmed mediated fact, retain its semantic endpoints, target relation ID and every original RDF
representation. Count a semantic target fact once even when several source paths support it, while reporting the
physical RDF records separately. An unconfirmed path must not be converted into a new semantic target fact.

Keep **target facts** and **supporting RDF** separately. Supporting predicates can be outside the nine relations:
dates, schema, CVT fields and recording-release membership links are necessary evidence, not extra model relations.
Follow these dependencies beyond the model graph boundary when needed for timestamp assignment. This does not expand
the target graph's two-hop scope.

Use the actual dump schema to identify mediator types (`freebase.type_hints.mediator`), entity types, property ranges
and reverse/master properties where relevant. An ID's spelling or the presence of a property named `from` is not
proof of a CVT or its meaning. Only schema-confirmed, relation-specific paths may count as mediated target relations.
Do not invent predicates, arbitrary CVT path compositions, or all-pairs edges between CVT participants.

For every relevant CVT retain its full RDF description, participating links needed to reconstruct the event, all
time fields including `from`/`to` when present, roles and schema references. A CVT may have no temporal field. Verify
the actual predicate paths before enabling a direct-date assignment rule. Record unresolved schema/path cases and
retain their raw evidence; do not call their semantic traversal resolved or fabricate dates.

## Timestamp Rules

For a target fact `(h, r, t)`, first consider an explicit date of that exact relation/event, including a correctly
matched CVT. It must refer to the same participants and role, not another event involving one participant. If that
evidence is absent, follow the relation-specific fallback table. `notable_types` is the unconditional NULL exception.

Definitions:

- `D(x)`: recording date from `x -> music.recording.date`.
- `R(x)`: earliest normalized release date among releases proven to contain the exact recording x. Use
  `music.release.release_date` and preserve the membership evidence, whether direct through
  `music.recording.releases` or through the schema-confirmed `music.release_track` representation.
- `A -> B`: use B only when no valid, semantically applicable A candidate exists. Never minimize across priority levels.

The [reference ontology](https://raw.githubusercontent.com/dki-lab/GrailQA/main/ontology/fb_roles) and preserved
[recording](https://github-wiki-see.page/m/freebase-schema/freebase/wiki/music-recording) /
[release](https://github-wiki-see.page/m/freebase-schema/freebase/wiki/music-release) descriptions support these
property interpretations. They do not establish their coverage in the selected dump; check the dump itself.

| ID / rule_id | Target relation | Fallback after exact relation/event evidence | Fallback date_source and meaning |
| --- | --- | --- | --- |
| 0 / `notable_types_null` | `common.topic.notable_types` | Always NULL. | `none`; no temporal assignment for classification. |
| 1 / `recording_release` | `music.recording.releases` | `t -> music.release.release_date`, else NULL. Never substitute a different release of h. | `semantic_inferred`; release-event proxy for this membership. |
| 2 / `recording_artist` | `music.recording.artist` | `D(h) -> R(h) -> NULL`. | `semantic_inferred` for recording date; `entity_existence` for first-release fallback. |
| 3 / `recording_engineer` | `music.recording.engineer` | `D(h) -> R(h) -> NULL`. | Same priority; recording-process proxy for the engineering role, then recording first release. |
| 4 / `recording_producer` | `music.recording.producer` | `D(h) -> R(h) -> NULL`. | Same priority; recording-process proxy for the production role, then recording first release. |
| 5 / `canonical_relation_time_only` | `music.recording.canonical_version` | NULL without evidence of the time of this exact relation. No automatic D(h) or R(h) fallback. | Exact relation/event evidence only; otherwise `none`. |
| 6 / `recording_song` | `music.recording.song` | `D(h) -> R(h) -> NULL`. Do not substitute the composition's completion date. | `semantic_inferred` for recording date; `entity_existence` for first release. |
| 7 / `version_relation_time_only` | `music.single.versions` | NULL without evidence of the time of this exact relation. No automatic D(t) or R(t) fallback. | Exact relation/event evidence only; otherwise `none`. |
| 8 / `recording_featured_artist` | `music.recording.featured_artists` | `D(h) -> R(h) -> NULL`. | `semantic_inferred` for recording date; `entity_existence` for first release. |

`canonical_version` points from recording to single; `single.versions` points from single to recording. If both
represent the same relation and use the same time evidence, their assignments must agree. A date of one endpoint's
existence alone is insufficient evidence for either relation. Do not add weak proxies to increase dated coverage.

Never fall back to birth dates, career starts, unrelated group-membership dates, the dump snapshot date, extraction
time, or an interaction timestamp. Keep unsupported facts with NULL. Low dated coverage is a result, not a failure
threshold or a reason to alter the graph or time rules.

### Date Normalization

| Original precision | Normalization |
| --- | --- |
| Year | Last calendar day of that year, 23:59:59 UTC. |
| Year and month | Last calendar day of that month, 23:59:59 UTC; handle leap years. |
| Full date without time | Same date, 23:59:59 UTC, including a complete January 1 date. |
| Full datetime with explicit offset | Convert the actual instant to UTC; do not replace its time with end of day. |
| Multiple dates of the same meaning at the selected priority | Normalize each valid candidate, then select the earliest; retain all candidates and the selection evidence. |
| CVT interval | Preserve both endpoints and their precision; use `from` only when it denotes the start of this exact relation/event. Never substitute `to` for a missing start. |

Output Unix seconds in UTC. Preserve the original lexical value, datatype and precision; normalization must not turn
year/month precision into day precision in reports. Treat January 1 as year-only only when explicit source evidence
establishes that interpretation, and retain that evidence. A bare naming convention is insufficient.

Do not conflate an actual validity interval with uncertainty caused by a partial date. Keep invalid, unsupported or
ambiguous date values and their reasons in the evidence/report; do not repair them by guessing, impose an A0-derived
plausible date range, or discard their target facts. A datetime with ambiguous timezone needs an explicit supported
interpretation before it can supply a timestamp; preserve it as unresolved otherwise. Preserve any original temporal
precision beyond whole seconds rather than silently truncating it for storage convenience.

### Assignment Metadata

One target fact may have multiple evidence candidates, but only one selected timestamp (possibly NULL). Keep a
candidate/evidence table and an assignment table instead of duplicating target facts for each candidate.

| Field | Required meaning |
| --- | --- |
| `timestamp` | Nullable Unix time in UTC; NULL is not zero or an epoch sentinel. |
| `date_source` | `direct`, `semantic_inferred`, `entity_existence`, or `none`; distinguish an entity's literal date from an explicit date of the target relation. |
| `date_semantics` | Meaning of the chosen date, such as relation start, recording-date proxy or recording-first-release proxy. |
| `rule_id` | Relation rule plus selected branch; include the version/hash of the complete rule table. |
| `precision` | Original precision of the selected value, not the precision introduced by normalization. |
| Date evidence | Raw value, RDF datatype, source entity, source predicate, normalized value, CVT ID and interval endpoints when relevant. |
| Provenance | Input revision/hash, source RDF records/byte locations, supporting path/schema and references to all candidates considered. |
| Missing/unresolved reason | Distinguish absent evidence, invalid date, unsupported value, ambiguous schema and no relation-specific temporal evidence. |

Do not finalize absent evidence as NULL merely because a scan prefix or session has ended. Assignments become final
only after the required support searches are complete. Partial reports must expose pending evidence separately.

Timestamp assignment must also run from saved target facts, complete candidate evidence and the rule bundle alone,
without opening the Freebase dump or accessing the network. Persist the actual supporting RDF/schema records, not
only byte offsets into the dump, and retain selected and unselected candidates, CVT roles/from/to and missing-evidence
search completion. Recomputing the agreed rules must reproduce timestamps, NULL reasons and metadata. A reviewed rule
change starts a new assignment lineage; it cannot resume an old incompatible checkpoint or overwrite prior results.
Check that the saved evidence covers any new dependencies before claiming a changed rule can be recomputed offline.

## Processing

Use **selective, phased streaming scans of the verified compressed source**, persistent Gzip indexing, immutable
Parquet staging and DuckDB for bounded-memory joins/deduplication. Do not build a complete Freebase triplestore or
stage the entire uncompressed dump. This favors predictable disk/RAM use over promising a single full scan.

### Source Placement and Indexing

Prepare the exact selected dump and mapping once as version-pinned Kaggle Input files, preferably in a private Dataset
controlled by the authors. This is transport/storage of the selected source, not permission to substitute another
Freebase copy. Input preparation is a separate prerequisite; this spec does not create or publish a Dataset. Check
the account's upload/storage limits and that Kaggle exposes the original Gzip bytes without automatic unpacking.

The [Kaggle Dataset documentation](https://www.kaggle.com/docs/datasets) describes **Remote Files**: create a
Dataset from a public URL, with Kaggle fetching the bytes directly. Use the pinned Hugging Face `resolve/<revision>/`
URL in [a2-settings.proposed.json](a2-settings.proposed.json), rather than downloading to Windows and uploading again.
The connector can also be attempted for the public mapping download URL. Drive confirmation redirects, this
particular 32 GB import, and preservation of the compressed file have **not** been verified in the account.
Kaggle documents archive unpacking; inspect the resulting Input and verify the original compressed SHA-256 before
using it. Do not silently recompress an unpacked file, substitute another snapshot, or store the dump in saved Output.
If Remote Files cannot preserve/import it, stop at this prerequisite and validate another cloud-to-cloud transport.

Keep the 32.2 GB dump out of Notebook Output: Kaggle currently documents a 20 GB output allowance. Record the raw
Input's immutable version and full-file verification result. Verify bytes before first extraction; a matching name
or advertised hash is insufficient. Verification reads compressed input and is not a full extraction. Rebind source
verification if the Input/version changes. Do not repeatedly download the dump for each continuation by default.

Use `indexed_gzip` to build seek points as scans advance; export the index at checkpoints and import it in the next
session. Store the next complete RDF record's uncompressed byte offset, not a text-stream cookie or a network
buffer's compressed position. Replaying from a nearby seek point is acceptable; silently decompressing from byte zero
on every continuation is not the selected design. Benchmark index export/import size, time, integrity behavior and
compatibility with the Kaggle Python image before relying on it. Claim Gzip CRC verification only when an
integrity-capable check has actually validated the complete stream and all members. Reaching EOF after an indexed
seek does not itself prove that check; distinguish it from the required whole compressed-file SHA-256 verification.
Sequential reads alone do not trigger this library's automatic index building. The implementation explicitly seeks
the decoder to the committed uncompressed position before exporting its index, then discards the read-ahead buffer.
Reuse the raw decoder throughout the session and create a new buffer at each unit; import the persisted index once
on session restoration. Keep the largest committed `index_coverage` and reuse that index without export while a
later scan is inside its coverage. It uses
4 MiB seek-point spacing and 128 KiB compressed/read-ahead buffers. A fixture larger than the spacing verifies both
the recovered bytes and that importing the index avoids reading the entire processed prefix again.

### Phases and Dependency Completion

| Phase | Work and persisted boundary |
| --- | --- |
| Prepare | Validate mapping, verify source, resolve settings/protocol compatibility, initialize lineage and resource controls. |
| Schema and seed discovery | Collect relevant schema and all nine-relation RDF incident to seeds, independent of row order; persist raw candidates and unresolved CVT/type requests. |
| Resolve first-hop CVTs | Retrieve complete relevant CVT descriptions, participant links and types through explicit dependency requests; resolve schema-confirmed semantic first-hop neighbors. |
| Expand second hop | Scan with the resolved first-hop frontier fixed, collect target relations in both directions, and complete any CVT representations needed at this layer. |
| Time evidence closure | Retrieve D/R values, exact recording-release membership, relevant CVTs and their complete fields, even beyond the target graph boundary; repeat support searches until their declared dependencies are resolved or absence is established by a complete scan. |
| Assign and report | Deduplicate target facts, normalize all candidates, apply the fixed rules, export assignments, statistics and final provenance. |

The exact number of physical passes is data-dependent, particularly for CVTs. Planned passes and their dependency
sets must be recorded. Do not discover a frontier midway through a pass and assume earlier RDF rows were searched
for it. Newly discovered requests need a subsequent complete search unless an existing staging index proves that
their source records were retained. Retain relevant support once acquired, so adjusting report generation or
recomputing the same assignment rules does not require another dump scan due to discarded evidence.

Deduplicate staged facts by exact RDF terms and evidence keys using DuckDB; query immutable selected-source Parquet
batches without copying all parents. This baseline does not build a full subject/object index of Freebase. A hash
can accelerate lookup but must not replace exact RDF-term equality. Preserve literal
datatype/language and original bytes through provenance. Do not serialize a Python dictionary of the whole graph or
assume every frontier, distinct key or candidate set fits in RAM. Use disk-backed tables and bounded batch membership
joins when sets grow. Do not copy all prior Parquet parts into writable storage just to query them.

Processing batches and durable commits are separate. One scan work unit keeps the decoder open across up to
`checkpoint_batches` (default 10), stopping earlier after `checkpoint_seconds` (600) or `shard_bytes` (256 MiB of
raw RDF). It stages selected records in a disk-backed pending table, seals one Parquet shard and exports one index
at the committed boundary only if the indexed range grew. A failed group replays from its previous checkpoint;
it does not skip pending rows.
An actual seek point may require bounded decompression replay, rather than a zero-byte continuation.

Build the retained physical-offset table and its lookup index once per restored session. Batch deduplication probes
that table within the batch's offset range; it no longer scans every raw Parquet shard per batch. Exact RDF-term
deduplication still happens separately for semantic facts. Refresh data views on restore/frontier completion, and
prepare graph/temporal joins once per assignment session, rather than rebuilding them per processing batch or
assignment partition. Frontier planning still reads accumulated evidence, and the offset index is reconstructed on
each session. These costs grow with retained data and must be measured; there is no claim of constant total cost.

Start sample work with A0's resource conventions where applicable: batches of 100,000 rows, a 4 GB DuckDB budget and
four threads. Also bound batch bytes for long RDF literals. Batch size, byte budget, index spacing, shard size,
checkpoint interval, spill limit and output/time reserves are execution controls, to be measured and recorded rather
than added as research parameters. Keep rebuildable DuckDB/spill state on scratch storage; preserve non-rebuildable
frontiers, parts and indexes in Output. Monitor actual available space, not just the advertised allowance.

DuckDB staging and spill, pending COPY files, and index export use scratch **outside** saved Output by default.
Each finished file is measured and admitted before copying into Output, including byte/file headroom, estimated next
index growth, metadata reserve and actual filesystem free space. Superseded owned indexes are deleted only after the
new checkpoint commits. A one-second monitor samples process/child RSS, scratch/output bytes and file count, and
interrupts long SQL on deadline, scratch limit or low free space. Parsing checks its deadline every 1,024 records.
Reserve at least the configured closing time and twice the largest observed checkpoint time before new work.
The 12 metadata file slots and 32 MiB metadata reserve are operational headroom, not Kaggle's published file limit.

Admission prevents knowingly publishing an oversized part; it cannot reserve the physical filesystem against other
processes. A native Gzip/index operation, filesystem copy or hash can outlast a polling interval; scratch COPY can
grow between samples. Hashing sealed Parquet respects the session deadline. Out-of-space, interrupted SQL or Output
admission failure restores the last committed state and removes this attempt's uncommitted published parts, then
reports `paused`. Failure before the first checkpoint is `failed`. A hard process/session kill still requires the
last **saved** Output. Actual index/flush/hash timings must establish a safe reserve before production.

### Checkpoint and Output Consistency

The session budget is approximately seven hours in total, including setup, verification where needed, index work,
joins and finalization. Reserve measured time/space for closing files and checkpoints; do not start an operation
that cannot be safely bounded or paused within the remaining budget. Assignment/merge phases also need partitioned
work units; do not leave a potentially unbounded final SQL merge until the last minutes. Exit early when all phases
are complete. No automatic launch of the next Kaggle session is assumed.

Commit a work unit in this order:

1. Finish the unit's RDF records; write and close its data, frontier changes, error accounting and index snapshot.
2. Hash and seal these immutable parts. Write a new checkpoint generation referencing their hashes, the previous
   generation, source identity, rule/protocol/code hashes, phase/pass/frontier identity and next record offset.
3. Atomically publish the checkpoint generation. Readers use only committed generations and ignore incomplete files.
   Derive authoritative counts from committed parts, not a counter updated independently of them.
4. Before continuing, validate all required parts and index compatibility. An incomplete unit can be replayed, but
   replay must not duplicate facts, evidence or counts in committed results.

Before any resume mutation or record processing, validate source and research-rule fingerprints against the committed
checkpoint. Source identity includes the verified dump/mapping hashes and pinned revisions. The research fingerprint
covers relation scope, hop/direction/CVT interpretation, the reviewed type-traversal policy, timestamp rules, date
normalization and schema paths used as evidence. Missing fingerprints or incompatible values must stop continuation
with a specific diagnostic; no force-resume, edited fingerprint or automatic reset may bypass this check. Record the
full protocol hash separately for provenance. Compatible resource changes such as batch size or time budget are
recorded without pretending they are research-rule changes. Validate checkpoint/output schema and Gzip index format
compatibility too. Reject missing parent parts and corrupted indexes; never silently select another run or an
unqualified latest parent Output version.

Use **delta Outputs**: each saved version contains new immutable parts and the current continuation state; checkpoint
manifests list every earlier part and the version that owns it. Attach all required ancestor Outputs as Inputs.
Check Kaggle's actual attachment/file limits and measure lineage growth in the sample; do not assume transitive
Inputs are automatically mounted or that the final Output contains all prior data. Consolidation, if needed, must
remain lossless and respect the current output quota. Stop with a resumable state before output capacity is exhausted.

The [Notebook documentation](https://www.kaggle.com/docs/notebooks) confirms multiple data sources and reuse of
Notebook Outputs. No authoritative numeric ancestor-attachment cap was established in this review; verify the
actual account/editor rather than assuming unlimited attachments or a specific number. Pin saved versions and
check that each required artifact is mounted. Hash validation rejects missing/corrupt ancestor files.

In the same notebook, `MODE='consolidate'` validates the current checkpoint and all its ancestors, coalesces Parquet
parts by kind, and copies active frontier/index files into a **new** self-contained Output. It preserves all logical
rows, offsets, scope and research fingerprints; completed state returns to report generation only. Save that Output,
then attach it instead of the old ancestors and return to `MODE='extract'`. Consolidation is all-or-nothing and
requires the complete retained state to fit one Output and the session budget. It does not checkpoint midway through
compaction. If it cannot fit, retain the original lineage and validate external cloud materialization before
continuing; multi-Output unlimited storage is not implemented or assumed.

Checkpoint schema is now **v2**. Old v1 checkpoints from the earlier PR implementation are intentionally rejected;
there is no force-resume or automatic migration. Regenerate fixture/sample lineages with the reviewed code Input.

A local checkpoint is durable only within the running machine. It becomes a cross-session recovery point after
Kaggle successfully saves the Output. An unexpected session loss can require replay from the last saved version;
this design cannot promise zero lost computation before that save. Long runs should use Save & Run All with explicit
parent Inputs; it starts a clean execution. The notebook must print what Output to save and attach next, not rely on
the interactive Python variables surviving.

### Parsing and A0 Coding Conventions

Match the existing A0 style: small functions with an explicit numbered flow, a thin `argparse` entry point, bounded
batches, Pandas only for bounded tabular batches, DuckDB for shared joins/aggregates, `psutil` measurements, UTF-8 JSON
with no NaN, `pathlib`, explicit error accounting and readable progress messages. Use standard-library utilities
where adequate; avoid an unrelated framework or duplicated notebook-only business logic.

The implementation is in `source/data/extraction/`, with one Kaggle notebook as a thin caller of the same
functions used locally. Correctness tests are in `source/tests/test_a2_extract.py` using A0's `unittest` convention. Read
research rules from reviewed protocol entries and reject stale/incompatible rules as A0 does; operational paths and
resource settings are CLI/notebook configuration. Record code, protocol, rule-table and dependency versions/hashes.

Kaggle's writable root is `/kaggle/working`; keep generated artifacts beneath its `datasets/intermediate/a2/`
subdirectory. Local outputs stay under the repository's `datasets/intermediate/a2/`. Source Input paths and access
configuration are not hardcoded private paths. Scratch directories must not be confused with persistent outputs.

Parse complete RDF records, not whitespace-split strings. Account for literal escapes, languages, datatypes, unusual
Freebase numeric forms, invalid UTF-8 and malformed records. Preserve raw failures and reasons; never silently replace
invalid bytes or discard malformed lines. Reconcile physical records, parsed records and failures per pass. Blank
lines/comments, if present, are accounted for separately. Scope parser limitations and unresolved evidence in reports
rather than representing a partial result as fully verified.

| File | Responsibility |
| --- | --- |
| `a2_io.py` | Protocol compatibility, hashes, MID normalization and lexical RDF parsing. |
| `a2_graph.py` | Disk-backed frontier planning, deduplication, two-hop extraction and schema/CVT validation. |
| `a2_time.py` | Date normalization and evidence-based assignment. |
| `a2_extract.py` | Source verification, run/main/CLI, resource budgets, checkpoint/export, reassignment, consolidation and notebook/benchmark orchestration. |
| `a2_kaggle.ipynb` | The single user-facing notebook for all sessions; configuration, setup, core invocation and display. |

Only `indexed_gzip` is new relative to A0's runtime dependencies. The RDF parser is record-based and keeps lexical
values unchanged, including Freebase's bare numeric/boolean forms. It classifies unsupported records rather than
silently coercing them. No RDF graph is loaded into memory. An oversized record fails explicitly before advancing
its checkpoint; increase the operational byte budget and resume. Actual dump parser coverage still needs the sample.

## Running the Script

Use the existing Anaconda environment; no repository virtual environment is required:

```powershell
conda activate python
python -m pip install -r source/data/extraction/requirements-a2.txt
python -m unittest discover -s source/tests -v
```

The current protocol intentionally has no machine-readable A2 settings yet. `read_protocol()` requires exactly one
fenced block whose language is `a2-settings`, containing JSON. It errors before starting a real run when that block
is missing. Tests create their own temporary fixture protocols; no fixture settings are a production fallback.

[a2-settings.proposed.json](a2-settings.proposed.json) contains the complete proposed block for review, **not an
active protocol configuration**. It intentionally keeps `review_status: pending`; `mapping.revision: null` makes it
non-runnable until real provenance is recorded. Do not paste it into protocol unchanged or flip a flag as a substitute
for independent review.

| Proposal item | Review / verification status |
| --- | --- |
| Nine relations, hops, direction and timestamp/normalization rules | Agreed in discussion; still need alignment/review in the protocol. No new research values in this PR. |
| `type_expansion: terminal` | Explicit teammate-review proposal, not an approved production traversal default. |
| `cvt_routes: []` | No actual dump/schema routes verified here. Empty means none configured, not that CVTs are absent; full runs refuse unresolved observed target representations. Add only evidence-backed reviewed routes. |
| Dump revision | Previously inspected HF revision pinned in the proposal; verify that this is the version imported into Kaggle. |
| Dump SHA-256 | Publisher-reported compressed hash; no independent whole-dump computation in this review. Runtime must verify actual bytes. |
| Mapping SHA-256/member hash | Previously observed bytes as recorded above; reverify mounted archive/member. |
| Mapping revision | Unknown; deliberately `null`. Record a real upstream revision or reviewed immutable source identity before enabling execution. |

The independently reviewed block must contain:

| Key | Contract |
| --- | --- |
| `version`, `review_status` | Contract version `1`; `pending` allows explicitly labeled samples only, `reviewed` is necessary for a full run. These fields record the review; editing the flag is not itself review. |
| `sources.dump` | `url`, pinned `revision`, full-file `sha256`; snapshot can also be recorded. The mounted local file is supplied separately. |
| `sources.mapping` | `url`, `revision`, archive/TSV `sha256`; for a ZIP, explicit `member` and `member_sha256`. |
| `rules.timestamp_rules` | The nine exact relation names mapped respectively to `null`, `release_tail`, `recording_head`, `recording_head`, `recording_head`, `relation_only`, `recording_head`, `relation_only`, `recording_head`. |
| Other `rules` fields | `hops: 2`, `direction: both`, `cvt_hop: schema_semantic`, `timezone: UTC`, `date_only: end_of_day`, `partial_dates: period_end`, `multiple_dates: earliest_same_semantics`, `entity_life_fallback: false`, `recording_date: music.recording.date`, `release_date: music.release.release_date`. |
| `rules.type_expansion` | Explicit review decision: `terminal` for the proposal above, or `unrestricted` if that is what the authors review. No implementation default decides this. |
| `rules.cvt_routes` | Explicit list, including an empty list when no paths are verified. Each route names `relation`, `entry`, `exit`, `cvt_type`, nullable `from`/`to`, `mode` (`relation` or supporting `event`) and a `filters` dictionary of exact role predicate/resource pairs. Properties/types must be verified in the retained schema. |

The accepted contract is checked, not merged with hidden research defaults. Unknown rule fields or unsupported values
require implementation/review work. A full run cannot complete with unresolved target CVT representations. Samples
retain and report unresolved paths rather than inventing relation dates. Date-only Unix values follow the agreed
UTC end-of-day convention, not the machine timezone.

After the reviewed protocol configuration exists, a local sample can use:

```powershell
python source/data/extraction/a2_extract.py --dump datasets/raw/freebase-rdf-latest.gz --mapping datasets/raw/lastfm-links-recbole.zip --max-rows 100000 --output datasets/intermediate/a2/sample_01
```

For an unfinished run, pass `--resume <previous-output>/checkpoint.json` and `--parent <ancestor-output>` for every
required parent. A new Output directory produces a delta; resuming the same unfinished local directory is also
supported. Keep `--max-rows` and `--assignment-partitions` identical within a lineage. Batch sizes, memory and session
budgets can change. Source, research, protocol, code or incompatible layout/index changes fail before output mutation.
Completed outputs are never overwritten.

To prepare a code-only Input for Kaggle without pushing an unreviewed branch:

```powershell
python source/data/extraction/a2_extract.py --package-code datasets/intermediate/a2/a2-code.zip
```

This bundles the four modules, notebook, requirements and the supplied protocol, with Git commit/dirty state and
code/protocol hashes in `code_revision.json`. It does not include data and does not create/upload a Kaggle Dataset.
When .git is absent on Kaggle, the final manifest validates and uses that revision metadata. File hashes identify
the actual code even when the recorded Git commit is the base of uncommitted A2 work.

Import `source/data/extraction/a2_kaggle.ipynb` into Kaggle and attach the code snapshot and verified raw Inputs. If
uploading the code ZIP, ensure Kaggle exposes its repository directory tree; configure `CODE_ROOT` if discovery is
ambiguous. Configure Input paths or use unique-file discovery, then Run All. The notebook defaults to a sample and
disables full extraction. For continuation attach the saved Output and every referenced ancestor; the same notebook
discovers a unique latest checkpoint, rejects divergent runs, and skips completed work. No per-session source edits
are needed. A completed Input is verified and displayed without redoing extraction.

Operational defaults are seven hours including setup, a 300-second closing reserve, 18 GB of writable Output and
400 files. These are configurable conservative execution limits, not research parameters or claims about available
Kaggle capacity. The sample must validate them against the actual account/environment. Partial state is in
`checkpoint.json`; a final `manifest.json` appears only after assignment and count verification. The whole original
compressed source is verified again on resume; this costs sequential compressed I/O but does not redo extraction.

The notebook also exposes checkpoint cadence/time, raw shard size, scratch and metadata reserves as execution-only
settings. These may change on compatible resume; they are recorded in outputs and do not alter scope or date rules.

`recompute(evidence_root, output, settings, parents=...)` in `a2_extract.py` runs assignment from saved evidence alone.
It never opens the dump or mapping. It requires completed extraction, matching source provenance, sufficient saved
dependencies, and a new output directory; new rules cannot force-resume the old extraction lineage. It writes a
separate `reassignment.json` with parent and rule/artifact hashes.

## Outputs and Statistics

The proposed layout is under `datasets/intermediate/a2/<run>/`; large data are partitioned Parquet and reports are
CSV/JSON. File names are technical choices, not protocol parameters.

| Artifact | Contents |
| --- | --- |
| `mapping/` | Original identifiers, normalized joins, mapping provenance and diagnostics. |
| Target-fact columns in `assignments/` | Unique `(h,p,t)`, `hop` and `fact_id`; original directions. No duplicate standalone copy of the target graph is needed. |
| `records/` | Source byte offsets, parsed RDF terms, raw bytes and `parse_error`; includes schema, CVTs and all acquired temporal evidence. |
| `candidates/` | All normalized date candidates, selected or unselected, with priority, source/precision, raw value and evidence references. |
| `assignments/` | One selected timestamp/NULL and required metadata per target fact. |
| `work/`, `indexes/`, `checkpoint.json` | Frozen description/expansion requests, reusable Gzip indexes and the latest atomic committed generation. |
| `relation_stats.csv` | All nine relations, including zero-count relations; totals, dated/NULL counts and dated fraction. |
| `date_stats.csv` | Counts/fractions by relation, date_source and original precision, including their joint distribution. |
| `timestamp_report.json` | Date ranges, interval forms, invalid/ambiguous values, multiple candidates and missing reasons. |
| `summary.json` | Mapping/fact/node counts, phase progress, source accounting, runtime, RAM, disk and resource settings. |
| `benchmark.json` | Sample record visits/sec; per-unit throughput against retained count; accumulated checkpoint, index build/export/import/seek and source/ancestor checksum timings; sampled RSS/disk/file peaks and execution settings. Not a full-run estimate or Kaggle sign-off. |
| `unresolved_cvt_facts.csv` | Per-instance unresolved target RDF paths, with original subject/predicate/object and CVT identity; retained raw evidence stays in `records/`. An incomplete sample must not disguise these as resolved semantic facts. |
| `comparison.json` | Benchmark comparison of exact logical multisets in mapping, physical records, assignments and candidates, including duplicate counts; packaging hashes may differ. |
| `manifest.json` | Final successful-run provenance and artifact hashes; no self-hash. Paused runs use checkpoint manifests, not a final success manifest. |
| `run_status.json`, `next_session.md` | Running/paused/failed/complete, current phase, recovery details and exact next-session instructions. |

Keep these three JSON contracts consistent with A0, extending them for A2 rather than changing existing meanings:

- `summary.json`: retain applicable names/units such as `scope`, `source`, `errors`, `total_seconds`,
  `peak_observed_rss_bytes`, `batch_rows` and `memory_limit`. Separate dump and mapping provenance and per-pass scan
  accounting; repeated scans must not inflate unique-fact totals. Label paused summaries as partial snapshots.
- `manifest.json`: retain `scope`, `source`, `settings`, `commit`, `script_sha256`, `versions` and `reports`, with
  SHA-256 values for referenced artifacts. Add notebook/rule hashes, source-specific verification and checkpoint
  lineage explicitly. Distinguish compressed dump, RDF bytes, mapping member and sample hashes; do not repurpose an
  A0 hash field with another meaning. Publish this final manifest only after successful completion, as A0 does;
  checkpoint generations carry partial-run provenance. A manifest never hashes itself.
- `run_status.json`: preserve A0's `running`, `failed`, `complete`, `scope` and failure `error` meanings. Add `paused`
  for a successfully checkpointed, unfinished run, together with phase, checkpoint and next-step references. Seven
  hours ending or an extraction phase finishing must not mark an unfinished assignment/reporting pipeline complete.

For a relation with N unique target facts, dated fraction is the number with a non-NULL final timestamp divided by N.
Give denominators explicitly for source/precision breakdowns: both their share of all facts and, where useful, their
share of dated facts. If N is zero, report zero counts and an undefined fraction, not a fabricated percentage. Keep
raw RDF-edge/CVT/evidence counts separate from target-fact counts. Report unresolved candidates and incomplete phases
separately in partial runs; do not count pending assignments as final undated observations.

Report linked item/MID counts and the share of mapped items with target facts separately. Without a full item
universe, mapping coverage over all LFM-1b items is unavailable, not 100%. Coverage and temporal filtering on the
chosen interaction set remain downstream protocol measurements. No low-coverage stopping threshold is introduced.

Mark sample runs as `scope: sample`, with exact source ranges/selected fixture IDs and what evidence is incomplete.
Never claim a sample hash or prefix integrity check is a full-file verification. `status: complete` for a full A2 run
requires all extraction frontiers/searches, assignment, reports and committed artifact checks to be finished; a
successfully paused seven-hour session is not a complete A2 run. Keep prior saved outputs immutable.

## Verification

Local fixtures and notebook cells are tested with `unittest`; the real-source/Kaggle benchmark below remains pending.
Do not run full extraction merely because the notebook executes on a prefix.

### Correctness Fixtures

Use a small hand-checkable RDF fixture and mapping, generated inside tests rather than committing a dataset. Cover:

- Both directions, a shared neighbor, duplicate RDF records, multiple seeds reaching the same fact, two-hop boundary
  edges, unreachable entities and a chain beyond the allowed scope.
- A type hub: keep its target facts and verify the proposed non-expansion behavior independently of reachability by
  other paths; also make the unrestricted alternative observable for teammate review.
- A schema-confirmed CVT representing one semantic hop but multiple RDF edges, complete roles/from/to fields, another
  event with the same participant, a CVT without dates and an unconfirmed mediator path.
- Source rows reordered so that schema, dates and membership appear before or after their references. Output must
  not depend on row order. Do not infer absence from a prefix.
- All nine timestamp rules, unconditional notable_types NULL, exact-relation dates taking priority, D before R,
  release-specific dates, and canonical/versions remaining NULL despite endpoint dates when relation evidence is absent.
- Year, month, leap year, full January 1, evidence-backed year placeholders, end-of-day UTC, explicit timezone
  conversion, pre-epoch values, invalid/unsupported dates, same-meaning minima and conflicting date semantics.
- Recording appearing on multiple releases; no accidental use of an earlier unrelated release for a release edge.
  An inverted canonical/version pair must use consistent evidence if it is dated.
- Invalid UTF-8, escaped literals and malformed RDF; account for every physical record and preserve failures.
- Rule/protocol mismatch, source change, hash/CRC corruption, NULL storage and reproducible source/precision counts.

### Resume and Failure Tests

Compare an uninterrupted run against runs paused across different batch, RDF-record, shard and Gzip-index boundaries.
Compare sorted logical facts, evidence, assignments, counts and relevant hashes; byte hashes of differently packaged
Parquet are not a substitute for logical equality. Test a final short session and rerunning an already completed stage.

Inject failures before/after part sealing and before/after checkpoint publication. Verify recovery from the latest
committed generation, no skipped records, no duplicate committed counts, and no use of partial files. Also test missing
ancestor Outputs, stale/corrupt indexes, changed mapping/rules, unavailable sources and a fresh process with only saved
Inputs. On Kaggle, actually save a sample Output, start a new execution, attach the versioned Inputs and resume it.
An in-process pause alone does not verify the cross-session workflow.

Verify source/rule mismatches are rejected before output mutation or reading the next record, while compatible resource
changes remain resumable. Check the A0-compatible JSON fields, hash meanings and absence of a final success manifest
on pause/failure. Recompute assignments from saved evidence with dump/network access disabled and compare timestamps,
NULL reasons, source/precision metadata and statistics with the original assignment.

### Resource Benchmark

Use **the same** `a2_kaggle.ipynb`; no copied extraction cells or additional notebook is needed:

1. Resolve the configuration/source prerequisites above, attach versioned raw/code Inputs, select CPU, and set
   `MODE='benchmark'`. Keep finite `BENCHMARK_SIZES` (defaults 100,000 and 500,000) and compare
   `BENCHMARK_CADENCES=(1,10)` with the same processing batch settings. `PARENT_ROOTS=[]` starts independent profiles.
   Each `n<size>_c<cadence>/` has normal checkpoint/summary/manifest/benchmark outputs. If all profiles cannot fit one
   session/Output, use fewer finite profiles per execution; do not interpret a quota stop as completion.
2. Run a continuous finite profile with `MAX_WORK_UNITS=None`; save its Output. Separately start the same finite
   profile with a small positive `MAX_WORK_UNITS`, save its paused Output, attach it as Input in a fresh session,
   set `PARENT_ROOTS` to that lineage's mounted profile roots (or auto-discover when unambiguous), and remove the
   limit. Keep `MODE='benchmark'` and the same size/cadence/assignment layout. Several continuations may be needed.
   Use distinct Output roots; do not accidentally discover the continuous run as the resumed run's parent.
3. Attach both completed profile roots plus their ancestors. Set `MODE='compare'`, `COMPARISON_ROOTS` to those two
   roots and use a new `OUTPUT_ROOT`. `comparison.json` must report `equal: true`; it compares logical multisets,
   including duplicate counts, rather than requiring identical Parquet packaging. Record scope, source hashes and
   settings with the comparison. Also exercise `MODE='consolidate'` then resume with **only** its saved Output.
4. Inspect each `benchmark.json`: `record_visits_per_second` includes session verification/index/SQL overhead;
   `processing_samples` records per-unit seconds, visits and cumulative retained records. Calculate unit visits/sec
   against retained size to detect slowdown. `timings` separates source checksum, checkpoint validation (including
   ancestor hashes), processing batches, index build/export/import/seek and checkpoint work. Counters accumulate
   across committed sessions; a replayed uncommitted attempt is not authoritative processed work.
5. Record sampled RSS including children, scratch/output/combined disk peaks and Output file peaks, plus final bytes
   and file count. A one-second sample is an observed lower bound, not a guaranteed instantaneous OS peak.
   Checkpoint timing includes index build/export/hash and pre-publication admission; it excludes the final atomic
   JSON replacement itself. Time Kaggle Output save/mount externally: repository code cannot observe these actions.
   Validate actual file/attachment quotas, disk free space and the 300-second closing reserve before production.

Run bounded, explicitly labeled real-source samples after source verification, in addition to fixtures. Record byte
ranges and avoid interpreting an RDF prefix as representative KG/date coverage. Exercise musical facts, CVT/evidence
lookups, joins, deduplication and reporting, not only decompression of an easy prefix.

Measure source read/hash speed, decompressed bytes and records per second, selected/staged bytes, RAM peak including
child processes, DuckDB/spill disk, checkpoint/index export size and latency, Output save/restore cost, resume replay
distance, and assignment/merge time. Record environment versions, CPU/GPU selection and resource settings. Include
larger samples to detect nonlinear join/spill behavior; do not extrapolate from one short prefix alone.

Acceptance before full extraction: fixture expectations match; interrupted and uninterrupted results agree; the
fresh Kaggle continuation works; checkpoint/finalization fit within the session reserve; storage and all required
ancestor attachments fit the actual limits; and a measured runtime/space estimate covers the planned passes and final
joins. No arbitrary throughput, RAM, graph-size or dated-coverage threshold is a research selection rule. If the
execution plan does not fit, change technical partitioning/storage and remeasure; any scope change needs review.

The target deadline discussed is before the night of 2026-12-15 (Asia/Saigon). Until these measurements exist, do not
claim a duration, number of seven-hour sessions, GPU speedup or deadline guarantee.

## Known Limitations

- Local fixture tests and fresh Python-process notebook tests do not constitute an actual Kaggle save/restore or
  full-source benchmark. Those checks remain necessary before full extraction.
- Selective dependency closure requires multiple complete source passes; compressed hashing is repeated at each
  continuation. Staging joins and many ancestor files may dominate runtime. Do not extrapolate from tiny fixtures.
- Output byte/file limits are execution stop conditions. The real benchmark must verify attachment limits, index
  size, closing reserve and total source/Output storage; the notebook cannot create durable cross-session storage
  until the user saves the Output.
- CVT paths must be explicitly reviewed and confirmed by schema. Unknown paths remain reported evidence; full
  assignment refuses unresolved target CVT representations. No generic path inference supplies a missing date.
- Unsupported or ambiguous dates retain their lexical evidence and an error/NULL reason. Recording/release proxies
  and end-of-period normalization do not establish when knowledge entered Freebase. G1 semantic checks still apply.

## Protocol Delta for Teammate Review

| Location | Required clarification/change; not applied by this document |
| --- | --- |
| Section 3 / section 9 | Full mapping, window independence, nine target relations, two semantic hops in both directions, and schema-confirmed CVT interpretation. |
| Section 3 / section 9 | The explicit proposal to keep notable_types but forbid expansion through shared type nodes; record the review decision. |
| Section 3 / section 9 | Exact relation rules, recording-date/release fallbacks, canonical/versions relation-evidence-only rule and unconditional notable_types NULL. |
| Section 3 / section 9 | UTC Unix time, partial-date/end-of-day conventions, same-meaning minima and interval handling. |
| Section 3.5 | Source/precision/provenance breakdowns supplement the existing per-relation time check. |
| Section 7.7 | Replace the birth/career-start proxy description with the agreed recording-based rules and their limitations. |
| Sections 4 and 11 | Clarify that assigned event/entity dates are proxies for fact validity, not observations of when a fact entered Freebase; retain G1 semantic checks. |

Existing protocol behavior stays in force: provenance before extraction; separate coverage rates; undated facts
retained in downstream temporal variants; no minimum coverage threshold; no model/test results in A2; independent
review and one topic per PR. There is no frozen tag to amend at present. If a tag exists when a later change is made,
follow the repository's notes/new-tag process. Do not freeze or edit the protocol automatically from this spec.

Remaining execution prerequisites are the teammate's type-traversal review, protocol alignment, verified raw Input
availability, actual schema/path validation, and passing the sample tests/benchmark. Unavailable direct-date paths
yield NULL where the agreed rules have no fallback; they are not a reason to invent temporal evidence.

## Technical References

- [Kaggle Notebooks](https://www.kaggle.com/docs/notebooks): versioned Inputs/Outputs, Save & Run All, output allowance
  and session specifications; recheck the actual environment before running.
- [Kaggle Datasets](https://www.kaggle.com/docs/datasets): preparing private, versioned Input storage; verify upload
  behavior and available storage rather than assuming the Gzip bytes survive unchanged.
- [indexed_gzip](https://github.com/pauldmccarthy/indexed_gzip): persistent seek indexes; ordinary Gzip seeking can
  otherwise replay decompression from the beginning.
- [Freebase-Setup](https://github.com/dki-lab/Freebase-Setup): mediator/schema properties and known literal-format
  issues; a complete triplestore is not the selected Kaggle execution design.

# A2 Source and CVT Audit — 2026-12-13

This audit records source inspection, not a full extraction or a Kaggle benchmark. Research decisions are in
[protocol.md, section 3](../protocol.md#3-knowledge-graph-steps-a2-and-a3). Generated responses and samples stay under
`datasets/intermediate/a2/source_audit/` and are excluded from Git.

## Source Identity

- Mapping: downloaded the complete original public ZIP (9,719,930 bytes) and hashed it independently:
  `d263440fd427618424d63b94a706d46f00f95e6b081a1b522fa7b51e5bbf7ef5`.
- ZIP member `lastfm-links-recbole/item_links.tsv`: 23,158,719 bytes, SHA-256
  `ec6783bfae5c17b1495fcd244eabc58cf69af2ac9067bbab352ef948bb46705f`.
  The member has 1,254,923 data rows; this does not assert unique-item or unique-MID counts.
- No official immutable mapping revision was returned. Both authors approved using the verified archive content
  identity: `sha256:<archive digest>`. Runtime checks the entire archive and its member again.
- Dump: [pinned mirror revision](https://huggingface.co/datasets/alex999819/freebase/tree/6e01f784a8255f14b264e0aec99320ad3a1dc97c),
  expected size 32,191,685,487 compressed bytes. Its pinned `SHA256SUMS` and Hugging Face LFS object identity agree on
  `b3d21c80dc512c8ed3c37279516340ef7a77027d593932c7c3fb22d40dfd47f4`.
  The whole dump was **not** downloaded or independently hashed here. A2 must do that verification on actual bytes.

The selected file's first 2,097,152 compressed bytes were read through HTTP Range and inspected as RDF. The range
hash is `df1940cdf1ef39dd7559cc9fc7e9b05cee6f0fe25da1464e6ed1f59a47d79816`, which is **not** a whole-source hash.
The Gzip `SZ` header lists 200 member sizes whose sum matches the published file size. Separate 64 KiB member
prefixes at offsets 152,461,641; 307,908,435; and 32,038,963,592 also decompressed. This bounded inspection confirms
actual RDF/schema bytes and concatenated members; it does not establish music graph coverage or absence of CVTs.
The production decoder still uses validated `indexed_gzip` indexes, not guessed compressed offsets.

## Actual Freebase Schema Inspection

Read-only, bounded queries were sent to the public [QLever Freebase endpoint](https://qlever.dev/api/freebase),
using [the Freebase UI](https://qlever.dev/freebase). Its index reports 3,124,791,163 normal triples, but does not
publish the selected mirror's compressed SHA-256. These are genuine Freebase observations used to check schema
interpretation; they are **not** an alternative KG input or proof of byte identity with the pinned dump. Production
interpretations must be re-established from retained selected-dump schema and instance triples.

The property query used `VALUES ?s` for the nine relations, recording date, release date, recording tracks and
release-track properties, then selected `type.property.expected_type`, `schema`, `reverse_property` and
`master_property`, with `LIMIT 200`.

| Target relation | Observed expected type |
| --- | --- |
| `common.topic.notable_types` | `type.type` |
| `music.recording.releases` | `music.release` |
| `music.recording.artist` | `music.artist` |
| `music.recording.engineer` | `music.engineer` |
| `music.recording.producer` | `music.producer` |
| `music.recording.canonical_version` | `music.single` |
| `music.recording.song` | `music.composition` |
| `music.single.versions` | `music.recording` |
| `music.recording.featured_artists` | `music.featured_artist` |

The endpoint returned no positive mediator flag directly on those named range types. **Absence is not proof that
a type is not a mediator.** The flag must also be checked through its explicit schema identity, for example:

```sparql
PREFIX ns: <http://rdf.freebase.com/ns/>
SELECT ?id ?mid ?mediator WHERE {
  VALUES ?id { "/music/recording" "/music/release_track" "/music/track_contribution" }
  ?mid ns:type.object.id ?id .
  OPTIONAL { ?mid ns:freebase.type_hints.mediator ?mediator }
} ORDER BY ?id LIMIT 50
```

Observed: `music.recording` resolves to `m.0kpv11` with explicit `false`; `music.release_track` resolves to
`m.0j5pkz7` with no returned mediator flag; `music.track_contribution` resolves to `m.03zf72x` with explicit `true`.
The nine range identities were queried as well; no positive mediator was returned for them. The implementation
now retains schema-MID descriptions and uses `type.object.id` evidence to join a flag to its named type. It accepts
direct flags too. It does not infer CVT identity from an ID's spelling or from absence of a topic label.

## Candidate Paths and Decisions

| Observed path | Evidence and disposition |
| --- | --- |
| `recording.tracks -> release_track.release` | Both property ranges/domains and actual membership instances were observed. A query requiring the direct `recording.releases` edge returned the same recording/release pairs. Keep this as exact release-membership evidence. No positive mediator flag was returned for release_track, so do not enable it as a CVT semantic-hop route. |
| `recording.contributions -> track_contribution.contributor`, with `track_contribution.role` | The contribution type has an explicit positive mediator flag through schema MID identity. Its inspected properties are contributor, role and track, with ranges artist, performance_role and recording. This does not establish a primary recording.artist, producer or engineer edge. Keep full relevant CVT evidence; do not map arbitrary performance roles to the nine target relations. |
| A direct date on either inspected auxiliary structure | The inspected property lists establish no from/to date property. No relation-time route is enabled; do not invent a date predicate or reuse an artist's life dates. |

One exact release-membership example returned by the bounded query is recording `m.015_jcf`, release-track
`m.0kl65wn`, release `g.120rlm38`. The release-track has both recording/release properties and types `common.topic`
and `music.release_track`. This is supporting membership evidence, not an added model relation or a date.

Therefore the reviewed configuration explicitly keeps **`cvt_routes: []`**: no target/direct-date CVT route met all
required checks. This does not disable CVT discovery or discard supporting CVTs. It also does not assert that all
possible CVT structures have been enumerated. Relevant target candidates that remain unresolved in the selected
source are retained/reported and prevent full completion. A newly evidenced route needs an explicit protocol update;
no automatic role/predicate inference may turn this empty list into guessed routes.

## Reproducibility of the Inspection

Response hashes below identify the exact bounded observations saved locally, not a new data-source revision.

| Response | SHA-256 |
| --- | --- |
| Property ranges/domains | `5912a4c98e8d56ca985ce1d03db36afc30ae328f3c2a7d596f37b6e12e8dc047` |
| Type identity/mediator query | `a0a8dc1e4efcb6840f7c5d07f88725735392e033871d0b6ddb8b3b81b76ced55` |
| release_track / track_contribution property lists | `5c0d4a2e38fcb9283270ebf6c35f415659b5d05eb7d8c8dc4398fc18652ec402` |
| Three matched direct/auxiliary membership examples | `5789ab69508197fd522906f1d82831638e9c639e87028b3542e496e91bf23808` |
| Exact schema-MID and membership evidence | `003eaf17acd64b99e8490801ed403ec23f922aa42193f6d6cd8722e91ae06f38` |

The endpoint is unversioned; later responses may differ. Source validation remains against the pinned raw dump,
never these endpoint responses. No full extraction, production timestamp coverage estimate or Kaggle run was performed.

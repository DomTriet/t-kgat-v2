# protocol.md — DRAFT v0 (not frozen, no tag)

Question this file answers: what exactly do we run, in what order, with which parameters, and how do we read the result?

Every value or rule carries one label. A step that only describes what is done carries none.

- **[FIXED]** comes from the thesis notes or the advisor's remarks (15/11, 05/12, 08/12); changing it needs the advisor.
- **[PROPOSED]** a concrete value or rule suggested here; both authors confirm or change it before the tag.
- **[OPEN]** must be decided before the step named in section 9. It is never decided after seeing a score.
- **[CONFIRMED]** records agreement by both authors; it does not freeze unrelated open protocol decisions.

Section 9 gives each value a **Basis**: "convention" (common practice or the KGAT paper, not tested here) or "none yet" (a
guess nobody has defended). Before the tag, both authors give each "none yet" a basis or accept it as a convention.

No result number is typed in this file. Numbers come from code and are recorded in `results/registry.csv`.

## 0. How this file works

1. This file is the single source of truth. A parameter is valid only if it appears here (section 9 for values).
   Configs read from it and a test compares them.
2. Freeze: commit and tag `protocol-vN` **before** anyone looks at a new validation score. After a tag, a change is a new
   tag plus one line in `knowledge/notes.md`.
3. The writer of a section is not its reviewer. Both authors approve the PR that freezes a version.
4. Test scores do not exist until the gate in section 8. Every run before it is validation-only.

## 1. Questions and allowed claims

- **C1.** Inflation of reported results caused by (a) a random split and (b) a KG that contains facts dated after the
  evaluation time. Measured with three configurations on the same pool of interactions (section 6).
- **C2.** Whether T-KGAT improves over KGAT on the clean setup (section 7).
- Claims allowed: a difference is reported with its interval; "T-KGAT is better" only if it beats both KGAT and the
  permuted-timestamp control (section 7). If the KG part of C1 cannot exist (section 4), the report says so and C1 is the
  split effect only.
- The score of the original KGAT paper is a reference point, not evidence of inflation: different data, split and item set.
- **Scope** [FIXED]. Warm-start only (section 2, item 4), as the advisor said at the meeting of 05/12. Item cold-start is deferred and is not part of this protocol.

## 2. Data (steps A0, A1 and A3)

1. **Source** [FIXED]. Built directly from the raw LFM-1b interaction file (about 29 GB; the build machine has 16 GB of RAM,
   so the cut reads it in streaming chunks). Its path is in config or an environment variable, never in git. Cutting (A1) and
   processing (A3) are two separate scripts. Every intermediate file gets a SHA-256.
   Primary input archive: [data-last-fm.zip](https://drive.google.com/file/d/1uJv74KwX3e0w7azRlfW80kfwbHGt1ZXh/view)
   in the shared [data folder](https://drive.google.com/drive/folders/1NMkts7TVcFc9dDj1OsvsYXxK9Ms31Mfc).
   Raw interaction member verified inside the archive: `data-last-fm/lfm1b-tracks/lfm1b-tracks.inter`.
2. **Window** [OPEN]. The end date comes from step A0 (below) and the length N from step S (section 5). Dates from earlier
   notes are not used. The cut script (A1) takes the end date and the number of days from config; events are sorted by time
   first, then cut.
3. **Pair timestamp** [FIXED]. Earliest listen of the (user, item) pair inside the window. The window is scanned from the
   raw file, not from a cache that keeps the earliest listen over the whole history.
4. **No new items** [FIXED]. Validation and test keep only users and items seen in train. The dropped counts (cold-start)
   are reported, not hidden.
5. **Split** [PROPOSED]. Global, by time. `t1` and `t2` are the 0.8 and 0.9 quantiles of the pair timestamps inside the
   window. Train `< t1`, validation `[t1, t2)`, test `>= t2`.
6. **k-core** [OPEN]. Iterative, on train only. The value of k is decided at step A3 from data size and coverage only.
7. **Feedback** [PROPOSED]. Implicit; no user sampling.
8. **Small sets** [PROPOSED]. The 5-day and 7-day sets are the last 5 and 7 days before the chosen end date, cut from the
   same raw file by the same code, so they are nested in the main window and step S exercises the real pipeline.
9. **Leakage check** [PROPOSED]. A test suite runs on every built set: no test pair earlier than its split boundary, no user
   or item in validation or test that is absent from train, no duplicate pair, counts reproduce from the hashes.

### Step A0: look at the raw file before cutting (no model, no KG, no scores)

Run A0 on the local machine. Write statistics and provenance under `datasets/intermediate/a0/`; do not export an
interaction or user-item pair dataset. Implementation details are drafted in [a0-spec.md](docs/a0-spec.md).

One streaming pass over the raw interaction file. Output, written to files with a SHA-256:

- per day: number of listens, active users, distinct items, new (user, item) pairs;
- rows with a timestamp outside a plausible range (counted and reported, not hidden);
- per user: first and last timestamp, as a proxy for the collection period of that user;
- total rows and the hash of the raw file.

**Daily statistics** [PROPOSED; confirmed by the author on 2026-12-11]. Group days in UTC. A new (user, item) pair is
counted exactly once, on the UTC day of its minimum timestamp over the entire raw interaction file, regardless of input
row order. A pair heard on days 1, 2 and 3 is new only on day 1. This is an A0 statistic; section 2, item 3 still defines
the model dataset's pair timestamp as the earliest listen inside the selected window.

**Selection rule** [PROPOSED]. A0 produces the statistics above first. The range and the four thresholds below are [OPEN]: they are written
in section 9 in a commit of their own, after the A0 statistics exist and before the rule is applied. Reading raw
distributions cannot bias C1, because no KG and no model score is involved. A candidate is an end date (a whole day inside
the plausible timestamp range, [OPEN] in section 9) with a length N in {5, 7, 10, 14}. It is eligible only if all four hold:

1. density: every day in the window has at least the threshold share of the median daily listens;
2. no abrupt change: the largest day-to-day relative change in daily listens and in new pairs is under the threshold;
3. collection coverage: at least the threshold share of users have a collection period that covers the whole window;
4. size: the pairs inside the window reach the minimum needed to build train, validation and test.

The end date is the one for which the largest N is eligible; ties go to the higher collection coverage (criterion 3). N is
then chosen among the eligible lengths by section 5. Neither choice may use the KG, a model score or the size of the
inflation, because choosing the window by what it does to C1 would bias C1. The criteria are the properties a window needs for
a clean test (enough activity, no break, users observed throughout, enough pairs to split). They are not derived from LFM-1b
yet, so the thresholds are set only from the A0 distributions.

## 3. Knowledge graph (steps A2 and A3)

1. **Source** [CONFIRMED, 2026-12-13]. A Freebase RDF dump (snapshot recorded by file name and SHA-256) and a track-to-MID mapping
   (upstream file and SHA-256 recorded). Both are provenance items required before the first run.
   Primary mapping archive: [lastfm-links-recbole.zip](https://drive.google.com/file/d/1SqoD1_3VgqjrsOo4TJfoR_AeKe_jHl6x/view)
   in the same shared data folder; approximately 1.2 million linked `item_id`–`freebase_id` entries are author-reported
   (archive contents and count pending verification).
   Primary KG input: the Freebase RDF dump ([original Google documentation](https://developers.google.com/freebase/index)),
   obtained from the [Hugging Face community mirror](https://huggingface.co/datasets/alex999819/freebase).
   The mirror identifies `freebase-rdf-latest.gz` as snapshot `2015-08-09`; verify the file's SHA-256 against the mirror's
   `SHA256SUMS` and record the source revision before extraction.
   An [Internet Archive copy](https://archive.org/download/freebase-rdf-latest/freebase-rdf-latest.gz) is also available:
   its [item metadata](https://archive.org/metadata/freebase-rdf-latest) is dated `2015-04-16` and lists 31,305,093,084 bytes,
   unlike the Hugging Face file (32,191,685,487 bytes). It is not an interchangeable copy of the selected snapshot.
2. **Variants** [PROPOSED].
   - `KG_full`: all facts.
   - `KG_t1` and `KG_t2`: a dated fact later than the cut is removed; an undated fact is kept, because it cannot be placed
     in time. Limitation to publish: an undated fact may still encode the future.
   - `KG_pruned`: relations under a share threshold removed (thresholds tried in step E; section 5).
3. **Which KG is used** [PROPOSED]. Training and validation use `KG_t1`. Test (after the gate) uses `KG_t2`.
   Configuration P and Q of C1 use `KG_full` (section 6).
4. **Coverage** [FIXED]. Two rates, reported separately: items linked to a MID, and items that still have facts after
   filtering. No minimum is set; low coverage goes to the limitations and does not stop runs.
5. **Time check** [FIXED]. Asked by the advisor on 08/12. When the KG is built (A2), report per relation the number of
   triples, the share that has a date, and the form of the date (for example full date, year and month, year only,
   interval).

### A2 extraction and timestamp assignment [CONFIRMED, 2026-12-13]

Both authors approved these A2 decisions, as reported by the author on 2026-12-13. This sign-off is specific to A2;
it does not freeze this draft or open the model test gate. The implementation specification is [a2-spec.md](docs/a2-spec.md),
with the [Kaggle guide](docs/a2-kaggle-guide.md) and [source/schema audit](docs/a2-source-audit.md) providing technical details.

- Use the entire valid item-to-MID mapping, independently of A0/A1 interaction-window selection. Extract the nine
  original KGAT Last-FM relations and their two semantic hops in both directions, preserving RDF direction.
- Keep `common.topic.notable_types` facts, with `type_expansion: terminal`: do not discover other entities through a
  shared type node. An entity independently reached through another allowed path remains eligible for expansion.
- A schema-confirmed CVT relation is one semantic hop. Retain its full RDF description, incoming representation,
  roles, raw from/to values and supporting triples. Do not guess paths, predicates, roles or dates. Auxiliary
  predicates are evidence, not additional model relations. Complete time-evidence dependencies beyond graph boundaries.
- Prefer a date of the exact relation/event only when participants, role and date semantics are verified. Then use
  the following fixed fallback order. D(h) is `music.recording.date`; R(h) is the earliest release date among releases
  proven to contain the exact recording h. Direct membership and schema-confirmed release-track membership are
  evidence for R(h). Do not substitute an unrelated release or the date of an endpoint's birth/career start.

| Relation / rule family | Fallback after verified exact relation/event time |
| --- | --- |
| `common.topic.notable_types` / `notable_types_null` | Always NULL, including when other entity dates exist. |
| `music.recording.releases` / `recording_release` | `t -> music.release.release_date`, then NULL. |
| `music.recording.artist` / `recording_artist` | D(h), then R(h), then NULL. |
| `music.recording.engineer` / `recording_engineer` | D(h), then R(h), then NULL. |
| `music.recording.producer` / `recording_producer` | D(h), then R(h), then NULL. |
| `music.recording.canonical_version` / `canonical_relation_time_only` | NULL without time evidence for this exact relation; no endpoint-date proxy. |
| `music.recording.song` / `recording_song` | D(h), then R(h), then NULL. |
| `music.single.versions` / `version_relation_time_only` | NULL without time evidence for this exact relation; no endpoint-date proxy. |
| `music.recording.featured_artists` / `recording_featured_artist` | D(h), then R(h), then NULL. |

Use Unix seconds in UTC. Normalize year-only dates to year end and year-month dates to month end. Dates without a
clock use 23:59:59 UTC; complete dates, including January 1, are preserved. Treat a complete date as a year placeholder
only with source evidence. Preserve actual explicit datetime instants in UTC. Within one priority and meaning,
choose the earliest valid date; never minimize across different meanings or priority levels. Retain both interval
endpoints and use from only when it denotes the start of the exact relation/event, never to as a substitute.

Keep raw dates, datatype, precision, source property/entity and all assignment evidence, with timestamp, date_source,
date_semantics, rule_id and provenance. Sources distinguish `direct`, `semantic_inferred`, `entity_existence` and
`none`: D(h) and release-tail dates are semantic proxies; the first-release R(h) fallback is an entity-existence proxy.
These dates do not establish when knowledge first appeared in Freebase. Facts without applicable dates retain NULL.
Keep all such facts at A2, apply no temporal cutoff, and keep them downstream in KG_t1/KG_t2 as specified above.
Report per-relation counts and dated fractions, including source/precision breakdowns, invalid dates and unresolved
representations. Preserve sufficient evidence to recompute timestamps without another dump extraction.

The source audit verified named property ranges and actual release-track membership. `music.release_track` has no
positive mediator flag in that endpoint's response; it is not promoted to a CVT route. `music.track_contribution`
has a positive flag on schema MID `m.03zf72x`, linked by `type.object.id`; its contributor/role fields do not prove a
primary artist, producer or engineer relation, and its inspected schema provides no from/to date property.
Consequently no target/direct-date CVT route is enabled below. `cvt_routes: []` is an explicit absence of an enabled
verified route, not a claim that the dump contains no CVTs. Retain relevant CVT evidence; unresolved target CVTs
must be reported and block full-run completion. Any later route must pass the same schema/instance/semantic checks
and be recorded through protocol review; do not introduce guessed routes just to increase dated coverage.

The following block is the executable A2 configuration. `review_status: reviewed` records the authors' research
sign-off and the verified source identities; it does not assert that the whole dump was hashed in this local audit.
The expected compressed hash was cross-checked against pinned SHA256SUMS and LFS metadata. Every actual mounted or
downloaded source must still pass complete SHA-256 verification before any sample or resumed extraction. Checkpoints
reject incompatible source, protocol, rules, code or layout. Notebook execution remains sample-only by default;
full extraction requires a successful actual Kaggle benchmark and save/restore validation first.

```a2-settings
{
  "version": 1,
  "review_status": "reviewed",
  "sources": {
    "dump": {
      "url": "https://huggingface.co/datasets/alex999819/freebase/resolve/6e01f784a8255f14b264e0aec99320ad3a1dc97c/freebase-rdf-latest.gz",
      "revision": "6e01f784a8255f14b264e0aec99320ad3a1dc97c",
      "sha256": "b3d21c80dc512c8ed3c37279516340ef7a77027d593932c7c3fb22d40dfd47f4",
      "bytes": 32191685487,
      "snapshot": "2015-08-09"
    },
    "mapping": {
      "url": "https://drive.google.com/file/d/1SqoD1_3VgqjrsOo4TJfoR_AeKe_jHl6x/view",
      "revision": "sha256:d263440fd427618424d63b94a706d46f00f95e6b081a1b522fa7b51e5bbf7ef5",
      "sha256": "d263440fd427618424d63b94a706d46f00f95e6b081a1b522fa7b51e5bbf7ef5",
      "member": "lastfm-links-recbole/item_links.tsv",
      "member_sha256": "ec6783bfae5c17b1495fcd244eabc58cf69af2ac9067bbab352ef948bb46705f",
      "bytes": 9719930
    }
  },
  "rules": {
    "hops": 2,
    "direction": "both",
    "cvt_hop": "schema_semantic",
    "timezone": "UTC",
    "date_only": "end_of_day",
    "partial_dates": "period_end",
    "multiple_dates": "earliest_same_semantics",
    "entity_life_fallback": false,
    "recording_date": "music.recording.date",
    "release_date": "music.release.release_date",
    "timestamp_rules": {
      "common.topic.notable_types": "null",
      "music.recording.releases": "release_tail",
      "music.recording.artist": "recording_head",
      "music.recording.engineer": "recording_head",
      "music.recording.producer": "recording_head",
      "music.recording.canonical_version": "relation_only",
      "music.recording.song": "recording_head",
      "music.single.versions": "relation_only",
      "music.recording.featured_artists": "recording_head"
    },
    "type_expansion": "terminal",
    "cvt_routes": []
  }
}
```

## 4. Step G1: measurement without a model (no GPU)

Run on the built main data (the window chosen after step S) **before** any C1 run:

1. share of items linked to a MID, and entities per item (KG coverage);
2. graph size: nodes and edges of `KG_full`, `KG_t1`, and the pruned KG;
3. the time check of section 3, item 5, on the built data;
4. share of dated triples later than `t1` and later than `t2`, and the number of items with at least one such fact;
5. cold-start: users and items dropped from validation and test;
6. a hand-read sample of triples dated after the cut, per relation, to see whether the date is new information at that time
   or only an event/release proxy for fact validity (semantic check). A2 does not use birth/career-start dates. Sample size per relation is [OPEN] and written in section 9
   before G1 runs; sampling is random with a recorded seed, and the reader does not see model scores.

**Decision rule** [OPEN]. The threshold under which "facts after the cut" counts as approximately zero is written in section 9
before G1 is run. If the share is under it, the KG part of C1 is zero by construction, C1 reports the split effect only, and
the report says so plainly.

## 5. Steps S, E and P: small sets and tuning (validation only)

**S.** Build the 5-day and 7-day sets with the pipeline of section 2. Record RAM, build time and seconds per epoch for each
model. Seconds per epoch decide whether E, C1 and T fit the GPU quota. Quota as reported [unverified]: 90 GPU hours per week
in total over 3 accounts, reset weekly.

**Window length rule** [PROPOSED]. After S, choose the length N of the main window:

1. Check how seconds per epoch (from S) scale with the number of train pairs. If roughly linear, extrapolate to larger N; if
   not, say so and do not extrapolate.
2. E and P run on the small sets, so their hours come from S and do not depend on N. For each candidate N that A0 found
   eligible, estimate the hours of C1 and T plus a margin for reruns, using the largest epoch cap (200) as an upper bound;
   redo the estimate once when E fixes the cap. Add the cost of option 2 below if it is used.
3. Budget = weekly quota x weeks available x share of the quota allowed for runs (the last two are [OPEN], section 9).
4. N is the largest candidate whose estimate fits the budget. If even N = 5 does not fit, reduce the models first (section 6).
5. Floor: the main set must keep at least the minimum users and items after k-core (A3) and the minimum pairs (A0); the
   minima are [OPEN] (section 9). The floor uses A0 and A3 counts only, never G1, because G1 needs the KG. If it is hit,
   report it and do not shrink further. Few dated triples after the cut is a G1 result (section 4); it never changes N.

N is final and written in section 9 before the main set is built. All configurations use the same N.

**E: method experiments.** One seed, configuration D, one model each unless stated. Main score is validation Recall@20.
Tie rule [PROPOSED]: options within the noise band count as tied and the cheaper option wins. The noise band is the
standard deviation over 3 seeds of the reference option, measured once at the start of E.

| Experiment | Options | Selection rule |
|---|---|---|
| KG relation pruning | drop relations under 5% or 10% of triples; no pruning | best score; ties go to fewer relations |
| Epoch cap | 100, 150, 200 | smallest cap that reaches 98% of the best score of a 200-epoch run, evaluated every 5 epochs |
| Learning rate | constant vs decaying (cosine) | best score; ties go to constant |

Two comparisons are measured in E but select nothing:

- **With or without KG.** KGAT keeps its KG in every experiment, because C1 and C2 are about KGAT. KGAT without KG is a C1
  model (section 6); its score here is for reference.
- **Data size** (1/4, 1/2, full of the small set). It shows how the score scales with data; N comes only from the budget rule.

The options above are [PROPOSED]. Only the methods that win in E enter P.

**P: hyper-parameters.** The tuning configuration is D [PROPOSED]. `lr` and `l2` are chosen once on the validation score of
D, mean over the seeds of section 9, with the epoch cap from E checked again; they are then fixed for P, Q and D of C1 and for
T. Order: E (one seed, D) -> winners enter P -> P freezes `lr` and `l2` -> only then C1. Why D: one shared setting makes P, Q
and D comparable, so a gap between them cannot come from different tuning. Tuning on D favors D, which can only lower the
estimated gap to P, so it cannot exaggerate the inflation; the cost is in section 11, item 4. The grid is [OPEN] (section 9).

E and P run on the small sets, C1 and T on the main window. Whether `lr` and `l2` carry over to the main window is [OPEN],
decided with N before the main set is built:

- Option 1: use them as they are and publish the limit (section 11, item 5).
- Option 2: choose them again on D of the main window and report it as a separate step.

## 6. Step C1: three configurations

All three use the same pool of interactions: the main window of length N (section 5), not a small set. The random split
shuffles the pairs of that pool and keeps the same train, validation and test row counts as the temporal split, before
filtering.

| Config | Split | KG | Role |
|---|---|---|---|
| P (paper) | random | `KG_full` | what KGAT's protocol does |
| Q | temporal | `KG_full` | isolates the part due to a KG with future facts |
| D (thesis) | temporal | `KG_t1` (train, validation) | the correct protocol |

- **Models** [PROPOSED]: BPR-MF, KGAT without KG, KGAT. Priority is to run all three; both authors re-decide after step S,
  when the real seconds per epoch are known, and any reduction is written here before the tag.
- **Seeds** [OPEN]: 3 (section 9). Total 21 fits: BPR-MF in P and Q (6 fits), KGAT without KG in P and Q (6), KGAT in P, Q, D (9).
- **Sanity check** [PROPOSED]: BPR-MF and KGAT without KG ignore the KG, and the item set does not depend on the KG variant
  (section 3, item 4), so Q and D give them identical data and one fit serves both. Check that the interaction files of Q
  and D have the same hash; if not, there is a bug and nothing further is read. If step S shows BPR-MF is cheap, also fit
  BPR-MF 3 times at D and compare the scores with Q within seed noise; this is decided after S, before the tag.
- **Evaluation set** [PROPOSED]: the validation set of each configuration, which keeps the test closed. Measuring C1 on test
  would open it, so that belongs to gate R (section 8).
- **Metrics** [PROPOSED]: Recall@20 and NDCG@20, full ranking over all items not in the user's training history.
- **Decomposition**: total inflation = P − D; split part = P − Q; KG part = Q − D.
- **Uncertainty** [PROPOSED]: the evaluation sets of P and D differ, so users cannot be paired. Report (P − D) / D with a 95%
  bootstrap interval over users, and say plainly when the interval contains 0.

## 7. Step T: C2, T-KGAT

1. **Baseline.** T runs on the same main window as C1. KGAT in configuration D is reused from C1 (same code, data,
   hyper-parameters, seeds). It is not re-run. If T ever runs on a different set from C1, KGAT must be re-run on that set.
2. **Time term** [PROPOSED]. For an edge type, age is normalised to the train window of that type:
   `delta = clip((max_train - ts) / (max_train - min_train), 0, 1)`. The attention logit is reduced by `gamma_type * delta`
   before the per-head softmax. An undated fact has `delta = 0`. `time_on: both` (interaction edges and KG triples in one model).
   `gamma = 0` is KGAT.
3. **Grid** [PROPOSED]. `gamma` in {1, 3, 10}, with `gamma_ui = gamma_kg` during selection.
4. **Control and ablations.** The permuted-timestamp control is mandatory; the claim rule (item 6) needs it. The ablations
   `tkgat_both_noui` (no time on interaction edges) and `tkgat_both_nokg` (no time on KG edges) are [OPEN]: they run only if
   budget remains after C1 and the main T runs, decided with N.
5. **Statistics** [PROPOSED]. Wilcoxon signed-rank per user, paired, Holm correction over the comparisons, alpha 0.05.
   Seeds reported as mean ± sample standard deviation (ddof = 1). With 3 seeds a seed-level test cannot reach p < 0.05, so
   no significance is claimed at seed level.
6. **Claim rule** [PROPOSED]. T-KGAT beats KGAT only if it also beats the permutation control. Beating KGAT without
   beating the control means the gain does not come from time.
7. **Known limitation.** A2 uses the reviewed recording/release rules in section 3. These dates are proxies for fact
   validity, not observations of when a fact appeared in Freebase. No artist/producer/engineer birth or career-start
   fallback is used. Undated facts remain possible sources of future information.

## 8. Gate R: refit and test

Out of scope until both authors decide it in section 9. If opened: refit on train + validation for one epoch count per
model (the median over seeds of the best epoch of the selected configuration), the KG at `t2`, and score test **once** per
model. Normalisation windows are recomputed on train + validation at refit; the change in the meaning of `gamma` is stated in
the report. The test is opened by the joint sign-off of both authors.

## 9. Parameter table

| Parameter | Value or candidates | Status | Decided before | Basis |
|---|---|---|---|---|
| Window end date | from A0 by the rule in section 2 | OPEN | the rule is applied (after A0) | Data properties only; old dates had no basis. |
| A0 day timezone | UTC | PROPOSED | A0 | Convention; confirmed by the author on 2026-12-11. |
| A0 new-pair day | UTC day of the pair's minimum timestamp over the entire raw interaction file; count each pair once | PROPOSED | A0 | Meaning of first appearance; confirmed by the author on 2026-12-11. |
| A0 settings: plausible timestamp range, density, abrupt change, collection coverage, minimum size | OPEN | OPEN | the rule is applied (after A0) | None yet; set from the A0 distributions. |
| A2 source identity | Pinned dump revision/hash and mapping content revision in a2-settings, section 3 | CONFIRMED | A2 | Source audit and both authors' sign-off, 2026-12-13; verify actual bytes at runtime. |
| A2 graph scope | Entire mapping; nine relations; two semantic hops; both directions; terminal type traversal | CONFIRMED | A2 | Original KGAT scope and both authors' sign-off, 2026-12-13. |
| A2 timestamp rules | Per-relation table and UTC/raw-date/provenance rules in section 3 | CONFIRMED | A2 | Recording/release semantics; both authors' sign-off, 2026-12-13. |
| A2 CVT routes | Only verified schema/instance/semantic routes; no target/direct-date route currently enabled | CONFIRMED | A2 | Source audit; no invented participant/role/date paths. |
| Window length N | 5, 7, 10, 14; rule in section 5, among the lengths eligible at A0 | OPEN | main set is built | 5 and 7 are the small sets; none yet for 10 and 14. |
| Weeks available, share of quota for runs | OPEN | OPEN | N is chosen | None yet; the quota is unverified. |
| Floor: minimum users and items after k-core, minimum pairs | OPEN | OPEN | N is chosen | None yet; set from A0 and A3 counts. |
| Split quantiles | 0.8, 0.9 | PROPOSED | A3 | Convention (80/10/10); fixes row shares, not time spans. |
| k-core | OPEN, by data size only | OPEN | A3 | None yet. |
| G1 threshold for "approximately zero" | OPEN | OPEN | G1 | None yet. |
| G1 hand-read sample size per relation | OPEN | OPEN | G1 | None yet. |
| Small sets | last 5 and 7 days before the end date | PROPOSED | S | Nested in the main window; cheap sizes, no other basis. |
| Seeds | 3 | OPEN | E | Budget; 3 seeds cannot support a seed-level test. |
| Noise band | std over 3 seeds of the reference option | PROPOSED | E | Usual meaning of "within run-to-run noise". |
| Relation pruning | under 5%, under 10%, none | PROPOSED | E | None yet for the cut points. |
| Epoch cap | 100, 150, 200; 98% rule | PROPOSED | E | None yet; the 98% share is a guess. |
| Learning-rate schedule | constant, cosine | PROPOSED | E | Constant is the reference; cosine is the usual alternative. |
| Data fractions (select nothing) | 1/4, 1/2, full | PROPOSED | E | None yet. |
| Tuning configuration | D, one frozen setting for P, Q, D and T | PROPOSED | P | Comparability across configurations (section 5). |
| `lr`, `l2` grid | OPEN | OPEN | P | None yet. |
| `lr`, `l2` from a small set to the main window | option 1 (as is) or option 2 (choose again) | OPEN | main set is built | Section 5, P. |
| C1 pool | the main window of length N | PROPOSED | main set is built | Small sets serve S, E and P only. |
| C1 models | BPR-MF, KGAT without KG, KGAT (21 fits); may be reduced after S; 3 extra BPR-MF fits at D if S shows them cheap | PROPOSED | S | Priority is all three; real GPU hours decide. |
| C1 evaluation set | validation of each configuration | PROPOSED | C1 | Keeps the test closed. |
| Metrics and tests | Recall@20, NDCG@20; bootstrap 95%; Wilcoxon + Holm, alpha 0.05 | PROPOSED | C1 | Convention (the KGAT paper reports @20); standard tests. |
| `gamma` grid | 1, 3, 10 | PROPOSED | T | Log spacing; none yet beyond that. |
| Ablations `tkgat_both_noui`, `tkgat_both_nokg` | only if budget remains | OPEN | main set is built | Optional; the claim does not depend on them. |
| Refit and test in scope | OPEN | OPEN | decided by both authors | The test stays closed until both sign. |

## 10. Registry and provenance

- `results/registry.csv` is append-only. One row per fit: config hash, commit, seed, device, data hashes, epoch of best
  validation score, scores.
- The runner refuses to run on a dirty git tree or on a commit that differs from the frozen tag.
- Record the device. KGAT is not bit-reproducible on GPU, so small differences between two runs of the same seed are noise.
- The registry is written by the runner, never by hand.

## 11. Limits to publish whatever the results are

1. The authors saw the old validation scores before writing these rules, so pre-registration stops tuning after the fact
   and cannot erase that knowledge.
2. KGAT with KG inherits `lr` and `l2` chosen at P; its parameters are not tuned separately on the KG model.
3. The study covers the part of LFM-1b that has a Freebase link, users and items seen in train, and a short window (5 to 14
   days) whose end date is chosen at A0. Results speak for that subset and period, not for all of LFM-1b.
4. D is tuned and scored on the same validation set, so its score is optimistic; P and Q reuse D's settings and are not at their
   own optimum. Both effects tend to lower the estimated inflation.
5. With option 1 (section 5, P), `lr` and `l2` chosen on a small set were not checked on the main window.
6. Until gate R is opened every score is a validation score and carries selection optimism from E, P and the choice of `gamma`.

# protocol.md — DRAFT v0 (not frozen, no tag)

Question this file answers: what exactly do we run, in what order, with which parameters, and how do we read the result?

Every value or rule carries one label. A step that only describes what is done carries none.

- **[FIXED]** comes from the thesis notes or the advisor's remarks (15/11, 05/12, 08/12); changing it needs the advisor.
- **[PROPOSED]** a concrete value or rule suggested here; both authors confirm or change it before the tag.
- **[OPEN]** must be decided before the step named in section 9. It is never decided after seeing a score.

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
2. **Window** [OPEN]. The end date comes from step A0 (below; value in section 9) and the length N from step S (section 5). Dates from earlier
   notes are not used. The cut script (A1) takes the end date and the number of days from config; events are sorted by time
   first, then cut. [PROPOSED] A1 reads the raw file once and writes every candidate window (5, 7, 10 and 14 days) that
   ends on the same date, so a later change of N does not reread 29 GB. Each window is cut from the raw file and not
   derived from a longer one, because the earliest listen of a pair inside the last 5 days can differ from its earliest
   listen inside the last 14. Events outside the plausible timestamp range (section 9) are excluded, counted and reported.
   A1 does no k-core, split or cold-start filtering; that is A3.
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
   or item in validation or test that is absent from train, no duplicate pair, counts reproduce from the hashes. For the KG
   variant of each configuration (section 6): no dated fact later than its cut date, that is `t1` for the KG used in
   training and validation of D, and the window end for Q. `KG_full` (P) is exempt by definition.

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

**Selection rule** [PROPOSED]. A0 produces the statistics above first. The plausible timestamp range and the four thresholds
are in section 9 (agreed by both authors on 2026-12-19, provisional until `protocol-v1`), written there in a commit of their
own before the rule is applied. Reading raw distributions cannot bias C1, because no KG and no model score is involved. A
candidate is an end date (a whole UTC day inside the plausible range) with a length N in {5, 7, 10, 14}. It is eligible only
if all four hold:

1. density: every day in the window has at least the threshold share of the median daily listens of that window;
2. no abrupt change: for listens and for new pairs, `|x_d / x_(d-1) - 1|` between consecutive days of the window is at most
   the threshold;
3. collection coverage: at least the threshold share of all users have a first and a last timestamp that span the window
   (users with either one outside the plausible range do not count as covering it);
4. size: the sum of daily new pairs over the window, a lower bound on the distinct pairs inside it, is at least the threshold.

The end date is the one for which the largest N is eligible; ties go to the higher collection coverage (criterion 3). N is
then chosen among the eligible lengths by section 5. Neither choice may use the KG, a model score or the size of the
inflation, because choosing the window by what it does to C1 would bias C1. The criteria are the properties a window needs for
a clean test (enough activity, no break, users observed throughout, enough pairs to split); the thresholds are set from the A0
statistics only.

## 3. Knowledge graph (steps A2 and A3)

1. **Source** [PROPOSED]. A Freebase RDF dump (snapshot recorded by file name and SHA-256) and a track-to-MID mapping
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
   - `KG_end`: a dated fact later than the end of the window is removed; an undated fact is kept. It is the KG cut to the
     time span of the interactions, with no `t1` or `t2` split (the advisor's definition of Q, 19/12).
   - `KG_pruned`: relations under a share threshold removed (thresholds tried in step E; section 5).
3. **Which KG is used** [PROPOSED]. Training and validation use `KG_t1`. Test (after the gate) uses `KG_t2`.
   Configuration P of C1 uses `KG_full` and Q uses `KG_end` (section 6).
4. **Coverage** [FIXED]. Two rates, reported separately: items linked to a MID, and items that still have facts after
   filtering. No minimum is set; low coverage goes to the limitations and does not stop runs.
5. **Time check** [FIXED]. Asked by the advisor on 08/12. When the KG is built (A2), report per relation the number of
   triples, the share that has a date, and the form of the date (for example full date, year and month, year only,
   interval).

## 4. Step G1: measurement without a model (no GPU)

Run on the built main data (the window chosen after step S) **before** any C1 run:

1. share of items linked to a MID, and entities per item (KG coverage);
2. graph size: nodes and edges of `KG_full`, `KG_t1`, and the pruned KG;
3. the time check of section 3, item 5, on the built data;
4. share of dated triples later than `t1`, later than `t2` and later than the window end (the facts that Q removes from
   `KG_full`), and the number of items with at least one such fact;
5. cold-start: users and items dropped from validation and test;
6. a hand-read sample of triples dated after the cut, per relation, to see whether the date is new information at that time
   or only a release date or birth date (semantic check). Sample size per relation is [OPEN] and written in section 9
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
4. N is the largest candidate whose estimate fits the budget. If even N = 5 does not fit, reduce the models first (section 6;
   KGAT without KG is already out).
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

- **With or without KG.** KGAT keeps its KG in every experiment, because C1 and C2 are about KGAT. KGAT without KG is not
  run (section 6), so this comparison is not measured.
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
| Q | temporal | `KG_end` (facts dated after the window end removed; no `t1` or `t2`) | separates the split from the KG that has facts after `t1` |
| D (thesis) | temporal | `KG_t1` (train, validation) | the correct protocol |

- **Models** [PROPOSED]: BPR-MF and KGAT. The advisor suggested on 19/12 to drop KGAT without KG (and even BPR-MF) from
  C1; the authors drop KGAT without KG and keep BPR-MF. Both authors re-decide after step S, when the real seconds per epoch
  are known, and any further reduction is written here before the tag.
- **Seeds** [OPEN]: 3 (section 9). Total 15 fits: BPR-MF in P and Q (6 fits), KGAT in P, Q, D (9).
- **Sanity check** [PROPOSED]: BPR-MF ignores the KG, and the item set does not depend on the KG variant (section 3,
  item 4), so Q and D give it identical data and one fit serves both. Check that the interaction files of Q and D have the
  same hash; this is a data check and needs no model. If it fails, there is a bug and nothing further is read. If step S
  shows BPR-MF is cheap, also fit BPR-MF 3 times at D and compare the scores with Q within seed noise; this is decided after
  S, before the tag.
- **Evaluation set** [PROPOSED]: the validation set of each configuration, which keeps the test closed. Measuring C1 on test
  would open it, so that belongs to gate R (section 8).
- **Metrics** [PROPOSED]: Recall@20 and NDCG@20, full ranking over all items not in the user's training history.
- **Decomposition**: total inflation = P − D. For BPR-MF, which ignores the KG, P − Q is the split effect alone. For KGAT,
  P − Q is the split effect plus the removal of facts dated after the window end (the share measured in G1, section 4,
  item 4, bounds the second part), and Q − D is the effect of facts dated after `t1` and not after the window end. If the
  G1 share of facts after `t1` is under the threshold of section 4, Q − D is zero by construction.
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
7. **Known limitation.** For relations like track-to-artist the "date" is the artist's start of activity or birth date, not
   when the fact became true or recent.

## 8. Gate R: refit and test

Out of scope until both authors decide it in section 9. If opened: refit on train + validation for one epoch count per
model (the median over seeds of the best epoch of the selected configuration), the KG at `t2`, and score test **once** per
model. Normalisation windows are recomputed on train + validation at refit; the change in the meaning of `gamma` is stated in
the report. The test is opened by the joint sign-off of both authors.

## 9. Parameter table

| Parameter | Value or candidates | Status | Decided before | Basis |
|---|---|---|---|---|
| Window end date | 2012-05-31 (UTC, inclusive) | PROPOSED | the rule is applied (after A0) | Rule of section 2 with the settings below; 5, 7, 10 and 14 days are all eligible. Inputs: A0 `daily_stats.csv` (sha256 9e0388a6...) and `user_periods.csv` (sha256 cb1472da...). |
| A0 day timezone | UTC | PROPOSED | A0 | Convention; confirmed by the author on 2026-12-11. |
| A0 new-pair day | UTC day of the pair's minimum timestamp over the entire raw interaction file; count each pair once | PROPOSED | A0 | Meaning of first appearance; confirmed by the author on 2026-12-11. |
| A0 settings: plausible timestamp range, density, abrupt change, collection coverage, minimum size | 2005-02-14 to 2014-09-02 UTC; >= 0.80; <= 0.15; >= 0.80; >= 1,000,000 new pairs | PROPOSED | the rule is applied (after A0) | A0 statistics. Agreed by both authors on 2026-12-19. The resulting end date, and that a change threshold of 0.10 would move it, were known when agreed; no KG or model score was used. |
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
| C1 models | BPR-MF, KGAT (15 fits: BPR-MF 6, KGAT 9); may be reduced after S; 3 extra BPR-MF fits at D if S shows them cheap | PROPOSED | S | Advisor's suggestion of 19/12 to drop the no-KG model; real GPU hours decide. |
| Q KG variant | `KG_end`: facts dated after the window end removed, undated kept, no `t1` or `t2` | PROPOSED | C1 | Advisor's definition of Q, 19/12. |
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
7. Q cuts the KG at the window end, so for KGAT the difference P − Q mixes the split effect with the removal of facts dated
   after the window end. BPR-MF gives the split effect alone, but it is a different model.
8. KGAT without KG is not run, so the report does not measure how much the KG adds to KGAT's score. BPR-MF is the only
   model without a KG.

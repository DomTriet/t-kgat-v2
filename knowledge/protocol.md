# protocol.md — DRAFT v0 (not frozen, no tag)

Question this file answers: what exactly do we run, in what order, with which parameters, and how do we read the result?

Every item carries one label:

- **[FIXED]** comes from the thesis notes or the advisor's remarks of 15/11; changing it needs the advisor.
- **[PROPOSED]** a concrete value or rule suggested here; the authors confirm or change it in the review of this PR.
- **[OPEN]** must be decided before the step named in the table of section 9. It is never decided after seeing a score.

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
- **Scope** [FIXED]. Warm-start only: validation and test keep only users and items seen in train (section 2, item 4). Item cold-start is deferred and is not part of this protocol.

## 2. Data (steps A0, A1 and A3)

1. **Source** [FIXED]. Built directly from the raw LFM-1b interaction file. Its path is in config or an environment
   variable, never in git. The raw file is about 29 GB and the build machine has 16 GB of RAM, so the cut (A1) reads it in streaming chunks. Cutting (A1) and processing (A3) are two separate scripts. Every intermediate file gets a SHA-256.
2. **Window** [OPEN]. The end date and the length are not fixed in advance. The end date comes from step A0 (below); the
   length N comes from step S (section 5). Earlier notes used 2014-03-18 to 2014-04-01 with no recorded basis; those dates get
   no weight here. The cut script (A1) takes the end date and the number of days from config. Events are sorted by time first,
   then cut.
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
9. **Leakage check**. A test suite runs on every built set: no test pair earlier than its split boundary, no user or item
   in validation or test that is absent from train, no duplicate pair, counts reproduce from the hashes.

### Step A0: look at the raw file before cutting (no model, no KG, no scores)

One streaming pass over the raw interaction file. Output, written to files with a SHA-256:

- per day: number of listens, active users, distinct items, new (user, item) pairs;
- rows with a timestamp outside a plausible range (counted and reported, not hidden);
- per user: first and last timestamp, as a proxy for the collection period of that user;
- total rows and the hash of the raw file.

**Selection rule** [PROPOSED]. The thresholds are [OPEN] and are written in section 9 **before** A0 runs. A candidate is an
end date (a whole day) with a length N in {5, 7, 10, 14}. A candidate is eligible only if all four hold:

1. density: every day in the window has at least the threshold share of the median daily listens;
2. no abrupt change: the largest day-to-day relative change in daily listens and in new pairs is under the threshold;
3. collection coverage: at least the threshold share of users have a collection period that covers the whole window;
4. size: the pairs inside the window reach the minimum needed to build train, validation and test.

The end date is the one for which the largest N is eligible; ties go to the higher collection coverage (criterion 3). The
main length N is then chosen by the rule in section 5, among the eligible lengths. The rule must not use the KG, any model
score or the size of the inflation, because choosing the window by what it does to C1 would bias C1.

## 3. Knowledge graph (steps A2 and A3)

1. **Source** [PROPOSED]. A Freebase RDF dump (snapshot recorded by file name and SHA-256) and a track-to-MID mapping
   (upstream file and SHA-256 recorded). Both are provenance items required before the first run.
2. **Variants** [PROPOSED].
   - `KG_full`: all facts.
   - `KG_t1` and `KG_t2`: a dated fact later than the cut is removed; an undated fact is kept, because it cannot be placed
     in time. Limitation to publish: an undated fact may still encode the future.
   - `KG_pruned`: relations under a share threshold removed (thresholds tried in step E; section 5).
3. **Which KG is used** [PROPOSED]. Training and validation use `KG_t1`. Test (after the gate) uses `KG_t2`.
   Configuration P and Q of C1 use `KG_full` (section 6).
4. **Coverage** [FIXED]. Two rates, reported separately: items linked to a MID, and items that still have facts after
   filtering. No minimum is set; low coverage goes to the limitations and does not stop runs.

## 4. Step G1: measurement without a model (no GPU)

Run on the built main data (the window chosen after step S) **before** any C1 run:

1. share of items linked to a MID, and entities per item (KG coverage);
2. graph size: nodes and edges of `KG_full`, `KG_t1`, and the pruned KG;
3. share of dated triples, per relation;
4. share of dated triples later than `t1` and later than `t2`, and the number of items with at least one such fact;
5. cold-start: users and items dropped from validation and test;
6. a hand-read sample of triples dated after the cut, per relation, to see whether the date is new information at that time
   or only a release date or birth date (semantic check).

**Decision rule** [OPEN]. The threshold under which "facts after the cut" counts as approximately zero is written in section 9
before G1 is run. If the share is under it, the KG part of C1 is zero by construction, C1 reports the split effect only, and
the report says so plainly.

## 5. Steps S, E and P: small sets and tuning (validation only)

**S.** Build the 5-day and 7-day sets with the pipeline of section 2. Record RAM, build time and seconds per epoch for each
model. Seconds per epoch decide whether E, C1 and T fit the GPU quota. Quota as reported by the authors [unverified]: 90 GPU
hours per week in total (Phôn 60 h on 2 accounts, Triết 30 h on 1 account), reset weekly.

**Window length rule** [PROPOSED]. After S, choose the length N of the main window:

1. From S, take the seconds per epoch of each model on the 5-day and 7-day sets and check how they scale with the number of
   train pairs (ratio of times against ratio of pairs). If the scaling is roughly linear, extrapolate to larger N; if not,
   say so and do not extrapolate.
2. For each candidate N in {5, 7, 10, 14} that A0 found eligible for the chosen end date, estimate the GPU hours of all remaining runs (E, P, C1, T) with the epoch cap from
   E, plus a margin for reruns.
3. Budget = weekly quota x weeks available x share of the quota allowed for runs. Weeks available and the share are [OPEN]
   and are written in section 9 before N is chosen.
4. N is the largest candidate whose estimate fits the budget. If even N = 5 does not fit, reduce the models first (section 6).
5. Floor: N must leave enough users and items after k-core and enough dated triples after the cut (G1). If the floor is hit,
   report it; do not shrink further.

N is written in section 9 before the main set is built. All configurations use the same N.

**E: method experiments.** One seed, configuration D, one model each unless stated. Main score is validation Recall@20.
Tie rule [PROPOSED]: options within the noise band count as tied and the cheaper option wins. The noise band is the
standard deviation over 3 seeds of the reference option, measured once at the start of E.

| Experiment | Options | Selection rule |
|---|---|---|
| KG relation pruning | drop relations under 5% or 10% of triples; no pruning | best score; ties go to fewer relations |
| With or without KG | KGAT vs KGAT without KG | best score; ties go to no KG |
| Epoch cap | 100, 150, 200 | smallest epoch reaching 98% of the best score of a 200-epoch run, evaluated every 5 epochs |
| Learning rate | constant vs decaying (cosine) | best score; ties go to constant |
| Data size | 1/4, 1/2, full of the small set | smallest fraction within the noise band of full |

The thresholds and options above are [PROPOSED]. Only the methods that win in E enter P.

**P: hyper-parameters.** [FIXED] Tuning configuration is D. `lr` and `l2` chosen once on the validation score of configuration D, mean over seeds, with the epoch
cap from E checked again. The values are then fixed for P, Q and D of C1 and for T. Order: E (one seed, D) -> winners enter P -> P freezes `lr` and `l2` -> only then C1. This is conservative for the inflation
estimate: tuning on D can only favor D, so it cannot exaggerate the gap to P. The grid is [OPEN] and written in section 9 before P runs. If the study moves
to a longer window than the one used in E and P, `lr` and `l2` are chosen again and reported as a separate step.

## 6. Step C1: three configurations

All three use the same pool of interactions (the small set). The random split shuffles the pairs of that pool and keeps
the same train, validation and test row counts as the temporal split, before filtering.

| Config | Split | KG | Role |
|---|---|---|---|
| P (paper) | random | `KG_full` | what KGAT's protocol does |
| Q | temporal | `KG_full` | isolates the part due to a KG with future facts |
| D (thesis) | temporal | `KG_t1` (train, validation) | the correct protocol |

- Models: BPR-MF (no KG, so Q and D must agree within seed noise; if not, there is a bug and nothing further is read),
  KGAT without KG, KGAT. [PROPOSED] Priority is to run all three. Both authors re-decide after step S, when the real
  seconds per epoch are known; any reduction is written here before the protocol is tagged.
- Seeds: 3, listed in section 9 [OPEN]. Total 21 fits: BPR-MF in P and Q (6 fits), KGAT without KG in P and Q (6), KGAT in
  P, Q, D (9). Q and D share a split, so BPR-MF and KGAT without KG need no separate D fit.
- Evaluation set [PROPOSED]: the **validation** set of each configuration, which keeps the test closed. Measuring C1 on test
  would open the test, so it belongs to gate R (section 8) and needs the joint sign-off.
- Metrics: Recall@20 and NDCG@20, full ranking over all items not in the user's training history.
- Decomposition: total inflation = P − D; split part = P − Q; KG part = Q − D.
- Uncertainty: the evaluation sets of P and D differ, so users cannot be paired. Report (P − D) / D with a 95% bootstrap
  interval over users, and say plainly when the interval contains 0.

## 7. Step T: C2, T-KGAT

1. **Baseline.** KGAT in configuration D is reused from C1 (same code, data, hyper-parameters, seeds). It is not re-run.
   Only when the study moves to a longer window must KGAT be re-run there.
2. **Time term** [PROPOSED]. For an edge type, age is normalised to the train window of that type:
   `delta = clip((max_train - ts) / (max_train - min_train), 0, 1)`. The attention logit is reduced by `gamma_type * delta`
   before the per-head softmax. An undated fact has `delta = 0`. `time_on: both` (interaction edges and KG triples in one model).
   `gamma = 0` is KGAT.
3. **Grid** [PROPOSED]. `gamma` in {1, 3, 10}, with `gamma_ui = gamma_kg` during selection.
4. **Control and ablations.** Permuted-timestamp control; `tkgat_both_noui` (no time on interaction edges);
   `tkgat_both_nokg` (no time on KG edges).
5. **Statistics.** Wilcoxon signed-rank per user, paired, Holm correction over the comparisons, alpha 0.05. Seeds reported as
   mean ± sample standard deviation (ddof = 1). With 3 seeds a seed-level test cannot reach p < 0.05, so no significance is
   claimed at seed level.
6. **Claim rule.** T-KGAT beats KGAT only if it also beats the permutation control. Beating KGAT without beating the control
   means the gain does not come from time.
7. **Known limitation.** For relations like track-to-artist the "date" is the artist's start of activity or birth date, not
   when the fact became true or recent.

## 8. Gate R: refit and test

Out of scope until both authors decide it in section 9. If opened: refit on train + validation for one epoch count per
model (the median over seeds of the best epoch of the selected configuration), the KG at `t2`, and score test **once** per
model. Normalisation windows are recomputed on train + validation at refit; the change in the meaning of `gamma` is stated in
the report. The test is opened by the joint sign-off of both authors.

## 9. Parameter table

| Parameter | Value or candidates | Status | Decided before |
|---|---|---|---|
| Window end date | chosen at A0 by the selection rule in section 2 | OPEN | A0 |
| Window length N | candidates 5, 7, 10, 14; chosen after S by the rule in section 5, among the lengths eligible at A0 | OPEN | S |
| A0 thresholds: density, abrupt change, collection coverage, minimum size | OPEN | OPEN | A0 |
| Window rule inputs: weeks available, share of quota for runs | OPEN | OPEN | S |
| Split quantiles | 0.8, 0.9 | PROPOSED | A3 |
| k-core | OPEN, candidates by data size only | OPEN | A3 |
| G1 threshold for "approximately zero" | OPEN | OPEN | G1 |
| Small sets | last 5 and last 7 days before the end date | PROPOSED | S |
| Noise band | std over 3 seeds of the reference option | PROPOSED | E |
| Relation pruning | under 5%, under 10%, none | PROPOSED | E |
| Epoch cap | 100, 150, 200; 98% rule | PROPOSED | E |
| Learning-rate schedule | constant, cosine | PROPOSED | E |
| Data fractions | 1/4, 1/2, full | PROPOSED | E |
| Tuning configuration | D, one frozen setting shared by P, Q, D and T | FIXED | P |
| C1 models | BPR-MF, KGAT without KG, KGAT (21 fits); may be reduced after S | PROPOSED | S |
| `lr`, `l2` grid | OPEN | OPEN | P |
| Seeds (3) | OPEN | OPEN | C1 |
| C1 evaluation set | validation of each configuration | PROPOSED | C1 |
| `gamma` grid | 1, 3, 10 | PROPOSED | T |
| Refit and test in scope | OPEN | OPEN | decided by both authors |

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
3. The study covers the part of LFM-1b that has a Freebase link, and validation and test keep only users and items seen in
   train; results speak for this subset, not for all of LFM-1b.

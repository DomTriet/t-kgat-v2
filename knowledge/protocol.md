# protocol.md — DRAFT v0 (not frozen, no tag)

Question this file answers: what exactly do we run, in what order, with which parameters, and how do we read the result?

Every item carries one label:

- **[FIXED]** comes from the thesis notes or the advisor's remarks of 15/11; changing it needs the advisor.
- **[PROPOSED]** a concrete value or rule suggested here; the authors confirm or change it in the review of this PR.
- **[OPEN]** must be decided before the step named in the table of section 9. It is never decided after seeing a score.

Every value in section 9 also has a **Basis**: the reason for the value. "Convention" means taken from common practice or from
the KGAT paper, not tested here. "None yet" means a guess that nobody has defended; the review of this PR must either supply
a basis or accept it as a convention, and say so in a comment.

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

**Selection rule** [PROPOSED]. The thresholds are [OPEN]. A0 produces the statistics above first; the thresholds are then
written in section 9 in a commit of their own, **before** the rule is applied to pick the window. Reading raw
distributions cannot bias C1, because no KG and no model score is involved at that point. A candidate is an
end date (a whole day inside the plausible range found by A0, after the rows with bad timestamps are set aside) with a
length N in {5, 7, 10, 14}. A candidate is eligible only if all four hold:

1. density: every day in the window has at least the threshold share of the median daily listens;
2. no abrupt change: the largest day-to-day relative change in daily listens and in new pairs is under the threshold;
3. collection coverage: at least the threshold share of users have a collection period that covers the whole window;
4. size: the pairs inside the window reach the minimum needed to build train, validation and test.

The end date is the one for which the largest N is eligible; ties go to the higher collection coverage (criterion 3). The
main length N is then chosen by the rule in section 5, among the eligible lengths. The rule must not use the KG, any model
score or the size of the inflation, because choosing the window by what it does to C1 would bias C1. The same ban holds
for the floor in section 5: it uses counts from A0 and A3 only, never G1.

The four criteria are [PROPOSED] because they are the properties a window needs for a clean test of C1 (enough activity,
no break in the data, users observed for the whole window, enough pairs to split). They are not derived from LFM-1b yet;
the thresholds can be defended only after A0 shows the real distributions, which is why they are fixed between A0 and the
application of the rule.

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
   or only a release date or birth date (semantic check). Sample size per relation is [OPEN] and written in section 9
   before G1 runs; sampling is random with a recorded seed, and the reader does not see model scores.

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
2. Split the cost by where each step runs. E and P run on the small sets, so their hours are measured in S and do not depend
   on N. C1 and T run on the main window, so for each candidate N in {5, 7, 10, 14} that A0 found eligible for the chosen end
   date, estimate their hours plus a margin for reruns. E has not run yet at this point, so use the largest epoch cap (200) as an
   upper bound; the estimate is redone once when E fixes the cap, and N is final before the main set is built. If lr and l2
   are chosen again on the main window (section 5, P), add that cost too.
3. Budget = weekly quota x weeks available x share of the quota allowed for runs. Weeks available and the share are [OPEN]
   and are written in section 9 before N is chosen.
4. N is the largest candidate whose estimate fits the budget. If even N = 5 does not fit, reduce the models first (section 6).
5. Floor: the main set built with N must keep at least the minimum users and items after k-core (A3) and at least the
   minimum pairs (A0, criterion 4); the minima are [OPEN] and written in section 9. The floor uses counts from A0 and A3
   only. It does not use G1, because G1 needs the KG and the window rule must not look at the KG. If the floor is hit, report
   it and do not shrink further. A small number of dated triples after the cut is a G1 result (section 4), reported there; it
   never changes N.

N is written in section 9 before the main set is built. All configurations use the same N.

**E: method experiments.** One seed, configuration D, one model each unless stated. Main score is validation Recall@20.
Tie rule [PROPOSED]: options within the noise band count as tied and the cheaper option wins. The noise band is the
standard deviation over 3 seeds of the reference option, measured once at the start of E.

| Experiment | Options | Selection rule |
|---|---|---|
| KG relation pruning | drop relations under 5% or 10% of triples; no pruning | best score; ties go to fewer relations |
| Epoch cap | 100, 150, 200 | smallest epoch reaching 98% of the best score of a 200-epoch run, evaluated every 5 epochs |
| Learning rate | constant vs decaying (cosine) | best score; ties go to constant |

Two comparisons are measured in E but select nothing:

- **With or without KG.** The object of C1 and C2 is KGAT, a model that uses the KG, so KGAT keeps its KG in every
  experiment. KGAT without KG is also a model of C1 (section 6); its score here is a sensitivity check and cannot remove the KG.
- **Data size** (1/4, 1/2, full of the small set). It shows how the validation score scales with data. It does not choose
  N; N comes only from the budget rule above.

The thresholds and options above are [PROPOSED]. Only the methods that win in E enter P.

**P: hyper-parameters.** [PROPOSED] Tuning configuration is D (decided by Triết in discussion; Phôn confirms or changes it in
the review of this PR). `lr` and `l2` are chosen once on the validation score of configuration D, mean over seeds, with the
epoch cap from E checked again. The values are then fixed for P, Q and D of C1 and for T. Order: E (one seed, D) -> winners
enter P -> P freezes `lr` and `l2` -> only then C1. Why D: the tuning is controlled, one setting shared by all three
configurations, so a difference between P, Q and D cannot come from different tuning. Tuning on D favors D, which can only
lower the estimated gap to P, so it cannot exaggerate the inflation. The cost is that D's validation score is
optimistic, because D is both tuned and scored on the same validation set (listed in section 11).

E and P run on the small sets (section 2, item 8), C1 and T on the main window. Whether `lr` and `l2` chosen on a small set
carry over to the main window is [OPEN] and is decided together with N, before the main set is built:

- Option 1: use the values as they are and publish the limit (section 11).
- Option 2: choose them again on D of the main window and report it as a separate step. This costs GPU hours, which step 2 of
  the window length rule counts.

The grid is [OPEN] and written in section 9 before P runs.

## 6. Step C1: three configurations

All three use the same pool of interactions: the main window of length N chosen in section 5 (not a small set; the small
sets serve S, E and P). The random split shuffles the pairs of that pool and keeps the same train, validation and test row
counts as the temporal split, before filtering.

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

1. **Baseline.** T runs on the same main window as C1. KGAT in configuration D is reused from C1 (same code, data,
   hyper-parameters, seeds). It is not re-run. If T ever runs on a different set from C1, KGAT must be re-run on that set.
2. **Time term** [PROPOSED]. For an edge type, age is normalised to the train window of that type:
   `delta = clip((max_train - ts) / (max_train - min_train), 0, 1)`. The attention logit is reduced by `gamma_type * delta`
   before the per-head softmax. An undated fact has `delta = 0`. `time_on: both` (interaction edges and KG triples in one model).
   `gamma = 0` is KGAT.
3. **Grid** [PROPOSED]. `gamma` in {1, 3, 10}, with `gamma_ui = gamma_kg` during selection.
4. **Control and ablations.** The permuted-timestamp control is mandatory, because the claim rule (item 6) depends on it.
   The ablations `tkgat_both_noui` (no time on interaction edges) and `tkgat_both_nokg` (no time on KG edges) are [OPEN]:
   they run only if the budget left after C1 and the main T runs allows it, and the decision is written in section 9 at
   the same time as N.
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

| Parameter | Value or candidates | Status | Decided before | Basis |
|---|---|---|---|---|
| Window end date | chosen at A0 by the selection rule in section 2 | OPEN | A0, when the rule is applied | The rule uses properties of the data only; the old dates have no recorded basis. |
| A0 thresholds: density, abrupt change, collection coverage, minimum size | OPEN | OPEN | A0, after its statistics and before the rule is applied | None yet. Set from the A0 distributions, with no KG and no score. |
| Window length N | candidates 5, 7, 10, 14; chosen after S by the rule in section 5, among the lengths eligible at A0 | OPEN | main set is built (first estimate after S, redone once after E) | 5 and 7 are the small sets. None yet for 10 and 14; the choice among them is by the budget rule. |
| Window rule inputs: weeks available, share of quota for runs | OPEN | OPEN | S | None yet. The quota itself is reported by the authors and not verified. |
| Floor: minimum users and items after k-core, minimum pairs | OPEN | OPEN | S, before N is chosen | None yet. Needed so that train, validation and test are not trivial; set from A0 and A3 counts. |
| Split quantiles | 0.8, 0.9 | PROPOSED | A3 | Convention (80/10/10). Not tested here; it fixes row shares, not time spans. |
| k-core | OPEN, candidates by data size only | OPEN | A3 | None yet. |
| G1 threshold for "approximately zero" | OPEN | OPEN | G1 | None yet. |
| G1 hand-read sample size per relation | OPEN | OPEN | G1 | None yet. |
| Small sets | last 5 and last 7 days before the end date | PROPOSED | S | Nested in the main window so S exercises the real pipeline. Sizes chosen to be cheap, with no other basis. |
| Noise band | std over 3 seeds of the reference option | PROPOSED | E | Usual way to say "within run-to-run noise". 3 seeds is what the budget allows. |
| Relation pruning | under 5%, under 10%, none | PROPOSED | E | None yet for the two cut points; E tests them. |
| Epoch cap | 100, 150, 200; 98% rule | PROPOSED | E | None yet. The 98% share is a guess made before E. |
| Learning-rate schedule | constant, cosine | PROPOSED | E | Constant is the reference; cosine is the usual alternative. Nothing more yet. |
| Data fractions (sensitivity only) | 1/4, 1/2, full | PROPOSED | E | None yet. Selects nothing. |
| Tuning configuration | D, one frozen setting shared by P, Q, D and T | PROPOSED | P | One shared setting makes the three configurations comparable; D favors D, which can only lower the gap (section 5). |
| `lr`, `l2` carried from a small set to the main window | option 1 (as is) or option 2 (choose again) | OPEN | main set is built, with N | Section 5, P. Option 1 is cheaper and its limit is published; option 2 costs GPU hours. |
| `lr`, `l2` grid | OPEN | OPEN | P | None yet. |
| C1 pool | the main window of length N | PROPOSED | S | The small sets serve S, E and P only. |
| C1 models | BPR-MF, KGAT without KG, KGAT (21 fits); may be reduced after S | PROPOSED | S | Priority is all three; the real GPU hours decide. |
| Seeds (3) | OPEN | OPEN | C1 | Budget. With 3 seeds no seed-level significance can be claimed. |
| C1 evaluation set | validation of each configuration | PROPOSED | C1 | Keeps the test closed. |
| `gamma` grid | 1, 3, 10 | PROPOSED | T | Log spacing around 1. None yet beyond that. |
| Permuted-timestamp control | mandatory | PROPOSED | T | The claim rule in section 7 needs it. |
| Ablations `tkgat_both_noui`, `tkgat_both_nokg` | run only if budget remains | OPEN | main set is built, with N | Optional; the claim does not depend on them. |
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
3. The study covers the part of LFM-1b that has a Freebase link, and validation and test keep only users and items seen in
   train; results speak for this subset, not for all of LFM-1b.
4. Configuration D is tuned and scored on the same validation set, so its validation score is optimistic. P and Q reuse
   the settings tuned on D, so they are not at their own optimum. Both effects tend to lower the estimated inflation and do not raise it.
5. `lr` and `l2` are chosen on a small set (or re-chosen on the main window, section 5, option 2). With option 1 the values
   were not checked on the main window; that transfer is not verified.
6. Until gate R is opened every reported score is a validation score and carries selection optimism from E, P and the choice
   of `gamma`. No test number exists before the gate.
7. The main window is short (5 to 14 days) and its end date is chosen by data properties at A0. Results speak for that
   window, not for LFM-1b as a whole or for other periods.
8. Several rules are [PROPOSED] with "None yet" as basis in section 9 (thresholds, grids, the 98% share). They were fixed
   before the runs they govern, but they were not derived from this data.

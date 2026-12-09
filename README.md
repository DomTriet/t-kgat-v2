# t-kgat-v2

Thesis code for **T-KGAT** (KGAT with a time penalty on attention) on LFM-1b / Last.fm, rebuilt from scratch.
Nothing here is copied from the earlier repository: code, data and numbers are all regenerated.

## What this repo answers

- **C1.** How much do results inflate when the split is random and the knowledge graph contains facts from after the
  test time, compared with a temporal split and a KG cut at the split time?
- **C2.** Does adding time to the model (T-KGAT) beat KGAT and a permuted-timestamp control on the clean setup?
  A negative result is a valid result.

## Layout

```
README.md
AGENTS.md
knowledge/        research context and protocol
  protocol.md     single source of truth (planned)
  notes.md        one line per change after a protocol tag
source/
  data/           extraction, analysis, splitting, preprocessing scripts
  models/         BPR-MF, KGAT, T-KGAT
  components/     shared loaders, training, evaluation, metrics, utilities
  experiments/    preliminary, contribution_1, contribution_2
  configs/        settings derived from protocol.md
  tests/          validation of code and research invariants
datasets/         ignored: raw/, intermediate/, processed/
results/
  registry.csv    append-only, one row per fit (created by the first runner PR)
```

Dataset generation scripts live in `source/data/`. Put local input files in `datasets/raw/`, intermediate data in `datasets/intermediate/`, and model-ready datasets in `datasets/processed/`. These local directories are ignored by Git and will be created by the data pipeline as needed. Paths and IDs come from config or environment variables.

Training and evaluation components should be shared across models where feasible.

## Rules

1. `knowledge/protocol.md` is committed and tagged (`protocol-vN`) **before** anyone looks at a new validation score.
2. After a tag, every change is one line in `knowledge/notes.md` (date, what changed, why). No decision records.
3. The writer of a change is not its reviewer; one topic per PR.
4. The test set stays closed until the refit-and-test gate in the protocol is signed by both authors.

## Status

Scaffold only. The protocol is a draft under review; no tag yet. Dataset and model implementations are intentionally deferred.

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
knowledge/        what to read and what to prompt with
  protocol.md     the single source of truth for every parameter and rule
  notes.md        one line per change after a protocol tag
source/           everything that runs (added by the first code PR)
  data/ kg/ models/ train/ eval/ tests/
configs/          read from protocol.md; a test compares them
results/
  registry.csv    append-only, one row per fit (created by the first runner PR)
```

Data and large outputs live outside git. Paths and IDs come from config or environment variables.

## Rules

1. `knowledge/protocol.md` is committed and tagged (`protocol-vN`) **before** anyone looks at a new validation score.
2. After a tag, every change is one line in `knowledge/notes.md` (date, what changed, why). No decision records.
3. The writer of a change is not its reviewer; one topic per PR.
4. The test set stays closed until the refit-and-test gate in the protocol is signed by both authors.

## Status

Pre-code. The protocol is a draft under review; no tag yet.

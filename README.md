# t-kgat-v2

Thesis research on **Temporal Knowledge Graph Attention Networks (T-KGAT)** using the LFM-1b / Last.fm dataset, rebuilt from scratch.

## Research Objectives

### Contribution 1 – Performance Inflation

Quantify performance inflation caused by temporal data leakage and evaluate the effects of interaction splitting and KG availability using the same baseline model.

Experimental settings:

| Setting | Interaction | Knowledge Graph |
| ------- | ----------- | --------------- |
| A       | Random      | Full KG         |
| B       | Temporal    | Full KG         |
| C       | Temporal    | Temporal KG     |

Experiments cover both warm-start and item cold-start scenarios.

### Contribution 2 – Performance Improvement

Develop T-KGAT by incorporating temporal information into the attention mechanism.

Evaluate T-KGAT against KGAT and a permuted-timestamp control under the same temporal evaluation protocol. A negative result is a valid research outcome.

## Repository Structure

```text
t-kgat-v2/
├── source/
│   ├── data/
│   │   ├── extraction/
│   │   ├── analysis/
│   │   ├── splitting/
│   │   └── preprocessing/
│   ├── models/
│   ├── components/
│   ├── experiments/
│   ├── configs/
│   └── tests/
├── datasets/
│   ├── raw/
│   ├── intermediate/
│   └── processed/
├── knowledge/
│   ├── docs/
│   ├── meetings/
│   ├── README.md
│   ├── protocol.md
│   └── notes.md
├── results/
│   └── registry.csv
├── AGENTS.md
├── README.md
└── .gitignore
```

## Dataset Management

Dataset generation scripts are located in `source/data/`.

- `datasets/raw/`: Original data sources.
- `datasets/intermediate/`: Intermediate data generated during processing.
- `datasets/processed/`: Model-ready datasets.

Dataset contents and large training artifacts are excluded from version control.

Data extraction, splitting and preprocessing are implemented as separate steps. Dataset paths and experimental parameters are managed through configuration files or environment variables.

## Research Workflow

1. Dataset extraction and analysis.
2. Data splitting and preprocessing.
3. Preliminary experiments on smaller datasets.
4. Baseline experiments and performance inflation analysis.
5. T-KGAT development and evaluation.
6. Hyperparameter selection, optional refit and final testing.

Training and evaluation components should be shared across models where feasible.

## Research Rules

1. `knowledge/protocol.md` is the single source of truth for experimental rules and parameters.
2. The protocol must be committed and tagged (`protocol-vN`) before inspecting new validation scores.
3. Changes after a protocol tag must be recorded in `knowledge/notes.md` with their date and rationale.
4. The writer of a change is not its reviewer. Each PR should focus on one topic.
5. The test set remains closed until the refit-and-test gate is approved by both authors.
6. Experimental comparisons must follow consistent evaluation protocols.

## Current Status

- [x] Repository scaffold
- [ ] Dataset preparation
- [ ] Data splitting protocol
- [ ] Preliminary experiments
- [ ] Contribution 1
- [ ] Contribution 2
- [ ] Final evaluation

Dataset and model implementations are intentionally deferred until their respective development stages.

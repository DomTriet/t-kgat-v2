# A2: Kaggle Benchmark and Session Continuation

Research settings are approved in [protocol.md, section 3](../protocol.md#3-knowledge-graph-steps-a2-and-a3).
Use the single repository notebook, `source/data/extraction/a2_kaggle.ipynb`. Do not copy the extraction implementation
into cells or edit the protocol on Kaggle. A2 remains independent of the interaction window.

## 1. Prepare the Small Code Input

After checking out the PR #7 commit, use the existing Anaconda environment in PowerShell:

```powershell
conda activate python
python -m pip install -r source/data/extraction/requirements-a2.txt
python source/data/extraction/a2_extract.py --package-code datasets/intermediate/a2/a2-code.zip
```

The ZIP is small and contains modules, the notebook, protocol and `code_revision.json`; it contains no raw data.
Create a private Kaggle Dataset from this **code ZIP** and attach that version to the notebook. Kaggle normally
extracts uploaded ZIPs. Inspect the Input tree: it must expose `source/data/extraction/a2_extract.py`,
`knowledge/protocol.md` and `code_revision.json` under one common root. The ZIP also includes the A2 guides/audit.
Set `CODE_ROOT` to that root if auto-detection
is ambiguous. Import the repository `.ipynb` into Kaggle and select CPU. Enable Internet if pip/downloads are needed.

The [Kaggle Dataset documentation](https://www.kaggle.com/docs/datasets) describes archive extraction and Remote
Files imports. The [Notebook documentation](https://www.kaggle.com/docs/notebooks) describes versioned Inputs and
saved Outputs. Actual account storage/attachment limits still need measurement.

## 2. Choose How to Supply the Original Raw Bytes

**Option A — preserved raw Input:** create a private, versioned Dataset via Remote Files using the pinned dump URL
from `a2-settings` and the public mapping download endpoint. This is cloud-to-cloud; no local raw download/upload is
required. Inspect the resulting Input carefully. It must still contain the original `freebase-rdf-latest.gz` and
`lastfm-links-recbole.zip`, not only unpacked RDF/TSV files. Set `RAW_SOURCE_MODE='input'`, then configure `DUMP_PATH`
and `MAPPING_PATH` if automatic filename discovery is ambiguous. Record the Kaggle Dataset version.

**Option B — scratch download:** if Dataset ingestion unpacks the archives, set
`RAW_SOURCE_MODE='scratch_download'`. The same notebook downloads the pinned original dump and mapping directly to
`RAW_SCRATCH_ROOT` (default `/tmp/a2_raw`), streams and checks their complete SHA-256/size, then calls the normal
extraction runner, which independently verifies source bytes and the ZIP member again. The mapping Drive page URL
is converted to its public download endpoint. No data is routed through the Windows machine.

This fallback needs Internet and free scratch space for about 32.2 GB of source bytes **plus** the configured
processing reserve. Admission checks actual free space before downloading. It fails if storage, URL response size
or checksum is wrong; there is no bypass or automatic source substitution. A valid same-session cached source can
be reused. Scratch is not saved, so a fresh session normally downloads it again. Download/setup consume the same
seven-hour budget; preparation time is recorded separately in execution settings. This transport has fixture tests
but has not been executed on the user's Kaggle account. Do not place the dump under `/kaggle/working` to save it:
it exceeds the documented 20 GB Output allowance. If neither option fits, stop and establish suitable cloud storage.

## 3. Run a Finite Smoke Benchmark

In the configuration cell start with:

```python
MODE = 'benchmark'
BENCHMARK_SIZES = (100_000,)
BENCHMARK_CADENCES = (10,)
PARENT_ROOTS = []
MAX_WORK_UNITS = None
FULL_RUN_REVIEWED_AND_BENCHMARKED = False
```

Keep the default seven-hour total budget and five-minute reserve initially; these are execution limits, not a
claim that every sample takes seven hours. `OUTPUT_ROOT` defaults to
`/kaggle/working/datasets/intermediate/a2/session`. Run all cells. Expect the profile
`session/n100000_c10/` with `summary.json`, `benchmark.json`, `run_status.json` and `checkpoint.json`.
`complete` means only that this declared finite sample finished. A final manifest appears after reporting/verification.

Inspect source hashes, row/error counts, timing/resource metrics and the printed next step. A small dump prefix can
contain no mapped musical facts: that is not full KG coverage and is insufficient for a full-run feasibility sign-off.
After the smoke run, increase finite sample sizes in **new lineages** until actual graph/date/CVT joins are exercised,
and compare checkpoint cadences `(1,10)`. Also keep the hand-checkable fixture results as correctness evidence.
Changing sample size in a checkpoint lineage is rejected; do not relabel a prefix as a full run.

## 4. Save Output and Test a Fresh Session

For a deliberate pause, start an independent finite profile with `PARENT_ROOTS=[]`, a new Output root and
`MAX_WORK_UNITS=1`. A work unit may contain several processing batches. Use **Save Version → Save & Run All**; it
starts a clean execution, so review the configured Inputs first. When execution ends successfully with status
`paused`, verify that the saved version exposes the profile's checkpoint and immutable parts. Merely printing a
checkpoint in an interactive session does not save it durably.

In the next execution of the **same notebook**:

1. Attach the exact saved Output version as Input, plus every ancestor Output referenced by its checkpoint. A
   Notebook Input does not automatically mount all of its own Inputs. Keep the original code/protocol Input version.
2. Supply the original raw Input again, or keep scratch download enabled. Preparation/validation still run; completed
   extraction/assignment partitions do not restart.
3. Set `PARENT_ROOTS=None` for unambiguous automatic discovery. If several independent runs are attached, set it
   explicitly to this lineage's mounted **profile roots**, each containing `checkpoint.json`; do not include comparison
   runs. Use the same finite sizes/cadences, sample/full scope and assignment partitions. Set `MAX_WORK_UNITS=None`.
4. Use a fresh writable `OUTPUT_ROOT` if reusing an interactive filesystem. The same default path works in a clean
   saved execution because previous results are mounted read-only under `/kaggle/input`.
5. Save & Run All again. It validates source, protocol/rules, code, index version and every ancestor artifact, then
   continues from the committed phase/offset. Save and attach each newly paused Output until status is complete.

Current code/protocol differs from the earlier PR checkpoints: start fresh sample lineages. Do not edit hashes or
force compatibility. Read `next_session.md` whenever a session pauses due to time, Output, scratch or file pressure.

## 5. Compare, Consolidate and Review the Benchmark

Attach the continuous and completed resumed profiles with their ancestors. Set `MODE='compare'`,
`COMPARISON_ROOTS=(continuous_profile_root, resumed_profile_root)` and a fresh Output root. Keep the comparison
Inputs separate from automatic extraction checkpoint selection. `comparison.json` must report `equal: true`.

When ancestor attachments grow, use `MODE='consolidate'` and explicit `PARENT_ROOTS` for one lineage. Save the
self-contained compacted Output, then resume extraction from it without the old ancestors. In benchmark mode, keep
the profile directory name (for example `n100000_c10`) in the compacted Output path so profile discovery can find it;
alternatively resume that one profile in `MODE='extract'` with matching `SAMPLE_ROWS` and assignment partitions.
Consolidation must fit one Output and its session budget; it does not solve unlimited retained-data storage.

Review per-unit records/sec versus retained size, index/checkpoint build/export/import/seek times, source/ancestor
checksum cost, sampled RAM/scratch/Output/file peaks and final Output size. Record Kaggle Output save/mount times
externally and demonstrate a real fresh-session resume. Source preparation is outside the runner's throughput
denominator; add its separately recorded time when estimating total session cost. Polling peaks are lower bounds.

Only after this evidence establishes correctness and runtime/storage/reserve feasibility may full extraction be
considered. No cell automatically enables it when a sample completes; keep the full-run flag false during benchmarks.

# A0: Raw Interaction Profiling

A0 scans the complete raw LFM-1b interaction file and produces descriptive statistics for selecting a time window.
This specification follows [protocol.md, section 2](../protocol.md#2-data-steps-a0-a1-and-a3), which remains the
source of truth for research rules and parameters.

## Scope

Run on the local machine, streaming the raw file in one pass. Read directly from Google Drive without requiring
a complete local download or extracting the entire archive to disk. Measure runtime and memory use on a small sample
before the full scan; do not divide the run into multiple sessions by default.

A0 produces statistics and provenance only. It does not export interaction or user-item pair datasets, select a cutoff,
extract a time window, apply k-core filtering, split train/validation/test, or build a KG. Freebase and
`lastfm-links-recbole.zip` are not inputs to this step. Place the implementation in `source/data/analysis/` and generated
outputs under `datasets/intermediate/a0/`, which is excluded from version control.

## Input

| Property | Value |
| --- | --- |
| Source folder | [Google Drive data folder](https://drive.google.com/drive/folders/1NMkts7TVcFc9dDj1OsvsYXxK9Ms31Mfc) |
| Archive | [data-last-fm.zip](https://drive.google.com/file/d/1uJv74KwX3e0w7azRlfW80kfwbHGt1ZXh/view) |
| Interaction member | `data-last-fm/lfm1b-tracks/lfm1b-tracks.inter` |
| Archive size | 7,405,199,578 bytes |
| Uncompressed interaction size | 29,426,017,045 bytes, according to the ZIP directory |
| Format | Tab-separated text with a header |
| Header fields | `user_id:token`, `tracks_id:token`, `timestamp:float` |
| Timestamp | Unix seconds; declared as a float |

The archive directory, interaction prefix and bundled README files have been inspected through HTTP Range requests.
The sampled text decodes as UTF-8, and `data-last-fm/README.md` explicitly identifies the timestamp unit as seconds.
This inspection does not establish full-file encoding validity, CRC integrity or SHA-256.
Local inspection evidence is recorded in [source_inspection.json](../../datasets/intermediate/a0/source_inspection.json).

Use the actual track-file header and the outer README when configuring the parser: the nested README includes an album
schema. The archive also contains `kgat_author_earliest.tsv`; do not use that cache in place of the raw interaction file.
Supply source locations and any private access settings through configuration or environment variables.

## Statistics

Group all daily statistics by **UTC calendar day**, independently of the local machine's timezone.

| Statistic | Definition |
| --- | --- |
| Daily listens | Number of parsed listening events on the day. |
| Daily active users | Number of distinct users with a listening event on the day. |
| Daily distinct items | Number of distinct items with a listening event on the day. |
| Daily new pairs | Number of user-item pairs whose minimum timestamp over the entire raw file falls on the day. |
| User collection period | Minimum and maximum timestamp for each user across the raw file, used as a coverage proxy. |
| Source totals and timestamp profile | Total rows, parsing errors, timestamp distribution and range, and counts outside the plausible range once it is defined. |

Count each pair as new exactly once. A pair heard on days 1, 2 and 3 contributes to the new-pair count only on day 1.
Input order is not chronological: the inspected prefix contains repeated pairs with decreasing timestamps. Calculate
minimum and maximum timestamps explicitly and finalize new-pair counts after considering the complete input.
The daily CSV contains observed days; absent calendar days represent zero activity and must be included when evaluating
the protocol's requirement that every day in a candidate window has sufficient activity.

The global minimum is used only for this A0 statistic. For the later model dataset, the protocol still requires the
earliest listen **inside the selected window** as the pair timestamp.

## Processing

Read and decompress the interaction member incrementally, validating rows throughout the scan. Keep memory use bounded;
choose an aggregation strategy that can count distinct users, items and pairs without assuming all keys fit in RAM.
Any disk-backed temporary state is internal computation, not an exported pair dataset for later pipeline stages.

The implementation uses Pandas for batches and DuckDB for partial aggregates and their final merge. Temporary database
and spill files live in a dedicated directory under the output directory and are removed when the run exits.
Only a compressed HTTP block and the current batch need to be buffered by the reader. HTTP Range responses are validated;
short transfers are retried, and source-size or available revision changes terminate the run.

Resource controls are `--batch-rows` (default 100,000) and `--memory-limit` (default `4GB`, for DuckDB).
The HTTP cache is 8 MiB and DuckDB uses four threads. Temporary aggregation also requires local disk space;
sample throughput does not establish the cost of the full global merge.

Account for malformed rows explicitly. Distinguish parsing failures from readable timestamps outside a plausible range;
do not silently discard either. The initial profile must not impose an arbitrary date filter. Retain enough timestamp
statistics to calculate out-of-range counts after the plausible range is specified in the protocol.

Calculate SHA-256 while reading the exact uncompressed interaction bytes, including the header and original line endings,
before decoding or normalization. If an archive hash is also recorded, label it separately. Handle network failures
explicitly and distinguish incomplete runs from completed scans.

## Outputs

The planned output layout under `datasets/intermediate/a0/` is:

| File | Contents |
| --- | --- |
| `daily_stats.csv` | UTC day, listens, active users, distinct items and new pairs. |
| `user_periods.csv` | User ID, minimum timestamp and maximum timestamp. |
| `timestamp_report.json` | Timestamp distribution, range and anomaly counts when the plausible range is available. |
| `timestamp_counts.parquet` | Exact timestamp frequencies (`timestamp`, `listens`) for calculating out-of-range counts later without rescanning raw data. |
| `summary.json` | Row totals, parsing-error counts and reasons, observed schema, source information, runtime and memory use. |
| `manifest.json` | Source identifiers and available revision metadata, code revision, run settings, raw-file SHA-256 and report SHA-256 values. |
| `run_status.json` | Running, complete or failed status, with a failure message when applicable. |

The manifest records hashes of the other output files and does not hash itself. Record whether a run covers a sample or
the complete source; sample outputs must not be presented as full A0 results. A sample records a prefix hash and leaves
the full-file hash unset. Non-finite or unparseable timestamps and timestamps beyond the calendar conversion's supported
range are reported separately from any later plausibility filter. Generated data and temporary artifacts stay outside
version control. Existing A0 reports are never overwritten; use a separate output directory for another run.

## Running the Script

From the repository root, run with Python and the required libraries (`pandas`, `duckdb`, `psutil`) available:

```shell
python source/data/analysis/a0_profile.py
```

This scans the complete source from Drive and saves reports in `datasets/intermediate/a0/`.
Completion is recorded as `"status": "complete"` in `run_status.json`.
For another run, add `--output datasets/intermediate/a0/run_02` to avoid overwriting existing reports.
For a sample only, add `--max-rows 100000 --output datasets/intermediate/a0/sample`.

## Verification

Run automated checks with `python -m unittest discover -s source/tests -p "test_a0_profile.py" -v`.

Before the full scan, compare results against a small, manually checkable input containing repeated pairs, out-of-order
timestamps and malformed rows. Verify that:

- Row totals reconcile with the header, parsed records and reported errors.
- Daily listens sum to the number of records successfully assigned to UTC days.
- Distinct counts remain correct when the same user, item or pair occurs in multiple chunks.
- Each pair contributes once to the new-pair count, on the UTC day of its global minimum timestamp.
- User collection periods reflect actual minima and maxima regardless of input order.
- The reported raw-file hash matches the uncompressed source bytes used by the scan.

Measure throughput and memory use on the sample before choosing any further execution changes. Full-file CRC and hash
checks require reading the complete interaction member; the earlier source inspection is not a substitute.

## Using the Results

After producing the initial statistics, determine the plausible timestamp range and window-selection thresholds from
the observed distributions. Record them in protocol section 9 before applying the selection rule. These values remain
open until that stage and are not prerequisites for implementing the initial profiler.

Use the protocol's data-only rule to select the window end date. The final main-window length is decided after step S.
Neither choice may use KG coverage, model scores or measured inflation. A0 does not train models or open the test set.

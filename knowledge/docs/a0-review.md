# A0 Results

This report reads the existing files in `datasets/intermediate/a0/`: `run_status.json`, `summary.json`,
`manifest.json`, `daily_stats.csv`, `user_periods.csv`, `timestamp_report.json` and `timestamp_counts.parquet`.
The raw source was not scanned again, and the original outputs were not modified.

## Run Summary

The run completed with `scope: full`, consuming the expected uncompressed file size.

| Measure | Result |
| --- | ---: |
| Raw interaction bytes | 29,426,017,045 |
| Listening events | 1,088,161,692 |
| Parsing errors | 0 |
| Users | 120,322 |
| Distinct user-item pairs | 319,951,294 |
| Distinct timestamps | 210,638,025 |
| Total runtime | 3.58 hours |
| Peak observed process memory | 4.42 GiB |

The report hashes match the manifest. Daily listens sum to the valid-row total, daily new pairs sum to the distinct-pair
total, and user IDs are unique with consistent first/last timestamps. Regrouping timestamp frequencies by UTC day also
reproduces daily listens exactly.

The run recorded successful ZIP CRC verification and the following raw-file SHA-256:
`5c9eb3a8c4dac3d0783c0f9d89f29baecafe81a9abc27ff1d60c5ae0fdafd83e`.
This hash agrees between the summary and manifest; it was not independently recomputed from the remote raw file.

## Time Distribution

The longest continuous activity period is **2005-02-14 through 2014-09-02**: 3,488 days containing 1,088,161,686 events.
Its median daily activity is 170,128 listens. Six events occur outside this period:

| UTC timestamp | Events |
| --- | ---: |
| 1970-01-01 00:00:36 | 1 |
| 1970-01-01 03:20:12 | 1 |
| 2016-08-11 04:09:55 | 1 |
| 2016-08-13 03:04:51 | 1 |
| 2023-05-26 21:56:42 | 1 |
| 2033-04-21 20:33:07 | 1 |

Zero parsing errors therefore does not mean all timestamps are plausible. These events remain in the raw profile;
no date filter has been applied. Six users have first or last timestamps outside the continuous activity period,
which can overstate the collection-period coverage proxy for those users.

Activity falls sharply during 2014: January contains 24,701,541 listens, while August contains 1,668,116.
The latest available timestamp alone is not a sufficient basis for choosing the window end date.

## Next Decisions

The initial A0 scan is complete. Before applying the window-selection rule:

- Review the plausible timestamp range and record it in protocol section 9.
- Set the density, abrupt-change, collection-coverage and minimum-size thresholds from the observed distributions.
- Specify whether the density reference median is calculated across the plausible period or within each candidate window.
- Account for the fact that daily new pairs count global first appearances. Their sum within a window is only a lower
  bound on distinct pairs heard in that window, because previously heard pairs may occur again.

The protocol requires these selection settings in a separate commit before applying them. No cutoff, eligible window
or main-window length has been selected by this report. The final length still depends on step S and the resource budget.

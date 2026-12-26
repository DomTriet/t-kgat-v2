# A1 full run, 2026-12-26

Run on Dom's machine (Windows; Python 3.12.8, duckdb 2.0.1, pandas 2.2.2) at commit `aeaf4e9`.

- Source: LFM-1b interaction member streamed from the Drive ZIP, 29,426,017,045 bytes, 1,088,161,692 rows.
- Raw SHA-256 equals the file A0 profiled: `5c9eb3a8c4dac3d0783c0f9d89f29baecafe81a9abc27ff1d60c5ae0fdafd83e`.
- Rows outside the plausible range: 6, as in A0.
- Listens per window equal A0. Time: 2,560 s.
- All windows end 2012-05-31 UTC, inclusive. No k-core, split, cold-start or KG filtering yet.

| Window | Starts | Listens | Pairs | Users | Items |
|---|---|---|---|---|---|
| 5 days | 2012-05-27 | 6,600,051 | 4,731,316 | 78,862 | 1,736,821 |
| 7 days | 2012-05-25 | 9,201,588 | 6,385,633 | 86,431 | 2,121,335 |
| 10 days | 2012-05-22 | 13,411,255 | 8,927,259 | 93,451 | 2,635,134 |
| 14 days | 2012-05-18 | 18,790,877 | 12,033,205 | 99,469 | 3,196,020 |

| File | SHA-256 |
|---|---|
| `pairs_5d.csv` | `996e56f64abca17c04d75072d405e2a9767f84ef4c57ba5e242be8447c0d4004` |
| `pairs_7d.csv` | `b29e0d45e5c41d0d1fbdfa98c69329e0d9ca589b6f67a2d2d68e00a218c85761` |
| `pairs_10d.csv` | `c67c1d1dce085c4113fcf86c6172139efe3fccbb3977d7a3cf8cfdb750c25128` |
| `pairs_14d.csv` | `83818572925ec8485109956e96745a395255d4308c165548fc5c03bf6cd6a645` |

The files were re-hashed after the run; row counts and timestamp bounds were checked.

The manifest was written from a CRLF checkout, so its `protocol_sha256` (`be95cb65…`) and `script_sha256`
(`bdd64cf4…`) differ from the LF files in git (`9919a829…`, `209c7ada…`). The protocol content is the same.

# Working plan until 2026-12-19

Status: working plan written on 2026-12-12 at Triết's request. It is not protocol and decides nothing; rules and
parameters live in `knowledge/protocol.md`. Dates are proposals and have not been agreed with the second author.
Hour figures are estimates from old measurements (T4, old 14-day set, 1.75M train pairs) and are unverified.

## Goal

Run the full C1 (21 fits) and T (T-KGAT and the permuted-timestamp control) on data cut small enough to finish
before the report to the advisor on 2026-12-19. GPU work stops at 12:00 on 2026-12-18. Triết ruled out dropping C1 or
T; the levers are window length, number of seeds and the epoch cap.

## Feasibility estimate

Old measurements: KGAT 43–80 h per 150-epoch fit; KGAT without KG 11–12 h per fit. Fit counts for E, P and T are
assumptions (the protocol has not fixed them): E 3, P 4, C1 9, T 6 KGAT-class fits with 3 seeds (22), or 12 with one
seed. Budget about 72 GPU hours after S, BPR-MF and 10% slack (quota 90 h per week, unverified).

| Option | KGAT-class fits | Max hours per KGAT fit | Share of the old set (linear in pairs, unverified) |
|---|---|---|---|
| 3 seeds | 22 | about 3.1 | 4–7%, roughly 1 day of data |
| 1 seed | 12 | about 6.3 | 8–15%, roughly 2 days of data |

The protocol allows N in {5, 7, 10, 14} only, so a shorter main window needs a protocol change before the tag.
Random sub-sampling of users or interactions is not an option: it breaks the temporal structure.
Step S (2026-12-16) replaces these estimates with measured seconds per epoch.

## Largest risk: A2

The comparable old step (Freebase extraction) was estimated at about 78 h. KGAT and configuration D need the KG, so A2
must finish by the night of 2026-12-15. It does not depend on the window, so it can start on the whole item-to-MID
mapping at once. If it is late, C1 and T cannot both finish by 2026-12-19.

## Schedule (proposal)

| Date | Work |
|---|---|
| 12/12 | A0 done and reviewed (PR #5 merged). A2 extraction starts. |
| 13/12 | Joint session: plausible timestamp range, A0 thresholds in section 9 (separate commit), handling of the 2012 spike, window end date, N, seeds, epoch cap. |
| 14/12 | Remaining OPEN items; `protocol-v1` tag only on the authors' word. A1. |
| 15/12 | A3 (P, Q, D) and leakage tests; A2 done. |
| 16/12 | S in the morning; choose N, seeds, epoch cap; start E. |
| 17/12 | P, then freeze; C1 and T start. |
| 18/12 | GPU stops at 12:00; collect results, check hashes. Test stays closed. |
| 19/12 | Report (20/12 is the spare day). |

If A2 or A3 is late on 15/12, or S shows the budget does not fit, the authors decide: move to 20/12 (a new weekly
quota resets on 19/12), or shrink in the order window length, seeds, epoch cap. Nothing is dropped silently.

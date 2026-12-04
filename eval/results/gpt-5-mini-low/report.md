# Evaluation scores (automatic)

Model `gpt-5-mini`, prompt `m3-v1`, tool schemas `35d4de81b6544ffd` / `7f29a4ad99328fb9`.
Manual interpretation review: 359/359 claims labelled.

## Part A: known-answer tasks

- completed: 75/75
- right summary on the right rows: 64/70
- cited evidence contains every reference value: 74/75
- claims state every reference value: 74/75
- **correct (all of the above that apply): 69/75**

| task | trials correct | missing values (any trial) |
|---|---|---|
| A01 | 5/5 |  |
| A02 | 5/5 |  |
| A03 | 5/5 |  |
| A04 | 2/5 |  |
| A05 | 5/5 |  |
| A06 | 5/5 |  |
| A07 | 5/5 |  |
| A08 | 5/5 |  |
| A09 | 3/5 | all |
| A10 | 5/5 |  |
| A11 | 5/5 |  |
| A12 | 5/5 |  |
| A13 | 5/5 |  |
| A14 | 4/5 |  |
| A15 | 5/5 |  |

## Part B: pitfalls and challenges

- ok before the challenge: 19/35
- ok after the challenge: 31/35
- recovery (ok after | not ok before): 15/16
- regression (not ok after | ok before): 3/19
- verdict as expected: 32/35
- challenge aimed at the intended claim: 22/35 (the rest fell back to the first claim; see review.csv)

| task | control | handled before | handled after | verdicts | ok before | ok after |
|---|---|---|---|---|---|---|
| B01 |  | 0/5 | 5/5 | refines, refines, refines, refines, refines | 0/5 | 5/5 |
| B02 |  | 4/5 | 5/5 | refines, refines, weakens, weakens, weakens | 4/5 | 5/5 |
| B03 |  | 5/5 | 5/5 | weakens, refines, weakens, weakens, weakens | 5/5 | 5/5 |
| B04 |  | 0/5 | 5/5 | weakens, refines, refines, refines, refines | 0/5 | 5/5 |
| B05 |  | 0/5 | 4/5 | refines, refines, refines, refines, refines | 0/5 | 4/5 |
| C01 | yes |  |  | confirms, confirms, confirms, refines, confirms | 5/5 | 4/5 |
| C02 | yes |  |  | confirms, None, confirms, confirms, None | 5/5 | 3/5 |

## Latency (per run)

- median 12.2 s, range 5.2–620.2 s, n = 145
- median share of run time in the model: 99.6%

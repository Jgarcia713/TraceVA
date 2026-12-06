# Evaluation scores (automatic)

Model `gpt-5-mini`, prompt `m3-v1`, tool schemas `35d4de81b6544ffd` / `7f29a4ad99328fb9`.
Manual interpretation review: 0/130 claims labelled.

## Part D: external questions (DataBench subset)

A curated subset chosen for compatibility with TraceVA's tools; not a DataBench score (docs/implementation/m5-databench.md).

- completed: 97/100
- cited evidence contains the answer: 96/100
- claims state the answer: 96/100
- **correct (completed, stated, and in the evidence): 96/100**

| task | dataset | answer type | trials correct |
|---|---|---|---|
| D01 | german_055 | category | 5/5 |
| D02 | predicting_026 | number | 5/5 |
| D03 | stroke_038 | category | 5/5 |
| D04 | influencers_063 | number | 5/5 |
| D05 | rfm_065 | category | 4/5 |
| D06 | real_020 | number | 5/5 |
| D07 | bank_047 | number | 5/5 |
| D08 | boris_049 | number | 5/5 |
| D09 | love_003 | category | 5/5 |
| D10 | nyc_005 | category | 5/5 |
| D11 | delicatessen_032 | category | 5/5 |
| D12 | roller_013 | number | 5/5 |
| D13 | telco_021 | category | 2/5 |
| D14 | professionals_030 | category | 5/5 |
| D15 | clustering_064 | number | 5/5 |
| D16 | pokemon_051 | category | 5/5 |
| D17 | airbnb_014 | category | 5/5 |
| D18 | airbnbs_022 | category | 5/5 |
| D19 | ecommerce_010 | number | 5/5 |
| D20 | predict_042 | category | 5/5 |

## Latency (per run)

- median 6.5 s, range 3.4–20.9 s, n = 100
- median share of run time in the model: 98.6%

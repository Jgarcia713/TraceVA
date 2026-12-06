# M5 part D: external questions from DataBench

**Status:** this protocol was written on 2026-12-03, before any question was drawn.
- **Decided by the project owner:** number and category answers only; 20 questions; the assistant drafts the screen and the owner confirms it.
- **Proposed by the assistant:** the remaining details (seed, rejection reasons, table limit, scoring).
- **Confirmed by the project owner on 2026-12-05, before any model run:** these details, and the screen (`screen.csv`, `selection.csv`).

Once runs start, the rules do not change. An amendment would be dated and would apply to the whole selection.

## Why
The brief (`TRACEVA_BACKEND_CONTEXT.md` §10C) asks for a small compatible subset of a published agent data-analysis benchmark. It was dropped on 2026-12-01 for time and re-added on 2026-12-03, when the schedule allowed it. Parts A–C use questions we wrote for our own datasets. Part D measures how often the agent answers **someone else's questions on unfamiliar real tables**.

**Why DataBench and not InfiAgent-DABench:** TraceVA's tools cannot run code. They can only filter (`create_view`) and compute count, mean, median, std, min, max or proportions, optionally grouped (`summarize`). Most DABench questions need preprocessing, correlation or machine learning, and its dataset license could not be confirmed. DataBench (Grijalba et al., LREC-COLING 2024; the data behind SemEval-2025 Task 8) has many filter-and-aggregate questions with closed answers, and its dataset card says MIT.

**What it is not:** this is a curated subset chosen for compatibility with our tools, **not a DataBench score**. Choosing questions the tools can express makes the subset easier than DataBench as a whole. The report must say so.

## Source
- Hugging Face `cardiffnlp/databench`, pinned to revision `e75d53add267d2f9cfa32efd65ad77f0807adfad` (last modified 2025-08-06).
- Only the original 65 datasets (`001`–`065`) are used. Datasets `066`–`080` were added for SemEval and have no column metadata.
- The tables come from Kaggle and similar sources, under their own licenses. Like Adult, they are **not committed**: a script fetches them, and the converted files are pinned by hash. The question texts and gold answers in the selection log are committed (dataset card: MIT).

## Selection protocol
1. **Eligible pool (mechanical):** a question is eligible if all of these hold:
   - its dataset is `001`–`065`;
   - it has a gold answer;
   - its `type` is `number` or `category` (booleans and lists are excluded, because they cannot be scored reliably from claim text);
   - its `column_types` is non-empty and every entry is a number, category or boolean type.

   Measured before the draw: 480 questions across 65 datasets.
2. **Order:** the pool is sorted by (dataset folder, row in `qa.parquet`), then shuffled with `random.Random(596)`.
3. **Walk:** go through the order. Skip a question if its dataset already has an accepted question (one question per dataset). Screen each of the rest (step 4). Stop at **20 accepted questions**.
4. **Screen (tool expressibility only, judged from the question and the table schema, never from any model output).** Accept a question only if its gold answer can be read directly from the output of one or more `create_view` and `summarize` calls, within the 8-step run budget. This includes the two-step "value of Z for the row with the highest Y" pattern: find the max, filter to it, then take proportions of Z. Reject with one of these reasons:
   - `sum`: needs a sum or total;
   - `distinct`: needs a count of distinct values;
   - `text`: needs substring, length or other text operations;
   - `date`: needs date parsing or date arithmetic;
   - `rank`: needs an ordering beyond max or min (second-highest, top-k);
   - `arithmetic`: the answer is computed from summary outputs (a difference, a ratio, a sum of counts), not read from them;
   - `unclear`: the question is ambiguous about rows, columns or metric.
5. **Table check:** the dataset is converted to CSV with snake_case column names (rule below) and must parse under `csv-v1`, our evaluation-set parser. If conversion or parsing fails, or the CSV exceeds 100 MB, the question is rejected as `table`.
6. **Gold check:** the answer is recomputed independently with plain pandas on the converted CSV (in `tasks.py`, like the part A references). If the recomputed value differs from the gold answer beyond rounding, the question is rejected as `gold`. This guards against the known label errors in DataBench.

Steps 4–6 happen before any model run. Every candidate walked, accepted or rejected, is logged with its reason in `eval/databench/selection.csv`. The assistant drafts the screen, and the project owner confirms it before any run.

**Column names:** names are lower-cased; every run of non-alphanumeric characters becomes `_`; leading and trailing `_` are trimmed; a leading digit gets the prefix `c_`; names are cut to 63 characters, and duplicates get `_2`, `_3`, and so on. The question text is sent to the model unchanged, so it may say `fixed acidity` where the column is `fixed_acidity`. The mapping is logged per dataset.

## Scoring
Each accepted question becomes task `Dnn` in suite `external`, with one reference value, the gold answer.
- **Number answers:** the existing checks. A claim states the value within rounding (`stated`), and cited evidence contains it within 1e-6 relative (`evidence_has_answer`).
- **Category answers:** a claim contains the gold string, and cited evidence contains it as a value. Both sides are compared case-insensitively, with runs of whitespace collapsed and no space before `,` or `.`, so `PAPER CRAFT , LITTLE BIRDIE` matches "Paper craft, little birdie". A category answer whose recomputed value is numeric (a wine quality of `5`) is scored as a number.
- **Correct:** the run completed, the answer is stated, and the evidence has it. There is no `right_summary` check: we define no reference method for someone else's question.
- **Known weakness (found in code review on 2026-12-05, after the run):** "a claim contains the gold string" is a plain substring test, so "male" would also match "female". The rule is not changed. A rescore of the 57 category runs that have claims, matching on word boundaries instead, gives the same result: 56 stated either way, and no run changes. The evidence check is exact equality, which can only miss an answer, never invent one; each of the 4 failures below was traced to a real cause.

## Selection result (2026-12-03, before any model run)
Walking orders 1–42 of the 480 gave **20 accepted, 12 rejected, and 10 skipped** (skipped because their dataset already had an accepted question). The full log is in `eval/databench/selection.csv`, and the per-question screen verdicts are in `eval/databench/screen.csv`.

- **Screen rejections:**
  - 7 `distinct`, the most common blocker: DataBench often asks "how many unique …";
  - 1 `rank`: the least common item among more than 30 categories.
- **Table rejection:** 1 `table`. London's table converts to 187 MB.
- **Gold rejections:** 3 `gold`. DataBench's label is wrong, or cannot be recomputed:
  - Employee asks about an `Education` column that the table does not have;
  - Predict 028 asks how many insulin levels are above 150 (recomputed 153, gold 187);
  - Aircraft asks how many incidents had non-zero fatalities (recomputed 9,231, gold 0).

  That is 3 of 23 screened-in questions, which fits the published reports of DataBench label errors.
- **Accepted:** 20 questions on 20 datasets. DataBench types them as 13 category and 7 number. Two of the category answers are numeric (a wine quality and a review rating of 5), so scoring treats 11 as text and 9 as numbers. By pattern:
  - most or least common category: 8;
  - value of a column in the row with the highest value of another: 6;
  - filtered count: 3;
  - max: 2;
  - mean: 1.

  The tables range from 101 to 541,909 rows and from 8 to 75 columns.

| Task | Dataset | Question | Gold |
|---|---|---|---|
| D01 | german_055 | What is the most common savings account status for borrowers? | Less than 100 DM |
| D02 | predicting_026 | What is the quality rating of the wine with the highest alcohol content? | 5 |
| D03 | stroke_038 | What is the most common work type among stroke patients? | Private |
| D04 | influencers_063 | How many entities have a community identifier of 16744206? | 651 |
| D05 | rfm_065 | What is the description of the item with the highest quantity ordered? | PAPER CRAFT , LITTLE BIRDIE |
| D06 | real_020 | What's the highest price in the dataset? | 17000000.0 |
| D07 | bank_047 | What is the maximum total transaction amount recorded? | 18484 |
| D08 | boris_049 | What is the average number of favorites per tweet? | 5081.805590062112 |
| D09 | love_003 | What's the most frequent eye color? | Brown |
| D10 | nyc_005 | Which agency is least frequently handling complaints? | ACS |
| D11 | delicatessen_032 | What's the most common marital status among our customers? | Married |
| D12 | roller_013 | How many roller coasters were introduced in the year 2000? | 47 |
| D13 | telco_021 | Which customer has the highest monthly charge? | 7569-NMZYQ |
| D14 | professionals_030 | Which title is the most common among participants? | Data Scientist |
| D15 | clustering_064 | How many animals are there with 2 legs? | 27 |
| D16 | pokemon_051 | What is the primary type of the Pokémon with the highest defense stat? | Poison |
| D17 | airbnb_014 | What is the property type of the listing with the most reviews? | Entire rental unit |
| D18 | airbnbs_022 | What is the most common host location? | New York, New York, United States |
| D19 | ecommerce_010 | What is the most common rating given by reviewers? | 5 |
| D20 | predict_042 | What is the school of the student with the highest number of absences? | GP |

Every reference was recomputed in `tasks.py` with plain pandas on the converted CSV and equals the gold answer. `test_databench_reference_matches_gold` checks this whenever the tables are present. None of the "row with the highest" questions has a tie.

**Conversion as built (`scripts/eval/databench.py`):**
- `pool` writes the walk order, `walk` applies the screen, and `convert` writes the CSVs and `eval/databench/tables.json` (column mapping, rows, bytes, SHA-256).
- Text fields are quoted. The first version left a bare `\r` unquoted, which split an Airbnb record; a conversion bug, not a property of the table.
- Each conversion is checked to keep every row and every missing value of the parquet. An empty string counts as missing, since `csv-v1` reads an empty field as missing.

## Run
5 trials per question (100 runs) on the frozen configuration: gpt-5-mini, reasoning effort low, prompt `m3-v1`, tool schemas unchanged. Results go in their own folder, `eval/results/gpt-5-mini-low-databench/`, with a spending cap of $1. Adding datasets to the registry changes the runner's manifest, so the finished `gpt-5-mini-low/` folder can still be scored but not resumed. It does not need to be.

## Results (run 2026-12-05)
Folder `eval/results/gpt-5-mini-low-databench/`, on the frozen configuration: prompt `m3-v1`, tool schemas `35d4de81b6544ffd` / `7f29a4ad99328fb9`.
- **Code version:** the manifest records commit `cf6d804`. That field is informational: the part D code was in the working tree when the run started, and was committed unchanged as `74f16b4` while it ran.
- **Cost and latency:** 100 runs, $0.18 by the runner's estimate (tokens times list prices). Median latency was 6.5 s.
- **Integrity:** all 20 databases pass. Evidence replays identically, citations resolve, and timelines are gap-free.

**96/100 correct** (completed, answer stated, and in the cited evidence): 40/40 on number answers and 56/60 on category answers. 18 of the 20 questions were correct in all 5 trials. The 4 failures:
- **D13, 3 of 5 trials, budget exhausted** ("Which customer has the highest monthly charge?"). Each failing run first grouped by `customerid`: 7,043 groups, cut to 30. It then made 1–3 `summarize` calls mixing a text and a numeric column, which fail with `METRIC_NOT_APPLICABLE`, and ran out of its 8 steps after finding the answer but before submitting it. This is the same mixed-kind mistake behind the C02 regressions in the main run.
- **D05, trial 1, wrong answer.** The run grouped `quantity` by `description` (4,223 groups) in a single call. The result was cut to 30 groups and flagged as cut, and the model answered from that partial list ("missing description, quantity 5568"). The other four trials took the max, filtered to it, and read the description.

Both failures come from tool output limits (the 30-row cap) and an argument rule (one metric kind per call), not from misreading the question. 23 runs had at least one failed operation (39 in total), and 20 of those 23 still answered correctly.

**How to read it:** the subset was screened for questions our tools can express, so 96% says the agent reliably uses its tools on unfamiliar real tables and someone else's wording. It does not compare with published DataBench scores. The external questions are simpler than parts B and C: none has a planted pitfall, and none is challenged.

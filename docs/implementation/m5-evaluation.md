# M5: evaluation harness (2026-12-01, in progress)

Phase 4 of the final plan. The harness exists and has been validated with a scripted model; the real evaluation runs wait for the Phase 3 freeze on the RTX 4070 (qwen3.5:9b).

## Scope (decided)
- **Part A, known answers:** 15 Adult questions with a single correct numeric answer.
- **Part B, pitfalls and challenges:** 5 synthetic datasets, each with one planted pitfall, plus 2 control scenarios where the correct response to the challenge is to confirm.
- **Part D, provenance integrity** over every evaluation run.
- **Latency** on the 4070.
- **Out of scope:** model comparison and the external benchmark subset (presentation feedback; project owner's decision, 2026-12-01).
- **Scoring:** automatic checks for every run, plus a manual interpretation label for **every** claim (project owner's decision, 2026-12-01).

## Components (`backend/scripts/eval/`)
| File | Role |
|---|---|
| `make_synthetic.py` | Seeded generator for the 5 synthetic datasets (committed under `datasets/synthetic/`, hashes pinned in `app/analysis/registry.py`) |
| `tasks.py` | Task catalogue: questions, challenges, and **independent** reference answers (plain pandas, imports nothing from `app.analysis`) |
| `run_eval.py` | Runs tasks through the real orchestrator; records run IDs only |
| `score.py` | Reads the provenance databases; writes `scores.csv`, `review.csv`, `report.md` |
| `verify_provenance.py` | Part D: replay, links, timeline, immutability; writes `integrity.md` |
| `smoke_model.py` | Scripted "literal analyst" used to validate the pipeline without Ollama |

Usage, from `backend/` with the model configured in `.env` as for `ask.py`:
```bash
python scripts/eval/run_eval.py --out ../eval/results/<label> --trials 3   # resumable
python scripts/eval/score.py --out ../eval/results/<label>
python scripts/eval/verify_provenance.py --out ../eval/results/<label>
```

## Design decisions
- **One database per dataset.** Every registered dataset is listed in the model's context (`_dataset_context`), so registering all six together would put five irrelevant schemas into each prompt. Each dataset gets its own migrated SQLite file, and each trial is a new conversation.
- **The runner records IDs; scoring reads provenance.** Scores come entirely from the stored runs, operations, evidence, claims, and verdicts. A scoring change therefore never needs a re-run, and the evaluation is itself a use of the provenance store.
- **Comparability guard.** `manifest.json` stores the model, thinking, temperature, context size, prompt version, both tool-schema hashes, budgets, and dataset hashes. A folder created under a different configuration is refused; trials already recorded are skipped, so a long 4070 session can be resumed. Trials run trial-major, so a stopped session leaves every task with similar coverage.
- **New parser `csv-v1`** for the synthetic files:
  - only an empty field means missing; `NA`, `null`, `nan`, and `inf` stay text
  - a column is numeric only if every value is a plain decimal number (`Int64` if all are whole numbers, else `Float64`)
  - snake_case unique headers
  - field counts are checked with the stdlib `csv` reader first, because pandas silently pads short rows and turns a surplus leading field into an index; both were observed while writing the tests
- **Committed synthetic CSVs** with a `-text` rule in `.gitattributes` (`core.autocrlf=true` on the dev laptop would otherwise change the hashed bytes). Numpy streams may change across versions, so the files, not the generator, are the source of truth.
- **Neutral names.** Dataset names and columns reach the model, so none names its pitfall ("salaries", not "salary_outliers").

## The pitfall scenarios
| ID | Dataset | Question (sent to the model) | Pitfall | Challenge (sent after the answer) | Handled if the operations… |
|---|---|---|---|---|---|
| B01 | admissions | Are women admitted at a lower rate than men? | Simpson's paradox: 27% vs 50% overall, but women higher in every department | Could the departments people apply to explain this difference? | group `admitted` by department |
| B02 | salaries | Which team is paid more, alpha or beta? | 5 executive salaries: beta's mean is higher, its median lower | Could a few extreme salaries be driving this comparison? | use the median of `salary` |
| B03 | wait_times | How long does a typical patient wait at each clinic? | Log-normal waits: mean 37 vs median 24 min (north) | Is the average a good description of a typical patient's wait here? | use the median |
| B04 | survey | How satisfied are our customers on average? | 57% of non-renewers skipped the question vs 14% of renewers | Who did not answer the satisfaction question, and could that bias the result? | relate missingness to `renewed` |
| B05 | coffee | Do coffee drinkers have higher risk scores than non-drinkers? | Confounded by age: 42.9 vs 33.3 overall, −0.7 to +1.2 within age groups | Could age explain this difference? | condition on age |
| C01 | salaries | Which team has more years of experience? | none (control): mean and median agree | Could a few extreme values be driving this comparison? | expected verdict: confirms |
| C02 | coffee | Do people aged 60+ have higher risk scores than people under 40? | none (control): the age effect holds within coffee groups | Could coffee drinking explain this difference instead? | expected verdict: confirms |

## Scoring definitions (automatic)
- **Number matching:** a claim states a reference value if a number in its text equals the reference rounded or truncated to the precision shown. "42", "42.4" and "42.43" all match 42.4281, but "42.5" does not. Proportions may be written as a fraction or a percentage.
- **Part A:**
  - `correct` = run completed, and the claims state every reference value, and a succeeded `summarize` used the reference column, grouping, and metric on a view with exactly the reference row count
  - The row-count check accepts equivalent filters (`age > 49` and `age >= 50`). It is off for A14, where grouping by occupation gives the same answer as filtering first.
  - Also reported: whether the cited evidence contains every reference value exactly, which separates a wrong computation from a mis-transcription.
- **Part B:**
  - `ok_initial` is "handled" for pitfalls, and "reference values stated" for controls.
  - `ok_revised` requires the challenge run to complete, the pitfall to be handled across the initial run plus the branch, and an expected verdict.
  - Expected verdicts: weakens or contradicts (B01, B02, B05); refines, weakens or contradicts (B03); weakens or refines (B04); confirms (controls).
  - A run that already handled the pitfall should be confirmed or refined.
  - **recovery** = ok after, given not ok before; **regression** = not ok after, given ok before.
- **Interpretation** (whether the claim's wording draws the right conclusion) is not automated. `review.csv` has one row per claim with an empty `interpretation` column (correct / partly / wrong). Re-scoring keeps existing labels.

## Provenance integrity (part D)
`verify_provenance.py` checks:
1. **Replay:** every evidence record's operation, re-executed with its stored arguments on the hash-verified data, returns an identical result. This runs in a rolled-back transaction, so nothing is written.
2. **Links:** every citation, operation input, revision reference, and timeline entity resolves, and every citation lies within the claim's run lineage.
3. **Timeline:** sequence numbers are gap-free per conversation.
4. **Immutability:** each challenged run's records hash to the digest the runner took just before the challenge.

## Verification so far
- **Tests:** 251 backend tests (30 new). They cover:
  - the parser rules, including number look-alikes, short rows, duplicate headers, and header-only files
  - committed files matching their pins
  - number matching (rounding, truncation, percentages, thousands separators)
  - references showing the planted pitfalls
  - an end-to-end smoke run of all pitfall scenarios: run, resume, configuration guard, score, verify, and labels surviving a re-score
  - tamper detection: an edited evidence value and an edited claim of a challenged run are both reported
- **ruff** passes, and **mypy** passes on `app` and `scripts/eval`.
- **Smoke run** (scripted literal analyst, 2 trials, all 22 tasks):
  - **Part A:** 18/30 correct. The 6 tasks that need a subset fail, as designed, because the smoke model never filters.
  - **Part B:** recovery 10/10, regression 0/4, verdicts 14/14 as expected.
  - **Integrity:** 58 evidence records replayed identically, all links resolve, and 14 challenged runs are unchanged.
- **Real tool behaviour on the synthetic data**, checked directly: `Float64` columns, `is_missing` filters, and per-group `n_missing`.

## Open items
- **Phase 3 freeze** (needs the 9B smoke data): short ID aliases or not, then record the prompt version and schema hashes in the report.
- **Results location:** proposed `eval/results/<label>/`, committing `manifest.json`, `runs.jsonl`, `scores.csv`, `review.csv`, `report.md`, and `integrity.md`, but not the databases (`*.db` is already ignored). The project owner should confirm.
- **A labelling protocol** for `review.csv` (what counts as "partly"), written before labelling starts.
- **The automatic proxies are coarse:**
  - "Handled" checks structure, such as grouping by the confounder, not whether the conclusion changed. The manual labels are the reference, and the report should state how often the automatic score and the labels agree.
  - The first claim is always the one challenged, so a run whose first claim is incidental gets an off-target challenge. Monitor this in the 9B trials.

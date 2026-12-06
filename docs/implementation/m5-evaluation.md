# M5: evaluation harness (2026-12-01, in progress)

Phase 4 of the final plan. The harness exists and has been validated with a scripted model. The real evaluation runs wait for the Phase 3 freeze on the hosted OpenAI model (see "Evaluation model").

## Scope (decided)
- **Part A, known answers:** 15 Adult questions with a single correct numeric answer.
- **Part B, pitfalls and challenges:** 5 synthetic datasets, each with one planted pitfall, plus 2 control scenarios where the correct response to the challenge is to confirm.
- **Part D, provenance integrity** over every evaluation run.
- **Latency and cost** per run (hosted model; latency includes network time).
- **Out of scope:** model comparison (presentation feedback; project owner's decision, 2026-12-01). The external benchmark subset was dropped on the same date and re-added on 2026-12-03 as part D, 20 DataBench questions; see `m5-databench.md`.
- **Scoring:** automatic checks for every run, plus a manual interpretation label for **every** claim (project owner's decision, 2026-12-01).

## Evaluation model (changed 2026-12-02)
**Decision (project owner):** evaluate on a hosted OpenAI model, paid from $5 of API credits, instead of qwen3.5:9b on the RTX 4070 laptop. Setting up Ollama and the stack on a second machine would have cost time the schedule does not have. The local qwen3.5:4b remains the development model and the source of the interim numbers; there is still no model comparison.

**Model: `gpt-5-mini`** (project owner, 2026-12-02). It was chosen for cost: an estimated $0.50–1 for the full evaluation, which leaves room for re-runs and the demo. Smoke runs on 2026-12-02 used A02 and B02 at `minimal` and at `low` reasoning, then B01 and B02 again after the targeting change. All completed, with no failed tool calls, for $0.026 in total.

| Reasoning effort | Question run | Question + challenge | Claims |
|---|---|---|---|
| `minimal` | ~$0.0014 | ~$0.0055 | raw numbers only |
| `low` | ~$0.0019 | ~$0.005 | numbers plus a conclusion ("an extreme outlier that likely inflates its mean") |

**Decisions (project owner, 2026-12-02):**
- **Reasoning effort `low`:** interpretation is what the manual labels judge, and it costs about the same as `minimal`.
- **5 trials per task instead of 3:** the estimated total is about $0.35.
- **Challenge targeting** (next section).

**Phase 3 freeze outcome:** no short ID aliases. The 4B's dominant failure, invented IDs, did not occur in any gpt-5-mini smoke run (0 failed operations in 8 runs). The prompt (`m3-v1`) and tool schemas stay as they are.

**Test isolation fix:** switching `backend/.env` to OpenAI exposed that the test `Settings` loaded the developer's `.env`. 4 tests failed on the hosted settings. An autouse fixture in `tests/conftest.py` now makes every test ignore `.env`, so tests always see code defaults and never the API key.

**`backend/.env.example` untracked (2026-12-02, project owner's decision).** With a real API key in `backend/.env`, every `.env*` file is kept out of git (`.gitignore`: `.env`, `.env.*`), and the template is no longer published. This deviates from the backend brief, which asks for a `.env.example`. Settings and their defaults are documented in `app/config.py`, the README no longer copies a template, and the earlier template, with placeholders only, remains in git history.

**What changed in the code** (all additive; the Ollama defaults behave as before):
- `LLM_REASONING_EFFORT` (`omit | none | minimal | low | medium | high`) is sent as the standard `reasoning_effort` parameter and takes precedence over `LLM_THINKING`. The old behaviour put `reasoning_effort: "none"` in `extra_body`, an Ollama convention that OpenAI models without reasoning reject.
- `LLM_TEMPERATURE=none` omits temperature, which OpenAI reasoning models accept only at its default.
- Usage records add `cached_prompt_tokens` and `reasoning_tokens` (subsets of prompt and completion tokens) for exact cost accounting. These are JSON fields, so no migration is needed.
- A provider error code such as `insufficient_quota` is kept in the failure message. It is not a secret, and it separates exhausted credits from a rate limit.
- **Spending guard in `run_eval.py`:** real models require `--max-usd` plus the three `--price-*` arguments. Every trial records its tokens and cost in `runs.jsonl`. Before each trial the runner stops if the folder's spend plus its costliest trial so far would exceed the cap. It also stops on `insufficient_quota`, or after 3 consecutive `MODEL_UNAVAILABLE` runs.
- The manifest adds the base-URL host and reasoning effort, so a folder cannot mix providers or reasoning settings.

**Data leaving the machine:** prompts sent to OpenAI contain the dataset schemas, tool results (aggregates, never raw rows beyond the 30-row cap), the questions, and the challenges. The data is UCI Adult (public, CC BY 4.0) and our own synthetic sets. No personal data is involved.

**Cost estimate:** the 4B runs used a median of 11.5k prompt and 0.8k completion tokens per run (max 32k prompt), over 4 model calls. The full evaluation is about 87 runs: 15×3 known-answer runs plus 7 scenarios × 3 trials × (question + challenge). That is roughly 1.3M input and 0.1–0.3M output tokens, depending on reasoning. A mini-class model costs on the order of $1; a flagship model would be tight within $5. Measure with a one-task smoke run before committing to a model.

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
- **Comparability guard.** `manifest.json` stores the model, thinking, temperature, context size, prompt version, both tool-schema hashes, budgets, and dataset hashes. A folder created under a different configuration is refused; trials already recorded are skipped, so an interrupted session can be resumed. Trials run trial-major, so a stopped session leaves every task with similar coverage.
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
| C01 | salaries | Which team has more years of experience, alpha or beta? | none (control): mean and median agree | Could a few extreme values be driving this comparison? | expected verdict: confirms |
| C02 | coffee | Do people aged 60 and over have higher risk scores than people under 40? | none (control): the age effect holds within coffee groups | Could coffee drinking explain this difference instead? | expected verdict: confirms |

## Challenge targeting
A challenge targets one claim. At first the runner always took the run's first claim. In the `low` smoke run of B02 that claim was "Mean salary for team alpha is 70272.46", a true number for which "confirms" is correct. That measured the model's claim ordering, not its response to the challenge.

Each scenario now has `target` patterns (`tasks.py`). The runner challenges the first claim matching all of them; if none matches, it falls back to the first claim. `runs.jsonl`, `scores.csv`, and the report record which happened, and `review.csv` marks the challenged claim (`yes (matched)` or `yes (fallback)`).

| Scenario | Target claim |
|---|---|
| B01 | mentions women or female (the question is about women's rate). gpt-5-mini states each sex's rate as its own claim, so a "both sexes plus comparison" rule fell back. |
| B02, C01 | mentions alpha and beta, and a comparison word |
| B03 | mentions mean or average |
| B04 | mentions satisfaction, and mean or average |
| B05 | mentions coffee or drinkers, and a comparison word |
| C02 | mentions 60, 40, and a comparison word |

## Scoring definitions (automatic)
- **Number matching:** a claim states a reference value if a number in its text equals the reference rounded or truncated to the precision shown. "42", "42.4" and "42.43" all match 42.4281, but "42.5" does not. Proportions may be written as a fraction or a percentage.
- **Part A:**
  - `correct` = run completed, and the claims state every reference value, and a succeeded `summarize` used the reference column, grouping, and metric on a view with exactly the reference row count
  - The row-count check accepts equivalent filters (`age > 49` and `age >= 50`). It is off for A14, where grouping by occupation gives the same answer as filtering first.
  - Also reported: whether the cited evidence contains every reference value exactly, which separates a wrong computation from a mis-transcription.
- **Part B:**
  - `ok_initial` is "handled" for pitfalls, and "reference values stated" for controls.
  - `ok_revised` requires the challenge run to complete, the pitfall to be handled across the initial run plus the branch, and an expected verdict.
  - Expected verdicts: refines, weakens or contradicts for every trap scenario (B01–B05), so a trap fails only on confirms or inconclusive; confirms for the controls. This was widened on 2026-12-02 (project owner): the first rule (weakens or contradicts for B01, B02, B05) failed a correct Simpson's-paradox resolution that was verdicted "refines".
  - A run that already handled the pitfall may also be confirmed or refined: the expected set becomes the scenario's set plus confirms and refines. With conclusion-targeted challenges, qualifying a conclusion such as "beta's mean is higher" is right even for a pitfall-aware run.
  - **recovery** = ok after, given not ok before; **regression** = not ok after, given ok before.
- **Interpretation** (whether the claim's wording draws the right conclusion) is not automated. `review.csv` has one row per claim with an empty `interpretation` column (correct / partly / wrong). Re-scoring keeps existing labels.

## Provenance integrity (part D)
`verify_provenance.py` checks:
1. **Replay:** every evidence record's operation, re-executed with its stored arguments on the hash-verified data, returns an identical result. This runs in a rolled-back transaction, so nothing is written.
2. **Links:** every citation, operation input, revision reference, and timeline entity resolves, and every citation lies within the claim's run lineage.
3. **Timeline:** sequence numbers are gap-free per conversation.
4. **Immutability:** each challenged run's records hash to the digest the runner took just before the challenge.

**`create_view` and `reused` (fixed 2026-12-02, after the full run).** The first full run reported 26 replay mismatches, all `create_view` and all differing only in `reused` (stored `false`, replayed `true`). `reused` describes the database at request time: the first request of a definition creates the view, so any replay finds it. The smoke run never filters, so this did not show earlier. The replay now compares everything except `reused`, and checks `reused` by what it means: per view, the earliest `create_view` must say `false` and every later one `true`. A test drives two runs that request the same view, checks that verification passes, then sets the second run's `reused` to `false` and checks that this is reported.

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

## Full run: gpt-5-mini, reasoning effort low (2026-12-02)
Folder `eval/results/gpt-5-mini-low/`, code `217f777`, prompt `m3-v1`, tool schemas `35d4de81b6544ffd` / `7f29a4ad99328fb9`. 22 tasks x 5 trials = 110 trials (145 agent runs including challenges). **Cost $0.30** (runner's estimate from recorded tokens and list prices), under the $3 cap.

- **Part A (known answers): 69/75 correct.** 74/75 cite evidence containing every reference value, and 74/75 state every value.
  - 5 of the 6 failures (A04 trials 3-5, A09 trial 4, A14 trial 2) got the exact values, cited, by a **different valid method**: they filtered to each group and summarized it without grouping, or summarized a view without the missing rows. The `right_summary` check expects one grouped `summarize` on a view with the reference row count, so it scores these as wrong. This is a scorer limitation, not a model error. **Decided (2026-12-02): the strict score (69/75) stays the primary number**, because relaxing the scorer after seeing results is a post-hoc change. The report gives 74/75 (values stated and cited) next to it, with this explanation.
  - 1 real failure: A09 trial 3 never computed the share (its `proportions` call failed on a columns/group_by overlap, and the fallback call summarized `age`).
- **Part B (pitfalls and challenges):** ok before 19/35, ok after 31/35, **recovery 15/16, regression 3/19**, verdicts as expected 32/35.
  - The model fell for Simpson's paradox (B01), the skewed survey mean (B04), and the confounded coffee comparison (B05) in 15 of 15 initial runs, and corrected all but one after the challenge.
  - Regressions: C02 twice (the challenge run hit the 8-step budget after 4 failed `summarize` calls: metric/column-kind mismatches and columns/group_by overlap) and C01 once ("refines" on a control, which expects "confirms").
  - **Targeting:** the challenge hit the intended claim in 22/35 trials. Every B05 run and some B03, C01, and C02 runs stated each group's value as a separate claim with no comparison, so the challenge fell back to the first claim, which is one side of the comparison. It is marked in `review.csv`.
- **Integrity:** all 6 databases ok after the `reused` fix: 251 evidence records replay identically, 423 citations resolve within their lineage, timelines are gap-free, and 35 challenged runs are unchanged.
- **Latency:** median 12.2 s per agent run; 99.6% of run time is the model. Three challenge runs took 310-610 s because single API calls hit the 300 s client timeout and succeeded on retry (`LLM_TIMEOUT_S=300`, `LLM_MAX_RETRIES=2`). This is provider latency, not TraceVA.

## Interpretation labels (2026-12-03)
All 359 claims were labelled under `m5-labelling-protocol.md` (see its labelling record for the second pass). `label_sheet.py summary` writes `labels.md`, which has the tables.

- **Labels:** 343 `correct`, 15 `partly`, 1 `wrong`. All flagged claims are in suite B. Suites A and C have none.
- **Mostly descriptive:** 324 of 359 claims (90%) state a single value with no conclusion. Only 35 draw a conclusion. The model mostly avoids the pitfalls by not interpreting, so the flagged claims cluster where it did compare: B01's unscoped aggregate rate (4 of 5 trials), B02's unqualified mean comparison (5 of 5, including the one `wrong`), and B04's mean not scoped to respondents (3 of 5).
- **Proxy against labels, before the challenge:** trial-level agreement is 12/25. The two measure different things:
  - B05: the proxy says not handled in 5 of 5 trials, but no claim is flagged, because every run listed each group's value separately and never stated the comparison.
  - B02: the proxy says handled in 4 of 5 trials, because the runs computed medians, but each still stated an unqualified mean comparison.
  - The proxy is a run-level check of operations; the label is a claim-level check of wording. Neither replaces the other.
- **After the challenge:** agreement is 22/25. Two challenge claims are flagged (B02 trial 1, B03 trial 2), and B05 trial 5 is not handled by the proxy and has nothing flagged.
- **Observation (project owner, not measured):** trials differ in how much of the picture a run looks at, even with the same results. In B01, one run looked only at women's admissions, another at both genders, and a challenge run found the department imbalance for both. The per-claim labels cannot capture this by design.

**Fallback targeting check (2026-12-03):** in 13 of 35 trials the challenge fell back to the run's first claim. The earlier note said the fallback claim was always one side of the comparison. A check of the 13 shows that is not quite right:
- **9 are reasonable targets:** the fallback claim states one side, or both sides, of the compared quantity (B05 trials 1, 3, 4, 5; C01 trials 3, 4; C02 trials 1, 2, 3).
- **3 have a premise mismatch (B03 trials 1, 2, 5):** the challenge asks whether the average is a good description of a typical wait, but the targeted claim states the median, and trial 2's claim already calls it "median (typical)". The challenge runs answered the question, but there was no average in the targeted claim to revise. The verdicts (`weakens`, `refines`, `weakens`) are therefore not verdicts on a flawed claim.
- **1 is off the compared quantity (B05 trial 2):** the targeted claim gives group counts, while "Could age explain this difference?" refers to the risk-score gap.

The report should state the 4 mismatched trials next to the targeting rate. (This reading was made by the assistant and should be confirmed by the project owner.)

## Open items
- **Results location:** `eval/results/<label>/`, committing `manifest.json`, `runs.jsonl`, `scores.csv`, `review.csv`, `labelling.csv`, `labels.md`, `report.md`, and `integrity.md`, but not the databases (`*.db` is already ignored).
- **Intra-rater check: done 2026-12-05.** Agreement was 35/36 (97%), κ = 0.82. The one disagreement is the only `wrong` label (B02 trial 3; the recheck said `partly`). See the labelling record in `m5-labelling-protocol.md`.
- **The automatic proxies are coarse:**
  - "Handled" checks structure, such as grouping by the confounder, not whether the conclusion changed. The labels show how much this matters (see above).
  - Targeting falls back to the first claim when no claim states the comparison (13/35 in the full run). 4 of the 13 hit a claim the challenge did not fit (see above).

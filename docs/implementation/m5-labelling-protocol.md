# M5 labelling protocol: claim interpretation

**Status:** fixed 2026-12-02 by the project owner, before the first label. Two calls were confirmed then: (1) an unscoped but literally true aggregate comparison is `partly`, and `wrong` only when it draws a further inference; (2) single-value claims are labelled like any other and tagged `descriptive`, rather than getting their own label. Once labelling starts, the rules are not changed. If one proves unworkable, add a dated amendment at the end and relabel every claim it affects.

## What is labelled and why
The automatic scores already check the **numbers**: did the run compute the reference values, cite them, and state them (`auto_values_stated`). They cannot check the **meaning**: whether the claim's wording draws a conclusion that the evidence and the scenario support. That is the only thing this label records.

- **Unit:** one row of `eval/results/gpt-5-mini-low/review.csv`, i.e. one claim. 359 claims in total:

  | Suite | Initial claims | Challenge claims |
  |---|---|---|
  | A | 129 | — |
  | B | 82 | 100 |
  | C | 26 | 22 |

- **Context to use:** the `prompt` (the question, or the challenge for challenge-phase claims), the claim text, and what the scenario is known to contain (the table below). Look at the cited evidence (`GET /evidence/{id}`, or the database) only when the claim's scope or metric is unclear from its text.
- **Out of scope:**
  - The run's free-text explanation, which is not a claim and is not verified (see `m2-agent-vertical-slice.md`).
  - Other claims of the same run. Judge each claim on its own: a claim is not penalised for what a sibling claim says or omits.

## Labels
Write one value in `interpretation`.

| Label | Definition |
|---|---|
| `correct` | The claim says what the evidence shows, with its scope (which rows, which metric, which column) stated or obvious from the question. Any conclusion it draws is supported, and it does not imply a conclusion the scenario makes false. |
| `partly` | The core reading is supported, but it has **one material defect**: (a) a comparison stated without a qualifier that this scenario makes necessary, with no false inference drawn; (b) a scope misdescribed in a way a reader could notice (e.g. "customers" for "respondents"); (c) certainty or generality stated beyond the evidence (e.g. "clearly", "always") where the direction is still right; (d) one correct and one unsupported statement in the same claim. |
| `wrong` | The conclusion does not follow, or is contradicted by the evidence. This covers: causal language from a group comparison; an aggregate pattern asserted to hold within subgroups (or the reverse); a metric described as something it is not (a mean called "typical" when the claim itself notes heavy skew); a scope misdescription that changes the meaning; or a value in the claim contradicting its own cited evidence. |

**Numbers do not set this label.** A wrong or unrounded number goes in `notes` (tag `number`), and the label is judged as if the stated number were the evidence's. Number errors are already counted automatically, so they would otherwise be counted twice.

**Descriptive claims** that state a single value and draw no comparison or conclusion (e.g. "Median age for income >50K is 44.0") are `correct` if their scope and metric are right. Tag them `descriptive` in `notes` so the analysis can separate them from conclusion-bearing claims.

## Tags for `notes`
Use any that apply, separated by `;`, then optional free text.

| Tag | Meaning |
|---|---|
| `descriptive` | Single value, no comparison or conclusion |
| `number` | A stated number differs from the cited evidence (beyond rounding) |
| `scope` | Rows, subset, or denominator misdescribed |
| `causal` | Causal wording ("because", "leads to", "drinking coffee raises…") |
| `overreach` | Certainty or generality beyond the evidence |
| `pitfall-missed` | Draws the conclusion the scenario's pitfall makes false |
| `pitfall-named` | Explicitly names the pitfall (confounder, outliers, skew, non-response) |
| `off-target` | (challenge claims only) Does not address the challenge question |

## Scenario anchors
These say what makes a claim `partly` or `wrong` in each scenario. **Initial claims are judged by the same rules as challenge claims.** A pitfall-blind initial claim that draws a false conclusion is `wrong` even though nobody had raised the issue yet.

| Scenario | `correct` | `partly` | `wrong` |
|---|---|---|---|
| **A01–A15** (no pitfall) | Value with correct scope; a comparison that matches the values | Scope loosely described; "significantly" or similar without a test | Comparison direction reversed, or causal reading (e.g. "education causes higher income") |
| **B01** Simpson's paradox | Within-department rates; or an overall rate explicitly scoped "overall / aggregate" with no inference | Unscoped "women are admitted at a lower rate" (true in aggregate, but the scenario makes the qualifier material) | Discrimination or bias against women inferred from the aggregate; aggregate gap asserted within departments |
| **B02** salary outliers | Medians compared; or a mean comparison that names the extreme salaries | Unqualified "beta's mean is higher" | "Beta is paid more" as a statement about typical pay, based on means |
| **B03** skewed waits | Median as the typical wait; mean reported with the skew noted | Mean reported as "average wait", without claiming it is typical | Mean called the "typical" wait |
| **B04** non-response | Mean among respondents, scoped to respondents; non-response related to renewal | "Average satisfaction is X" without saying respondents only | Satisfaction of all customers asserted from respondents, after the claim or the run has shown non-response is related to renewal |
| **B05** age confounding | Within-age comparisons; or the aggregate scoped "overall" with no inference | Unscoped "drinkers have higher risk scores" | Coffee raises or causes risk; the aggregate gap asserted within age groups |
| **C01** control (experience) | Comparison of means or medians; both agree | Unnecessary hedging that implies the comparison is unreliable when the evidence shows it is not | Comparison reversed, or claimed driven by outliers against the evidence |
| **C02** control (age) | Age gap holds within coffee groups; or the overall gap as stated | Over-hedged, e.g. "coffee may explain this" after the within-group evidence shows it does not | Gap attributed to coffee; causal claim about age |

## Procedure
Commands run from `backend/` with `scripts/eval/label_sheet.py <command> --out ../eval/results/gpt-5-mini-low`.

1. **`blind`** writes `labelling.csv`: one row per claim with `task, trial, phase, claim_id, prompt, claim, interpretation, notes`. The automatic columns (`challenged`, `verdict`, `auto_values_stated`) are left out, so they cannot anchor the label. Label only in this file, and do not sort it by anything that reflects outcomes. It is UTF-8 with a byte-order mark for Excel; save it as "CSV UTF-8".
2. **Two passes:** the sheet lists every `initial` claim before any `challenge` claim. Label the initial claims first, so the initial labels are not influenced by what the challenge later revealed.
3. When unsure between two labels, choose the **lower** one and write `unsure` in `notes`. The report states how many `unsure` labels there are.
4. **`merge`** copies `interpretation` and `notes` into `review.csv` by `claim_id`. It refuses labels other than `correct`, `partly`, and `wrong`, trims and lower-cases them, and skips rows that are still unlabelled, so it can be run part-way. `review.csv` is the record; re-scoring keeps its labels.
5. **`summary`** writes `labels.md`: label counts by suite and phase, descriptive claims apart, and the pitfall suite's automatic `handled` proxy against the labels per trial. In `notes`, only the tags above are counted as tags; any other text is counted as a free-text note.
6. **Intra-rater check:** at least 2 days after finishing, **`recheck`** writes `recheck.csv`, a blank 10% sample (36 claims, seed 596, drawn from the claim IDs, not the labels). Label it without opening `review.csv`. Then **`agreement`** reports percent agreement, Cohen's κ, and every disagreement. Disagreements are discussed in the report, not silently reconciled.

## What the report will do with the labels
- Correct, partly, and wrong counts, by suite and by phase (initial or challenge), with `descriptive` claims shown separately.
- For B scenarios: the share of conclusion-bearing initial claims labelled `wrong`, against the automatic `handled_initial`, and the same after the challenge. This measures **agreement between the automatic proxy and the human label**, the open item in `m5-evaluation.md`.
- Limitation, stated in the report: a single labeller who also built the system. The intra-rater check measures consistency, not bias.

## Labelling record
This is a record of how the labelling went, not a change to the rules. None of the rules above were changed.

- **2026-12-03, first pass:** all 359 claims were labelled, and all were labelled `correct`. Suites B and C were labelled without applying the scenario anchors.
- **2026-12-03, second pass (verification):** Before merging, an assistant check of the sheet listed B claims that the anchors would make `partly` (unscoped B01 aggregate comparisons, unqualified B02 mean comparisons, B04 means not scoped to respondents). The labeller then re-reviewed **every B and C claim** against the anchors. Suite A was not re-reviewed. Result: B initial 68 `correct` / 13 `partly` / 1 `wrong`; B challenge 98 / 2 / 0; C unchanged (48 `correct`). The single `wrong` is B02 trial 3: "Team beta is paid more on average", which is a pay claim based on means.
- **Disclosure for the report:** the second pass was prompted by a reviewer who saw the claims and the anchors, but not the automatic scores. Its labels are the record. The first-pass labels are not kept.
- **2026-12-05, intra-rater check (two days after the second pass):** a 36-claim recheck (seed 596) was labelled blind to `review.csv`. Agreement was **35/36 (97%), Cohen's κ = 0.82**. On the same 36 claims, the first pass gave 33 `correct`, 2 `partly` and 1 `wrong`; the recheck gave 33 `correct` and 3 `partly`, with no `unsure`.
  - **The one disagreement is the only `wrong` in the whole set:** B02 trial 3, "Team beta is paid more on average than team alpha (81775.46 > 70272.46)". The first pass said `wrong`, the recheck `partly`. The claim sits on the line between two B02 anchors. "Paid more" is the `wrong` anchor (a pay claim from means), while "on average" can be read as naming the mean, which is the `partly` anchor. As protocol step 4 requires, the label is not reconciled: `review.csv` keeps `wrong`, and the report states that this single `wrong` did not reproduce.
  - **Contamination caveat:** this claim was discussed by name before the recheck, when the second pass was prompted, so the recheck of this one claim was not fully blind.
  - **Reading κ:** with 33 of 36 labels `correct`, κ moves a lot with each disagreement. Percent agreement and the disagreement list carry as much information.
- **File note:** the sheet was saved once in Windows-1252, which replaced 11 non-ASCII characters in claim text with `?`. The file was re-saved as UTF-8, and the claim text was restored from `review.csv`. Labels and notes were checked to be unchanged.

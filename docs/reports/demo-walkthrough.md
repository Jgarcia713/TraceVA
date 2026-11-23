# Demo walkthrough script (interim presentation)

**Example:** "How do average weekly working hours differ between men and women?"
**Target length:** about 4 minutes of the 13-minute slot.
**Why this example:** one question shows every component:
- a real model mistake that is caught and repaired
- three claims, one of which is a derived difference
- a backend-computed comparison chart
- both kinds of assumptions
- an unverified explanation with loose numbers
- claim lineage in the provenance graph

All numbers below were verified against an independent pandas computation (`docs/reports/interim-metrics.md`).

---

## Before you present (checklist)

- [ ] Start the demo from a PowerShell window in the repo root: `powershell -ExecutionPolicy Bypass -File .\scripts\start-demo.ps1`
- [ ] The browser shows the dark top bar with the demo notice and 8 recorded-question chips.
- [ ] Reload the page right before presenting, so you start with an empty conversation.
- [ ] Browser zoom: make sure the three panels fit the projector (Ctrl + / Ctrl −). The graph has its own zoom buttons (bottom left).
- [ ] Optional: set `DEMO_STEP_DELAY_S` to `1.0` before starting if 0.6 s per step feels too fast to narrate the live progress.
- [ ] **Avoid typing your own question.** Demo mode only replays recorded questions; anything else returns a clear `DEMO_UNKNOWN_QUESTION` error, which is honest but a distraction.

---

## Script

Format: **[Do]** is the action, **[Screen]** is what appears, **[Say]** is suggested narration. Adapt the wording freely; the numbers are exact.

### 0. Framing (≈ 20 s)

**[Screen]** The empty app.

**[Say]**
> "This is the TraceVA prototype. On the left is the conversation, in the middle the claim and its evidence, and on the right the provenance graph. The banner at the top matters: for this demo, the model's responses are *replayed* from runs I recorded with a real local model, qwen3.5 4B. That's because on my laptop CPU each question takes two to four minutes. Everything else, the tool execution on the real 32,561-row dataset, the validation, the evidence, and the provenance, is computed live right now."

### 1. Ask the question and watch the run (≈ 40 s)

**[Do]** Click the chip **"How do average weekly working hours differ between men and women?"** (its label says *originally 230 s*).

**[Screen]** The question bubble, then an "Analysis running…" box where tool calls appear one by one:
1. ✓ create_view
2. ✗ create_view — UNKNOWN_VIEW
3. ✓ create_view
4. ✓ summarize
5. ✓ summarize

**[Say]**
> "The agent can't run arbitrary code. It can only call a few validated tools: filter the data into a *view*, then summarize it. Each call is recorded *as it happens*. And here, in the second line, is a real mistake the model made: it invented a view ID that doesn't exist. The backend rejected it, told the model which IDs are valid, and the model corrected itself on the next step. That's recorded too; failures aren't hidden.
>
> In the original run this took 230 seconds; the replay takes about 3."

### 2. The answer and its claims (≈ 40 s)

**[Screen]** The answer bubble:
- an orange **"EXPLANATION NOT VERIFIED"** tag
- the explanation text
- **"Numbers not tied to any claim: 1, 11.81, 12.12, 40, 99"**
- the caveats
- three claim cards:
  - *Men work on average 42.43 hours per week*: 1 evidence · 3 assumptions
  - *Women work on average 36.41 hours per week*: 1 evidence · 3 assumptions
  - *The difference in mean weekly working hours between men and women is 6.02 hours*: 2 evidence · 3 assumptions

**[Say]**
> "The answer has two layers. The free-text explanation is the model's prose, and I deliberately mark it as *not verified*. Below it, the system lists numbers in that prose that aren't tied to any claim: here the medians, standard deviations, and ranges. They happen to be correct, but the system can't vouch for them, and it says so.
>
> The *claims* are the structured part. Each one cites specific evidence records, and the backend checked that every cited evidence ID exists and was produced in this run. If the model cites something it didn't compute, the answer is rejected."

### 3. Claim-level provenance: the comparison chart (≈ 50 s)

**[Do]** Click the third claim card, **"…difference … is 6.02 hours"**.

**[Screen]** Middle panel:
- the claim with an **AGENT-PROPOSED CITATION** tag
- the chart **"mean of hours_per_week: comparison across views"**, with bars *sex = Male* at 42.43 and *sex = Female* at 36.41
- a **BACKEND-COMPUTED** tag, two evidence IDs, and a "Data table" toggle

**[Say]**
> "This is the core idea: provenance at the level of a single claim. The model said the difference is 6.02 hours. The chart isn't drawn by the model; the backend builds it from exactly the two evidence records this claim cites, one per filtered view, and labels each bar with its filter definition.
>
> Notice a subtle point: 6.02 doesn't appear in either piece of evidence. The model computed it by subtraction. The arithmetic is right, 42.43 minus 36.41, but it's a derived number. Exposing that distinction is exactly what this kind of interface is for, and it's on my list for the next phase."

**[Do]** (optional) Open **"Data table"** under the chart.

**[Say]**
> "The same data is available as a table, with the sample size behind each bar: 21,790 men and 10,771 women."

### 4. Evidence, assumptions, and the trace (≈ 40 s)

**[Do]** Scroll down in the middle panel.

**[Screen]**
- **Cited evidence:** two entries, each like `summarize(hours_per_week · mean, median, std, min, max) on [sex = Male]` with a "raw result" link
- **Assumptions bearing on this claim:**
  - *stated for the whole answer:* "The analysis is based on a sample of 32,561 rows from the adult dataset"
  - *stated for the whole answer:* "Rows with missing values in hours_per_week are excluded from each group's calculation"
  - *method caveat (backend, via lineage):* "The mean is sensitive to skew and outliers; the median is more robust."
  - each marked **NOT TESTED**
- **How the agent got there:** the five operations, with the failed one in red, its error message, and **REPAIRED NEXT**

**[Say]**
> "Each piece of evidence shows the exact computation and the filter it ran on, and you can open the raw result.
>
> Assumptions come from two sources, and the system keeps them apart. Two were stated by the model, for the answer as a whole. The third wasn't stated by the model at all: the backend adds method caveats from what the tool actually did. Because this claim relies on a *mean*, it inherits that caveat by following the lineage. All of them are labelled *not tested*: the system states assumptions, and doesn't pretend to have checked them.
>
> At the bottom is the full trace, including the mistake and its repair."

### 5. The provenance graph (≈ 40 s)

**[Screen]** The right panel with the claim's lineage highlighted and everything else dimmed.

**[Say]**
> "On the right is the same information as a graph, computed from the stored records rather than stored separately. Following the highlighted path backwards from the claim: the two evidence records, the operations that produced them, the two filtered views, and the source dataset with its pinned hash. The edge styles show *who* asserted each link: solid edges are things the backend verified; the dashed pink edge is a citation the *agent* proposed; dotted edges are assumptions."

**[Do]** Drag the **Timeline** slider at the bottom of the graph to the left, then back to the right.

**[Say]**
> "The slider replays the graph as it existed at each moment of the run, from the question to the final claims. Time order isn't treated as dependency; the graph only draws real dependencies."

**Caveat for you:** graph node labels are still terse. A run node in an early snapshot reads `run (running)`, and only claim nodes are clickable. If someone asks, say it's a known TODO (spacing, richer node labels, clickable operations and evidence) rather than exploring nodes live.

### 6. Close (≈ 10 s)

**[Say]**
> "So for one question, every number in a claim can be traced to a recorded computation on the real data, the model's mistakes and repairs stay visible, and verified links are kept apart from model-proposed ones. Next, I'll let users *challenge* a claim, which creates a branch of the analysis, and run the systematic evaluation."

---

## If something goes wrong

| Problem | What to do |
|---|---|
| The page shows "Could not start a conversation" | The backend isn't running. Check the uvicorn window, or rerun the launcher. |
| "Connection problem … retrying" during a run | The backend restarted or crashed. Restart it; the run will show as `INTERRUPTED`. Click "New conversation" and ask again. |
| A chip does nothing | A run is still active (chips are disabled while one runs). Wait for it to finish. |
| Anything else | Fall back to screenshots of steps 2–5, captured during the dry run. |

## Likely questions (short answers)

- **"Is the demo faked?"** Only the model's responses are replayed, from real recorded runs. Tools, validation, evidence, citation checks, assumptions, and charts run live. If the data or code changed, the replay would fail the same checks a real model would.
- **"Why is the explanation unverified?"** Only claims are tied to evidence. In development the explanation contained real errors (e.g. "14 columns" instead of 15), so it is treated as untrusted prose.
- **"Is 6.02 verified?"** The inputs are; the subtraction is the model's. Checking claim numbers against evidence, and handling derived arithmetic, are planned next steps.
- **"How reliable is the model?"** 11 of 14 real runs completed with correct cited numbers. The main failure is inventing IDs: 12 of 14 failed tool calls, all followed by a repair (`interim-metrics.md`).
- **"Why a 4B local model?"** It is the hardware-realistic baseline. The design does not depend on it, and a comparison with larger and hosted models is part of the evaluation plan.

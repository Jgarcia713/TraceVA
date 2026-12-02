# M4: challenge branches (2026-12-01)

## Scope
A user can challenge any claim of a completed run. The challenge creates a child run in the same conversation that re-examines the claim, states a required verdict, and may link revised claims to earlier ones. The original run is never modified, and both branches stay inspectable and comparable. Design decisions are in ADR-006.

## Components
- **Backend:**
  - `AgentOrchestrator.start_challenge()` and `ChallengeContext`, with the challenge brief, the lineage citation scope, and revision and verdict persistence
  - `RunManager.submit_challenge()`
  - `app/provenance/compare.py`
  - graph edges `BRANCHES_FROM`, `CHALLENGES`, `VERDICT_ON`, `REVISES`
  - `POST /runs/{id}/challenges` and `GET /runs/{a}/compare/{b}`
  - migration `0006_challenges`
- **Frontend:** "Challenge this claim" form, branch banner (challenge text plus verdict), "Challenges of this run" list with View and Compare, comparison tables (analyses, differing measures, claims with revision links, assumptions), challenge messages marked in the chat. `modern-web-guidance` (forms, required-field feedback, tables) shaped the form and tables:
  - visible label and native `required`
  - `aria-invalid` synced with `:user-invalid`, and an error shown only after interaction
  - submit disabled only while a valid submission is pending, with the reason stated when another run is active
  - server errors in `role="alert"`
  - tables with captions, row and column headers, and focusable scroll regions

## Real-model findings (qwen3.5:4b, CPU, 8k context)
1. **The nested verdict object failed in practice.** The model sent `"verdict": "{\"kind\": ...}"`, a JSON-encoded string. The generic validation error ("Input should be a valid dictionary") gave no repair hint, so at temperature 0 the model resent the identical call. Two steps were lost, and the run then hit `CONTEXT_EXHAUSTED` at step 8.
   - *Fix:* `submit_answer` uses flat `verdict_kind` and `verdict_rationale` fields.
   - *Also:* validation errors now say "you sent a string containing JSON; send the object or array itself" for any tool. The string is still never decoded on the model's behalf.
   - *Rerun:* the challenge completed in 6 steps with no failed calls (351 s).
2. **The verdict judged the literal claim.** Challenge: "Could that difference be driven by outliers? Check whether the medians tell the same story." The model found identical medians (40 vs 40) next to different means (42.43 vs 36.41) and answered `confirms`: the claim was about means, and the means are correct. `refines` would also be defensible, because the medians change how the gap should be read. **M5 rubrics must decide, before any scoring, which verdicts count as correct for each challenge.**
3. **The model recomputed instead of citing the parent evidence it was shown** (inspect, two views, two summaries). The comparison then correctly reports no differing measures, because the replayed analyses are identical. The cost was about 32k prompt tokens, against about 11k for the original question.
4. **Context pressure is higher in challenge runs** (brief plus history plus recomputation). This is input for the Phase 3 freeze: a larger `num_ctx` on the RTX 4070 if VRAM allows, or the compaction deferred in ADR-004.

## Verification
- 205 backend tests (12 M4 tests plus a JSON-string-hint regression test); ruff, mypy, `alembic check`.
- Mutation checks, each caught by the intended test: sibling evidence made citable, the parent claim modified, revision targets not validated, lineage traced in the claim's run only.
- Frontend: `tsc` and `vite build` pass.
- **The UI API sequence** was driven against the real API with a scripted model:
  - ask; challenge (202); a second challenge while running (409); the branch completes with verdict `refines` and a `REVISES` link
  - the parent lists the child
  - compare shows the new median analysis, the new measures, and the new assumption
  - the child graph has all new edge types with the expected origins
- **Not yet done:** a visual browser walkthrough. The Chrome extension stopped responding even on a plain JSON page, so the session could not verify the UI visually.
- **Environment note:** on this Windows machine, `http://localhost:8000` adds about 2.4 s per request (an IPv6 attempt before falling back to IPv4), compared with 0.25 s for `127.0.0.1`. The Vite proxy already targets `127.0.0.1`; scripts and tests should too.

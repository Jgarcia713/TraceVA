# ADR-006: Challenge branches (Milestone 4)

Status: Accepted
Date: 2026-12-01

## Context
The research question asks how users can **challenge and refine** agent conclusions. M4 must turn a user challenge into an immutable child run, record the triggering message, re-examine the claim, link revised claims to the original, and make both branches comparable (brief §8 "Challenge flow", §12 M4). The brief forbids forcing an improvement narrative: a challenge can confirm, weaken, contradict, or be inconclusive. ADR-005 already computes the provenance graph from relational records; M4 should follow the same approach.

## Decisions (confirmed by the project owner)
1. **A required verdict in challenge runs.** In a challenge run, `submit_answer` requires a `verdict` (`confirms | refines | weakens | contradicts | inconclusive`, plus a rationale). It is stored as `revision_verdicts` with origin `agent_proposed`. The prompt and the schema both state that confirming is a valid outcome. *Alternative:* optional per-claim links only, which would leave some branches without any stated relation to the challenged claim and make M5 scoring manual.
2. **Ancestor evidence is citable.** The citation scope of a run is the run plus its ancestors (brief invariant 2). Sibling branches are never in scope. The challenge brief shows the challenged claim's cited evidence (compact results with IDs) and its stated and derived assumptions. *Alternative:* own evidence only, which would force every "confirms" to recompute everything.
3. **Full branching.** Any claim of a completed run can be challenged, including claims made by a challenge run (chains), and the same claim can be challenged several times (siblings). The parent is always the run that owns the challenged claim.

## Design
- **Records:**
  - `revisions` links parent run, child run, challenge message, and target claim; it is written once, when the challenge is submitted.
  - `revision_verdicts` holds one verdict per revision, append-only.
  - `claim_revisions` holds new claim → earlier claim with a `kind`, `agent_proposed`.
  - CHECK constraints fix the verdict and revision-kind vocabulary. The parent run and its claims are never modified.
- **Optional per-claim links:** a claim in a challenge run may name `revises_claim_id` together with a `revision_kind`. The target must be a claim of the lineage; otherwise the call fails with `INVALID_REVISION`, which the model can repair.
- **Events:** `CHALLENGE_SUBMITTED` (the challenge message), `BRANCH_CREATED` (the revision), `VERDICT_RECORDED` (the verdict).
- **Graph (computed):**
  - `BRANCHES_FROM` (child run → parent run) and `CHALLENGES` (challenge message → claim), both `backend_verified`
  - `VERDICT_ON` (verdict → claim) and `REVISES` (claim → claim), both `agent_proposed`
  - evidence nodes cited from ancestor runs, and the child branches of a run
- **Lineage traversal for derived caveats** follows each operation within its own run. A claim citing parent evidence therefore keeps the parent's caveats (for example, missing rows excluded by a filter), while a view reused from an unrelated run still contributes nothing.
- **Compare** (`GET /runs/{a}/compare/{b}`) is computed on read and deterministic, so no `changes_json` is stored. It reports:
  - the lineage relation, the challenge, and the verdict
  - analyses executed by each run, with views identified by their filter definition
  - measures from `summarize` evidence (changed, new in the branch, only in the original)
  - claims with `REVISES` links
  - assumptions by text

  It lists differences and does not judge which run is right.
- **API:** `POST /runs/{id}/challenges` returns 202 and follows the one-active-run rule. `RunDetail` gains `branch`, `children`, and per-claim `revises`. Error codes: 404 `UNKNOWN_RUN` / `UNKNOWN_CLAIM`, 422 `CLAIM_NOT_IN_RUN`, 409 `RUN_NOT_COMPLETED` / `CONVERSATION_BUSY`.

## Consequences
- Challenge runs have their own tool-schema hash (`tool_schema_hash(challenge=True)`); both hashes belong in M5 metadata.
- A verdict is the model's interpretation. M5 must score it against ground truth, never treat it as one.
- Demo replay replays recorded challenges only (Phase 5, 2026-12-03): the same claim, in a run replayed from the recorded parent, with the exact recorded text. Anything else gets 422 `DEMO_UNKNOWN_CHALLENGE`. See `docs/implementation/demo-prototype.md`.

## Verification
- `tests/integration/test_challenges.py`: branch creation with the parent snapshot unchanged (brief §10D), confirm via parent evidence, weaken with new evidence and a `REVISES` link, required verdict, sibling evidence rejected, chained challenge citing a grandparent, revision targets validated, error paths, a deterministic compare, and the HTTP flow (215 backend tests in total after both review rounds below).
- Mutation checks, each caught by the intended test: sibling evidence made citable, the parent claim modified by a challenge, revision targets not validated, and lineage traced in the claim's run only.

## Implementation notes (as built, 2026-12-01)
- **The verdict is two flat fields**, `verdict_kind` and `verdict_rationale`, not the nested `verdict` object named in decision 1. In a real run, qwen3.5:4b sent the nested object as a JSON-encoded string and could not repair it from the generic error. The decision itself (a required, agent-proposed verdict) is unchanged. Validation errors now also name that specific mistake for every tool, without decoding the value on the model's behalf.
- **Code review of the M4 branch: 6 findings, all fixed with regression tests.**
  - Compare keys views by dataset as well as filters; previously every dataset's root view was "all rows" and measures of different datasets merged.
  - `revises` links carry the owning `run_id`, so the UI opens the right ancestor.
  - `run()` takes the challenge and event context from the `PendingRun`, so any orchestrator instance can execute it.
  - A claim that revises the challenged claim must use the same kind as the verdict (`INVALID_REVISION`), so the record cannot hold contradictory agent-stated relations.
  - The parent run's branch list is refreshed after a challenge starts and after it ends.
  - This note replaces the nested-verdict wording.
- **Second review of the M4 branch: 7 findings, all fixed with regression tests.**
  - `ClaimOut.cited_operations` lists the operation behind each cited evidence, including evidence from ancestor runs, which the UI previously labelled "?".
  - **Demo (replay) mode rejects challenges up front** with `DEMO_CHALLENGES_UNAVAILABLE`, and the UI says so instead of showing the form. Replaying recorded challenges (ancestor-ID remapping) is Phase 5 work. *(Superseded 2026-12-03: recorded challenges now replay; see Consequences.)*
  - Graph snapshots show parent and child run status as of the snapshot.
  - The invalid-citation hint lists at most 20 IDs (this run plus the evidence shown in the brief), with `valid_count`.
  - The follow-up history describes a challenge turn as `Challenge of the claim "...": <text> (verdict: X)`.
  - A failed branch shows "no verdict (run failed)" instead of "no verdict yet".
  - Numbers in a verdict rationale that quote the challenged claim are no longer flagged as unverified.

# Frontend layout experiment (Phase 5 demo, 2026-12-05)

**Status:** built on the branch `frontend-layout-experiment`, from `main` at `2fe8f7c`. Each stage was confirmed by the project owner before its commit. Merged into `main` on 2026-12-05, after a final code review, at the project owner's request.

## Why
In the demo, the chat and the claim inspector read well, but the provenance graph was still hard to follow (see `graph-rework.md`). The main cause was space: the three panels got roughly equal widths, and the graph needs much more. The project owner also wanted to collapse the chat while digging into results, and to group the recorded demo questions by dataset.

**Decisions by the project owner:**
- collapsible panels plus layout presets, with no new dependency;
- a dataset menu that both filters the demo questions and scopes new questions to that dataset;
- for graph readability, try both a compact graph and a step list.

**Reference systems:**
- **IDE side bars** (VS Code): a panel folds into a labelled strip and reopens with a click.
- **VisTrails' version tree:** it hides intermediate versions to manage clutter. This is the basis for compact mode.
- **Agent trace viewers** (LangSmith, Arize Phoenix): an ordered list of steps beside a details panel, which they treat as the main reading. This is the basis for the Steps tab.
- **Data Formulator 2** (CHI 2025): history lives in a separate panel that can be expanded.
- **RaivenTracks** (2026 preprint): branching provenance for conversational visualization. Its authors list node labelling and scalability as open problems, the same ones this experiment addresses.

## What was built
Commits on the branch, in order: `274a7e5`, `9cd49eb`, `77f74b1`, `954acd8`.

### 1. Collapsible panels and layout modes (`274a7e5`)
- **Presets:** the top bar offers Overview (all three panels), Results focus (chat hidden) and Graph focus (chat and inspector hidden).
- **Source of truth:** the state is two booleans, `chatOpen` and `inspectorOpen`. A preset sets both, and the highlighted preset is derived by matching them, so reopening panels one by one lands back on Overview.
- **Hiding a panel:** each panel has a Hide button. A hidden panel becomes a 40 px strip with a vertical label (`components/PanelChrome.tsx`). Keyboard focus moves to the strip on hide and back to the Hide button on reopen.
- **Graph refit:** the graph remounts and refits whenever a panel opens or closes, because `layoutKey` is part of React Flow's key. The `measured` size cache from `graph-rework.md` is kept.
- **Claim details:** whenever the inspector is hidden, a claim's details dock to the right of the graph, with a link back. This replaces the earlier "Expand graph" toggle.

### 2. Dataset menu and dataset scope (`9cd49eb`, with review fixes in `77f74b1`)
**Backend:**
- **Scoping a question:** `POST /conversations/{id}/messages` takes an optional `dataset_id`. The model's context then lists only that dataset.
- **What is recorded:** a scoped run records `dataset_scope` (sorted source IDs) in its config. Unscoped configs are unchanged, so every evaluation run is unaffected.
- **Errors:**
  - **404 `UNKNOWN_SOURCE`:** an unknown `dataset_id`.
  - **409 `DATASET_SCOPE_CHANGED`:** the conversation's earlier runs used another scope. Earlier turns are part of the model's history and name that scope's view IDs, so mixing scopes in one conversation would let them leak.
- **Challenges:** a challenge branch inherits only an explicit `dataset_scope`, so a branch of an unscoped run still sees every registered dataset. If a scoped dataset is no longer registered, the challenge is refused with **422 `DATASET_UNAVAILABLE`**.
- **Demo entries:** each `GET /demo` question and challenge carries the `dataset` it was recorded on.
- **Replay:** a recording made on another dataset is rejected up front (**422 `DEMO_UNKNOWN_QUESTION`**: "recorded on X; select that dataset"), because its recorded IDs could not be mapped.
- **What scope is not:** it shapes the model's context and is enforced per conversation. It is not access control: the tools still accept any registered view or source ID.

**Frontend:**
- **The menu:** a Dataset menu in the top bar lists the registered datasets with row counts. The default is the first dataset with recorded questions in demo mode, otherwise `adult`.
- **Switching:** picking a dataset starts a new conversation. The scope changes only once that conversation exists, so a failed switch never pairs the old conversation with the new scope.
- **Loading:** asking is disabled until the dataset list has loaded.
- **Demo questions:** only the chosen dataset's recorded questions are shown.
- **Demo notice:** shortened to one line that expands on click.

**No "All datasets" option.** Every question is scoped, which matches the evaluation conditions (one dataset per database). Live mode therefore cannot ask a question that spans datasets. The backend still supports unscoped questions, so the option could be added in the frontend alone.

### 3. Compact graph mode (`77f74b1`)
`compactGraph()` in `frontend/src/graphView.ts` is a pure function over the backend's graph. The Compact checkbox is on by default. It hides views and this run's evidence, and contracts the paths through them:
- **Citations:** operation → evidence → claim becomes one operation → claim edge, with the citation's own origin. The schema allows one evidence per operation (`evidence.operation_id` is unique), so two different citations are never merged into one edge.
- **Inputs:** operation → view becomes operation → the operation that produced the view, or, following the view's ancestry, the dataset. A run then reads dataset → create_view → summarize → claim.
- **Kept:** evidence cited from an earlier run. No operation in this graph produced it, so hiding it would erase the branch's citation.
- **Focus:** lineage is still traced on the full graph, and only its visible part is drawn, so focus means the same in both modes. Focus applies only to a node that is drawn.

### 4. Steps tab (`954acd8`)
The graph panel has a Graph | Steps switch. `stepList()` (`graphView.ts`) and `components/StepList.tsx` show the run as a list:
- **Question:** the question or challenge text.
- **Tool calls:** in event order, each with a number, tool name and arguments. A failed call is marked with its error code, plus "repaired next" when a later call of the same tool succeeded (the inspector's rule). Each call lists the claims its evidence supports.
- **Answer:** each claim with what it cites (steps, evidence from the earlier run, or nothing).
- **Verdict:** a branch's agent-stated verdict.

The list is built from the graph, so it follows the timeline slider. Selecting a step opens the existing details panel. Selecting a claim also selects it in the inspector.

## Verification
- **Backend:**
  - 329 tests pass, against 319 before. The new tests are in `tests/integration/test_dataset_scope.py`: a scoped run sees only its dataset; an unscoped run sees all of them and records no scope; an unknown or empty scope is rejected with no run created; a challenge keeps its parent's scope; a challenge is refused when its scoped dataset is gone; a conversation keeps one scope; replay rejects a recording outside the scope; the API path.
  - `test_replay.py` also checks the `dataset` field on `/demo`.
  - Ruff and mypy pass.
- **Frontend:** `tsc` and `vite build` pass. The frontend has no test runner, and adding one would be a new dependency.
- **Compact mode, checked on real graphs:** I imported `compactGraph` in the browser through Vite and ran it on all 23 completed runs in the demo database. No view or this-run evidence node remains. No edge is left dangling. No citation is dropped or changed from backend-verified to agent-proposed. Every operation that read data keeps an input edge. Graphs shrink by about 30% (typically 23 nodes / 23 edges → 16 / 14).
- **Browser walkthrough** (replay mode, Claude in Chrome):
  - cycled the three layout modes, with the graph refitting each time;
  - hid panels and reopened them from their strips, by mouse and by keyboard;
  - switched datasets and saw the demo questions filter;
  - ran the salaries question and its recorded challenge, scoped end to end (the branch graph's only dataset is salaries);
  - got 409 `DATASET_SCOPE_CHANGED` through the API;
  - toggled compact mode;
  - saw a failed and repaired step and a branch's verdict in the Steps tab.

  No console errors.

## Code reviews
- **First review (Stages 1–2): 9 findings.**
  - **Fixed (6):**
    - replay of a recording made on another dataset;
    - a challenge whose dataset is gone;
    - an empty scope;
    - the dataset-switch race;
    - a misplaced comment;
    - the API change missing from `docs/architecture.md`.
  - **Not changed (3):**
    - **Two findings on part D scoring:** substring matching of category answers, and exact matching in the evidence check. A rescore with word boundaries changed no run, the exact match can only miss an answer, and the weakness is recorded in `m5-databench.md` on `main`.
    - **Recordings that saw several datasets have no `dataset`.** None exist in the catalog.
- **Second review (Stages 1–3): 7 findings.**
  - **Fixed (5):**
    - a conversation can no longer switch scope;
    - challenges inherit only an explicit scope;
    - asking waits for the dataset list;
    - focus ignores hidden nodes;
    - keyboard focus follows a panel when it is hidden or reopened.
  - **Not a bug (1):** an operation→claim edge "merging" a verified and an unverified citation. It cannot happen, because an operation has one evidence. The misleading "strongest origin" code was removed.
  - **Not changed (1):** the part D substring note again.

- **Final review before the merge: 7 findings.**
  - **Fixed (3):**
    - an unknown `dataset_id` in a scoped conversation now gets 404 `UNKNOWN_SOURCE` instead of 409;
    - the replay error now also says the dataset must be registered;
    - the question placeholder no longer suggests an Adult question for other datasets.
  - **Not changed (4):**
    - the part D substring note, and recordings with no `dataset` (both above);
    - `tasks.py` re-reads a table for every reference computation: a speed issue in evaluation code;
    - `databench.py` `cell()` could JSON-quote numpy scalars: frozen evaluation code, and it did not happen, since every converted table passed the round-trip check and all 20 references equal the gold answers.

## Known limitations
- **Looping "reads" arrows:** they point against the left-to-right layout, as in the full graph.
- **Steps rows do not expand inline:** the docked details panel shows a step's full details instead.
- **No frontend tests:** the compact contraction was checked against real graphs in the browser, not by an automated suite.

# Phase 2: provenance graph rework (2026-12-01)

## Why
At the interim presentation (2026-12-01), the provenance graph was the part of the interface the audience found hardest to interpret and work through. The known problems (see "Provenance graph TODO" in `demo-prototype.md`):
- crowded fixed-column layout with overlapping edge labels
- uninformative node labels
- only claims were clickable
- no legend for node colours
- no indication of which run was shown

M4 added branches, verdicts, and revisions, which made the graph denser still.

## What changed
- **The backend owns node descriptions** (`backend/app/provenance/describe.py`). Every node gets a `label` (what it is, in context, e.g. "Challenged claim", "Evidence · earlier run", "Method caveat (not tested)") and a `subtitle` (its specific content). Examples:
  - evidence: `mean hours_per_week: Male 44.47, Female 38.56`
  - view: `workclass ≠ Private (8,529 rows)`
  - operation: `hours_per_week · median · by sex on workclass ≠ Private`
  - run: the question or challenge plus status, marked "(at this point)" in snapshots where it differs from the current status

  The frontend's duplicated label logic and fixed columns are gone.
- **Layered layout** with `@dagrejs/dagre` 3.1.3 (pinned; built-in types; chosen over elkjs for size and synchronous layout), left to right in data-flow order. Edges whose direction runs against the data flow (citations read, derived-from, branches) are reversed for ranking only.
- **Readable by default:**
  - The view fits the **focused node's lineage**, usually a horizontal chain, rather than the whole graph; the fit control still shows everything.
  - "Expand graph" gives the graph the inspector's column.
  - Messages are hidden by default (the chat shows them), and caveats can be hidden too.
- **Every node is clickable:**
  - Clicking highlights its upstream lineage and opens a details panel: arguments, status and error for operations; filters and rows for views; source and test status for caveats; the agent-proposed label for verdicts; "Open this run" for parent and child runs.
  - Evidence shows its backend chart and raw result.
  - Claims still open in the inspector; while expanded, they show in the panel with a way back.
- **Orientation:**
  - a legend of node kinds (only those present) and edge origins
  - a run header naming the run, or saying "as of event N: this run had not started yet"
  - edge labels in plain words ("cited by", "produced", "revises"), shown only on hover or along the focused lineage
- **Accessibility:** nodes are keyboard-focusable buttons named "label: subtitle"; the toggles are labelled checkboxes; the expand button uses `aria-pressed`; the lineage animation honours `prefers-reduced-motion`.

## Verification
- Backend: 218 tests, including description unit tests (`tests/unit/test_describe.py`); the existing graph tests are unchanged and pass.
- Frontend: `tsc` and `vite build` pass.
- **Browser (Chrome, scripted model, real API):**
  - the question and challenge flow
  - the expanded graph framing the claim lineage `Dataset → All rows → View (workclass ≠ Private, 8,529 rows) → summarize → Evidence (medians) + Evidence · earlier run (means) → Claim`, with the stated caveat
  - an evidence node opening its chart
  - the snapshot header before the run started
  - no console errors

  Two layout bugs found and fixed during this walkthrough: the initial fit ran before nodes were measured, and expanding the panel did not refit.

## Code review (2026-12-01): 10 findings, all fixed
- **Viewport stability:** the lineage fit is keyed on a stable string of node IDs, so hovering an edge or a live-run poll no longer re-frames the view and undoes the user's pan or zoom. Layout moved into its own memo, so hovering does not recompute it.
- **Focus persistence:** the focused claim's highlight survives switching runs and scrubbing the timeline. Focus is derived during render instead of being cleared while the node is absent.
- **Keyboard:** Enter or Space on a focused node opens its details. React Flow only selects the node internally, so the key is routed to the same handler as a click.
- **Nodes are not draggable:** positions come from the layout, and the previous `nodesDraggable` setting had no effect anyway.
- **Description accuracy:** a share cut by the size cap, or in an empty group, shows "n/a", not "0%". "+N more" counts groups cut by the summarize cap. Small values keep their significant digits (0.004, not 0). List filter values are formatted like the frontend (now `workclass in [A, B]`; see the second review).
- **Legend:** lists only kinds on the canvas; messages are one entry with their own colour.
- **Efficiency:** only nodes kept by a snapshot are described. Placeholder labels set while building nodes are overwritten; they remain in `graph.py` as fallbacks.
- **Verified:** 219 backend tests. Browser: hovering keeps the viewport, Enter on a tool-call node opens its details, and the claim highlight persists after switching to the original run; no console errors.

## Second code review (2026-12-01): 7 findings, all fixed
- **Compare identity no longer depends on a display string.** Two different list filters could render to the same label, so their measures were paired as "the same". A view's identity is now its source plus the canonical filter JSON. The label stays display-only and is carried as `view` beside `view_definition`. Regression test: `test_compare_identity_is_the_definition_not_the_label`.
- **List filters display as `w in [A, B]`** on both the backend and the frontend. The earlier comment claiming they already matched was wrong.
- **Evidence subtitles choose the measure across all groups.** An empty first group (n = 0) no longer hides the mean of the others, and a missing value shows "n/a".
- **Prefetch of run questions and challenge-message IDs** in `describe.py`, replacing per-node lookups. Measured on a real challenge graph, the query count was 26 both with and without prefetch, because the other records were already in the session's identity map. The change is kept for larger graphs, but it gave no measurable saving here.
- **Re-selecting the same claim re-focuses the graph.** App bumps a `claimFocusNonce` on every claim selection, and the focus effect depends on it.
- **Clicking a claim node keeps the timeline snapshot.** Only selections from the chat or the inspector return to the live view.
- **Live polls no longer remount or re-frame against the user.** The ReactFlow key no longer includes the node count. Node-count growth re-fits only until the user pans or zooms (`onMoveStart` with an event), and the flag resets on a new run or a new focus.
- **Verified:** 221 backend tests, ruff, mypy; `tsc` and `vite build`. Browser (scripted model, real API):
  - zooming during a live run kept the viewport as the graph grew from 10 to 12 nodes
  - an untouched run re-fit on every growth step
  - claim, then Dataset node, then the same claim card returned focus to the claim
  - clicking the claim node at event 24 of 25 kept the snapshot
  - no console errors

## Fix (2026-12-03): graph blank after the focus changes
Found during the Phase 5 demo walkthrough. After a challenge branch opened, the graph panel was empty, although the API returned all nodes. Every node was in the DOM with `visibility: hidden`.

- **Cause:** the `nodes` memo rebuilds every node object whenever focus or edge hover changes, and the nodes are controlled without `onNodesChange`. In `@xyflow/react` 12.3.6, `adoptUserNodes` treats a node object it has not seen as unmeasured unless the object carries `measured`. It resets the size and handle bounds, and the node stays hidden until its next resize, which never comes, because the DOM size did not change. A focus change after mount, such as the challenged claim becoming focused in a new branch, hid the whole graph. Earlier walkthroughs focused the claim before the graph mounted, so they did not hit this.
- **Fix:** `onNodesChange` records React Flow's `dimensions` changes in a ref, and rebuilt nodes pass them back as `measured`. The nodes stay controlled and non-draggable.
- **Verified in the browser:** the same flow shows all 18 nodes and 12 edges, with none hidden, and fit view frames the branch. `tsc` and `vite build` pass.
- **Not covered by automated tests:** there are no frontend tests in this project.

## Known limitations
- Evidence cited from an ancestor run appears without that run's operations, so its lineage stops at the evidence node, which is labelled "earlier run".
- With many nodes, the full overview is still small at the default panel width; the lineage fit and "Expand graph" are the intended reading modes.
- **Follow-up (2026-12-05, branch `frontend-layout-experiment`):** layout modes replace "Expand graph", and a compact mode and a Steps tab were added. See `frontend-layout.md`.
- **Resolved (2026-12-01): Vite upgraded to clear the dev-server advisories.** `npm audit` had reported 2 advisories, against vite 5.4.11 and esbuild. Several Vite advisories cover versions up to 6.4.3 (Windows `server.fs.deny` bypasses, `launch-editor` issues), so npm's suggested 5.4.21 would not have cleared them.
  - **Chosen:** `vite` 7.3.8 and `@vitejs/plugin-react` 5.2.0, both pinned exactly; this keeps the existing esbuild/Rollup pipeline.
  - **Rejected:** Vite 8, which moves to the Rolldown bundler; judged too large a change this close to the deadline (project owner's decision).
  - **Requirement:** Node `^20.19.0 || >=22.12.0`; the dev laptop runs 20.19.2.
  - **Verified:** `npm audit` reports 0 vulnerabilities; `tsc` and `vite build` pass, with bundle sizes unchanged (main JS 405 → 401 kB; Plotly still a lazy 1.1 MB chunk); the dev-server proxy works; a browser walkthrough (question, Plotly chart, challenge, expanded graph, evidence details chart) showed no console errors.

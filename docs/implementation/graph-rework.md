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

## Known limitations
- Evidence cited from an ancestor run appears without that run's operations, so its lineage stops at the evidence node, which is labelled "earlier run".
- With many nodes, the full overview is still small at the default panel width; the lineage fit and "Expand graph" are the intended reading modes.
- `npm audit` reports two dev-server advisories (vite 5.4.11 / esbuild) affecting only `vite` dev mode. Fixing them needs a major Vite upgrade, which is not yet done.

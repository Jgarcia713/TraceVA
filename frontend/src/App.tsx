import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  type ChartSpec,
  type ChildBranchOut,
  type DatasetSummary,
  type DemoInfo,
  type GraphOut,
  type MessageOut,
  type RunComparison,
  type RunDetail,
} from "./api";
import { ChatPanel } from "./components/ChatPanel";
import { ClaimInspector } from "./components/ClaimInspector";
import { CollapseButton, Rail } from "./components/PanelChrome";
import { ProvenanceGraph } from "./components/ProvenanceGraph";

const POLL_MS = 600;

// Layout presets (the panel open/closed state is the source of truth; a preset sets it).
type Mode = "overview" | "graph" | "results";
const MODES: { mode: Mode; label: string; chat: boolean; inspector: boolean }[] = [
  { mode: "overview", label: "Overview", chat: true, inspector: true },
  { mode: "results", label: "Results focus", chat: false, inspector: true },
  { mode: "graph", label: "Graph focus", chat: false, inspector: false },
];
const MAX_POLL_DELAY_MS = 8000;
const MAX_POLL_FAILURES = 10; // about a minute of retries with backoff
const RETRY_PREFIX = "Connection problem";

function errorMessage(e: unknown): string {
  return e instanceof ApiError ? `${e.body.code}: ${e.body.message}` : e instanceof Error ? e.message : String(e);
}

/** Default dataset: in demo mode the first one with recorded questions, else Adult, else the first. */
function defaultDataset(datasets: DatasetSummary[], demo: DemoInfo | null): DatasetSummary | undefined {
  const recorded = new Set(demo?.enabled ? demo.questions.map((q) => q.dataset) : []);
  return datasets.find((d) => recorded.has(d.name)) ?? datasets.find((d) => d.name === "adult") ?? datasets[0];
}

export function App() {
  const [demo, setDemo] = useState<DemoInfo | null>(null);
  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [datasetId, setDatasetId] = useState<string | null>(null);
  // Asking waits for the dataset list, so a first question cannot go out unscoped.
  const [datasetsLoaded, setDatasetsLoaded] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageOut[]>([]);
  const [runs, setRuns] = useState<Record<string, RunDetail>>({});
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedClaimId, setSelectedClaimId] = useState<string | null>(null);
  const [graph, setGraph] = useState<GraphOut | null>(null);
  const [atSequence, setAtSequence] = useState<number | null>(null);
  const [charts, setCharts] = useState<ChartSpec[] | null>(null);
  const [comparison, setComparison] = useState<RunComparison | null>(null);
  const [chatOpen, setChatOpen] = useState(true);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const applyMode = (mode: Mode) => {
    const preset = MODES.find((m) => m.mode === mode)!;
    setChatOpen(preset.chat);
    setInspectorOpen(preset.inspector);
  };
  const currentMode = MODES.find((m) => m.chat === chatOpen && m.inspector === inspectorOpen)?.mode ?? null;
  // Bumped on every claim selection, so re-selecting the same claim re-focuses the graph.
  const [claimFocusNonce, setClaimFocusNonce] = useState(0);
  const [error, setError] = useState<string | null>(null);
  // Single polite live region for meaningful completions (not "loading" states).
  const [announcement, setAnnouncement] = useState("");

  // The poll loop must see the *current* selection, not the one captured when it started.
  const selectedRunRef = useRef<string | null>(null);
  useEffect(() => {
    selectedRunRef.current = selectedRunId;
  }, [selectedRunId]);

  // `dataset` (a source ID) switches the scope only once the new conversation exists,
  // so a failed switch leaves the old conversation and its scope together.
  const startConversation = useCallback(async (dataset?: string) => {
    try {
      const conversation = await api.createConversation();
      if (dataset !== undefined) setDatasetId(dataset);
      setConversationId(conversation.id);
      setMessages([]);
      setRuns({});
      setSelectedRunId(null);
      setSelectedClaimId(null);
      setGraph(null);
      setCharts(null);
      setComparison(null);
      setError(null);
    } catch (e) {
      setError(`Could not start a conversation (${errorMessage(e)}). Is the backend running?`);
    }
  }, []);

  const initialized = useRef(false);
  useEffect(() => {
    if (initialized.current) return; // StrictMode runs effects twice in development
    initialized.current = true;
    const demoInfo = api.demo().catch(() => null);
    void demoInfo.then(setDemo);
    Promise.all([api.datasets(), demoInfo])
      .then(([list, info]) => {
        setDatasets(list);
        setDatasetId(defaultDataset(list, info)?.id ?? null);
      })
      .catch(() => setDatasets([]))
      .finally(() => setDatasetsLoaded(true));
    void startConversation();
  }, [startConversation]);

  const refreshMessages = useCallback(async (conversation: string) => {
    setMessages((await api.messages(conversation)).items);
  }, []);

  // Poll the active run until it finishes. Network errors are retried with backoff
  // instead of silently stopping (which would leave the UI busy forever).
  useEffect(() => {
    if (!activeRunId || !conversationId) return;
    let cancelled = false;
    let timer: number | undefined;
    let failures = 0;
    const schedule = (ms: number) => {
      timer = window.setTimeout(() => void tick(), ms);
    };
    const tick = async () => {
      try {
        const run = await api.run(activeRunId);
        if (cancelled) return;
        setRuns((r) => ({ ...r, [run.id]: run }));
        if (selectedRunRef.current === run.id) {
          // Only the run being viewed may replace the graph.
          const live = await api.graph(run.id);
          if (!cancelled && selectedRunRef.current === run.id) setGraph(live);
        }
        if (failures > 0) setError((prev) => (prev?.startsWith(RETRY_PREFIX) ? null : prev));
        failures = 0;
        if (run.status === "running") {
          schedule(POLL_MS);
          return;
        }
        setActiveRunId(null);
        if (run.branch) {
          // Not tied to this poll's lifetime: clearing activeRunId ends the effect before
          // the refreshed parent arrives, and its children list must still update.
          const parentId = run.branch.parent_run_id;
          api
            .run(parentId)
            .then((parent) => setRuns((r) => ({ ...r, [parent.id]: parent })))
            .catch(() => undefined);
        }
        setAnnouncement(
          run.status === "completed"
            ? `Answer ready with ${run.claims.length} claim${run.claims.length === 1 ? "" : "s"}.`
            : `Analysis failed: ${run.error?.code ?? "unknown error"}.`,
        );
        if (selectedRunRef.current === run.id) setSelectedClaimId(run.claims[0]?.id ?? null);
        if (run.branch && run.status === "completed")
          setAnnouncement(`Challenge finished: the agent's verdict is ${run.branch.verdict?.kind ?? "missing"}.`);
        try {
          await refreshMessages(conversationId);
        } catch (e) {
          setError(`Could not refresh messages (${errorMessage(e)}).`);
        }
      } catch (e) {
        if (cancelled) return;
        failures += 1;
        if (failures >= MAX_POLL_FAILURES) {
          setActiveRunId(null);
          setError(`Lost contact with the backend while a run was active (${errorMessage(e)}). Reload to see its final status.`);
          return;
        }
        setError(`${RETRY_PREFIX} (${errorMessage(e)}); retrying…`);
        schedule(Math.min(POLL_MS * 2 ** failures, MAX_POLL_DELAY_MS));
      }
    };
    void tick();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [activeRunId, conversationId, refreshMessages]);

  // Selected run (not the live one): its graph, at a snapshot if the slider is moved.
  useEffect(() => {
    if (!selectedRunId || activeRunId === selectedRunId) return;
    let cancelled = false; // ignore responses for a selection the user already left
    api
      .graph(selectedRunId, atSequence ?? undefined)
      .then((g) => !cancelled && setGraph(g))
      .catch(() => !cancelled && setGraph(null));
    return () => {
      cancelled = true;
    };
  }, [selectedRunId, atSequence, activeRunId]);

  // Selected claim: its charts (backend chart specs from the cited evidence).
  useEffect(() => {
    setCharts(null);
    if (!selectedClaimId) return;
    let cancelled = false;
    api
      .claimCharts(selectedClaimId)
      .then((r) => !cancelled && setCharts(r.charts))
      .catch(() => !cancelled && setCharts([]));
    return () => {
      cancelled = true;
    };
  }, [selectedClaimId]);

  const ask = async (question: string) => {
    if (!conversationId) {
      setError("No conversation yet: the backend may be unavailable. Try “New conversation”.");
      return;
    }
    setError(null);
    let runId: string;
    try {
      runId = (await api.ask(conversationId, question, datasetId ?? undefined)).run_id;
    } catch (e) {
      setError(errorMessage(e));
      return;
    }
    // Start polling first: the run executes on the server whatever happens below.
    setSelectedRunId(runId);
    setSelectedClaimId(null);
    setAtSequence(null);
    setActiveRunId(runId);
    try {
      await refreshMessages(conversationId);
    } catch (e) {
      setError(`Could not refresh messages (${errorMessage(e)}).`);
    }
  };

  const selectClaim = (runId: string, claimId: string, keepSnapshot = false) => {
    setSelectedRunId(runId);
    setSelectedClaimId(claimId);
    setClaimFocusNonce((n) => n + 1);
    if (!keepSnapshot) setAtSequence(null); // inspecting a node in a snapshot keeps it
  };

  const loadRun = useCallback(async (runId: string) => {
    const run = await api.run(runId);
    setRuns((r) => ({ ...r, [run.id]: run }));
    return run;
  }, []);

  // Navigate to another run (a parent or a branch), loading it if needed.
  const selectRun = (runId: string, claimId?: string) => {
    setSelectedRunId(runId);
    setAtSequence(null);
    if (comparison && comparison.run_a !== runId && comparison.run_b !== runId) setComparison(null);
    const known = runs[runId];
    const pick = (run: RunDetail) =>
      setSelectedClaimId(claimId && run.claims.some((c) => c.id === claimId) ? claimId : run.claims[0]?.id ?? null);
    if (known) {
      pick(known);
      void loadRun(runId).catch(() => undefined); // refresh: cached data may be stale
    } else
      loadRun(runId)
        .then(pick)
        .catch((e) => setError(`Could not load run (${errorMessage(e)}).`));
  };

  // A branch's banner names the challenged claim, which lives in the parent run.
  const selectedParentId = selectedRunId ? runs[selectedRunId]?.branch?.parent_run_id : undefined;
  useEffect(() => {
    if (selectedParentId && !runs[selectedParentId]) void loadRun(selectedParentId).catch(() => undefined);
  }, [selectedParentId, runs, loadRun]);

  const challenge = async (claimId: string, text: string) => {
    if (!selectedRunId || !conversationId) return;
    let runId: string;
    try {
      runId = (await api.challenge(selectedRunId, claimId, text)).run_id;
    } catch (e) {
      throw new Error(errorMessage(e)); // shown next to the form
    }
    const parentId = selectedRunId;
    setComparison(null);
    setSelectedRunId(runId);
    setSelectedClaimId(null);
    setAtSequence(null);
    setActiveRunId(runId);
    // The parent now has a running child branch: refresh it so its list is not stale.
    void loadRun(parentId).catch(() => undefined);
    try {
      await refreshMessages(conversationId);
    } catch (e) {
      setError(`Could not refresh messages (${errorMessage(e)}).`);
    }
  };

  const compare = (child: ChildBranchOut) => {
    if (!selectedRunId) return;
    const original = selectedRunId;
    api
      .compare(original, child.run_id)
      .then((c) => selectedRunRef.current === original && setComparison(c))
      .catch((e) => setError(`Could not compare runs (${errorMessage(e)}).`));
  };

  const selectedRun = selectedRunId ? runs[selectedRunId] : null;
  const selectedClaim = selectedRun?.claims.find((c) => c.id === selectedClaimId) ?? null;
  const createdSeqs = graph?.nodes.map((n) => n.created_seq).filter((s): s is number => s !== null) ?? [];
  const sequenceRange: [number, number] | null =
    selectedRun?.last_event_sequence && createdSeqs.length && activeRunId !== selectedRunId
      ? [Math.min(...createdSeqs), selectedRun.last_event_sequence]
      : null;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <h1>TraceVA</h1>
          <span>explainable agentic visual analytics · prototype</span>
        </div>
        {datasets.length > 0 && (
          <label className="dataset-picker">
            <span>Dataset</span>
            <select
              value={datasetId ?? ""}
              disabled={activeRunId !== null}
              onChange={(e) => {
                // A conversation stays on one dataset: switching starts a new one.
                void startConversation(e.target.value);
              }}
            >
              {datasets.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.row_count.toLocaleString()} rows)
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="mode-switch" role="group" aria-label="Layout">
          {MODES.map((m) => (
            <button key={m.mode} type="button" aria-pressed={currentMode === m.mode} onClick={() => applyMode(m.mode)}>
              {m.label}
            </button>
          ))}
        </div>
        {demo?.enabled && (
          <details className="demo-notice">
            <summary>Demo mode: replayed model responses</summary>
            <p>{demo.notice}</p>
          </details>
        )}
      </header>
      <div className="visually-hidden" aria-live="polite">
        {announcement}
      </div>
      <main className={`layout${chatOpen ? "" : " chat-closed"}${inspectorOpen ? "" : " inspector-closed"}`}>
        {!chatOpen && <Rail label="Conversation" controls="chat-panel" onOpen={() => setChatOpen(true)} />}
        <ChatPanel
          id="chat-panel"
          collapsed={!chatOpen}
          onCollapse={() => setChatOpen(false)}
          messages={messages}
          runs={runs}
          activeRunId={activeRunId}
          selectedClaimId={selectedClaimId}
          demo={demo}
          dataset={datasets.find((d) => d.id === datasetId)?.name ?? null}
          ready={datasetsLoaded}
          error={error}
          onAsk={ask}
          onSelectClaim={selectClaim}
          onNewConversation={() => void startConversation()}
        />
        {!inspectorOpen && <Rail label="Claim and evidence" controls="inspector-panel" onOpen={() => setInspectorOpen(true)} />}
        {selectedRun ? (
          <ClaimInspector
            id="inspector-panel"
            collapsed={!inspectorOpen}
            onCollapse={() => setInspectorOpen(false)}
            run={selectedRun}
            parent={selectedRun.branch ? runs[selectedRun.branch.parent_run_id] : undefined}
            claim={selectedClaim}
            charts={charts}
            graph={graph}
            busy={activeRunId !== null}
            demoChallenges={demo?.enabled ? (demo.challenges ?? []) : null}
            comparison={comparison && (comparison.run_a === selectedRun.id || comparison.run_b === selectedRun.id) ? comparison : null}
            onChallenge={challenge}
            onSelectRun={selectRun}
            onCompare={compare}
            onCloseComparison={() => setComparison(null)}
          />
        ) : (
          <section id="inspector-panel" className="panel inspector" hidden={!inspectorOpen}>
            <header className="panel-header">
              <h2>Claim and evidence</h2>
              <CollapseButton label="Claim and evidence" controls="inspector-panel" onCollapse={() => setInspectorOpen(false)} />
            </header>
            <p className="empty">Answers appear here with their charts, evidence, and assumptions.</p>
          </section>
        )}
        <ProvenanceGraph
          graph={graph}
          selectedClaimId={selectedClaimId}
          sequenceRange={sequenceRange}
          atSequence={atSequence}
          onSequence={setAtSequence}
          claimFocusNonce={claimFocusNonce}
          onOpenRun={(id) => selectRun(id)}
          // The canvas remounts (and refits) whenever its column width changes.
          layoutKey={`${chatOpen}:${inspectorOpen}`}
          wide={!inspectorOpen}
          focused={currentMode === "graph"}
          onToggleFocus={() => applyMode(currentMode === "graph" ? "overview" : "graph")}
          onShowInInspector={(id) => {
            setInspectorOpen(true);
            if (selectedRunId) selectClaim(selectedRunId, id);
          }}
          onSelectNode={(id, type) => {
            if (type === "claim" && selectedRunId) {
              const owner = graph?.nodes.find((n) => n.id === id)?.data.run_id;
              if (typeof owner === "string" && owner !== selectedRunId) selectRun(owner, id);
              else selectClaim(selectedRunId, id, true);
            }
          }}
        />
      </main>
    </div>
  );
}


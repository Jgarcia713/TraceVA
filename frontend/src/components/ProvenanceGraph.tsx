import { useEffect, useId, useMemo, useRef, useState } from "react";
import dagre from "@dagrejs/dagre";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeChange,
  type NodeProps,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { api, type ChartSpec, type GraphEdge, type GraphNode, type GraphOut } from "../api";
import { describeFilters, shortId } from "../format";
import { compactGraph } from "../graphView";
import { ChartView } from "./ChartView";
import { StepList } from "./StepList";

// Node colours carry meaning and are explained in the legend (feedback: colours without a
// legend meant nothing). Descriptions (label/subtitle) come from the backend.
const NODE_KINDS: { type: string; name: string; color: string }[] = [
  { type: "source", name: "Dataset", color: "#5b6574" },
  { type: "view", name: "View (row selection)", color: "#2f9e72" },
  { type: "operation", name: "Tool call", color: "#7a5fc9" },
  { type: "evidence", name: "Evidence (computed result)", color: "#e08a2c" },
  { type: "claim", name: "Claim", color: "#b5487f" },
  { type: "assumption", name: "Caveat", color: "#8a8f98" },
  { type: "verdict", name: "Verdict (agent-stated)", color: "#6b3fa0" },
  { type: "run", name: "Run", color: "#3b6fd8" },
  { type: "message", name: "Message (question, challenge, answer)", color: "#0e7490" },
];
const KIND_TYPES: Record<string, string[]> = { message: ["user_message", "assistant_message"] };
const LEGEND = NODE_KINDS.map((k) => ({ ...k, types: KIND_TYPES[k.type] ?? [k.type] }));
const COLOR = Object.fromEntries(LEGEND.flatMap((k) => k.types.map((t) => [t, k.color])));
const EDGE_STYLE: Record<string, { stroke: string; strokeDasharray?: string }> = {
  backend_verified: { stroke: "#5b6574" },
  agent_proposed: { stroke: "#b5487f", strokeDasharray: "6 4" },
  agent_stated: { stroke: "#8a8f98", strokeDasharray: "2 4" },
  method_template: { stroke: "#2f9e72", strokeDasharray: "2 4" },
};
const EDGE_NAMES: Record<string, string> = {
  TRIGGERED: "triggered",
  ANSWERS: "answers",
  CONSUMES: "reads",
  PRODUCES: "produced",
  DERIVED_FROM: "derived from",
  SUPPORTS: "cited by",
  QUALIFIES: "qualifies",
  BRANCHES_FROM: "branches from",
  CHALLENGES: "challenges",
  VERDICT_ON: "verdict on",
  REVISES: "revises",
};
const NODE_W = 180;
const NODE_H = 66;

/** Upstream lineage of a node: what it was computed or cited from (cited evidence,
 *  producing operations, consumed views and their ancestry), plus qualifying caveats. */
export function lineage(graph: GraphOut, start: string): Set<string> {
  const keep = new Set<string>([start]);
  const queue = [start];
  while (queue.length) {
    const id = queue.pop()!;
    const next: string[] = [
      ...graph.edges
        .filter((e) => e.target === id && (e.type === "SUPPORTS" || e.type === "PRODUCES"))
        .map((e) => e.source),
      ...graph.edges
        .filter((e) => e.source === id && (e.type === "CONSUMES" || e.type === "DERIVED_FROM"))
        .map((e) => e.target),
    ];
    for (const n of next) {
      if (!keep.has(n)) {
        keep.add(n);
        queue.push(n);
      }
    }
  }
  for (const e of graph.edges) if (e.type === "QUALIFIES" && keep.has(e.target)) keep.add(e.source);
  return keep;
}

function layout(nodes: GraphNode[], edges: GraphEdge[]): Map<string, { x: number; y: number }> {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 12, ranksep: 44, marginx: 8, marginy: 8 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) g.setNode(n.id, { width: NODE_W, height: NODE_H });
  // Layout follows data flow (left to right); edges pointing "backwards" by convention
  // (citations, caveats, branches) are reversed for ranking only.
  const backwards = new Set(["CONSUMES", "DERIVED_FROM", "ANSWERS", "BRANCHES_FROM", "REVISES"]);
  for (const e of edges) {
    if (backwards.has(e.type)) g.setEdge(e.target, e.source);
    else g.setEdge(e.source, e.target);
  }
  dagre.layout(g);
  const out = new Map<string, { x: number; y: number }>();
  for (const n of nodes) {
    const p = g.node(n.id);
    out.set(n.id, { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 });
  }
  return out;
}

type ProvData = { node: GraphNode; selected: boolean; dim: boolean };

function ProvNode({ data }: NodeProps<Node<ProvData>>) {
  const { node, selected, dim } = data;
  const color = COLOR[node.type] ?? "#999";
  return (
    <div
      className={`prov-node${selected ? " selected" : ""}${dim ? " dim" : ""}`}
      style={{ borderColor: color }}
      title={`${node.label}: ${node.subtitle}`}
    >
      <Handle type="target" position={Position.Left} className="prov-handle" />
      <span className="prov-kind" style={{ background: color }}>
        {node.label}
      </span>
      <span className="prov-subtitle">{node.subtitle}</span>
      <Handle type="source" position={Position.Right} className="prov-handle" />
    </div>
  );
}
const NODE_TYPES = { prov: ProvNode };

interface Props {
  graph: GraphOut | null;
  selectedClaimId: string | null;
  /** Changes on every claim selection, including re-selecting the same claim. */
  claimFocusNonce: number;
  sequenceRange: [number, number] | null;
  atSequence: number | null;
  onSequence: (seq: number | null) => void;
  onSelectNode: (nodeId: string, type: string) => void;
  onOpenRun: (runId: string) => void;
  /** Changes whenever the panel's width changes (panels opened or collapsed). */
  layoutKey: string;
  /** The inspector is hidden: details (claims too) dock to the right of the canvas. */
  wide: boolean;
  /** Graph focus mode is on. */
  focused: boolean;
  onToggleFocus: () => void;
  onShowInInspector: (claimId: string) => void;
}

export function ProvenanceGraph({
  graph,
  selectedClaimId,
  claimFocusNonce,
  sequenceRange,
  atSequence,
  onSequence,
  onSelectNode,
  onOpenRun,
  layoutKey,
  wide,
  focused,
  onToggleFocus,
  onShowInInspector,
}: Props) {
  const [focusId, setFocusId] = useState<string | null>(null);
  const [hoverEdge, setHoverEdge] = useState<string | null>(null);
  // Messages are off by default: the chat shows them, and they add a stacked layer.
  // Compact (on by default) hides views and this run's evidence; see graphView.ts.
  const [show, setShow] = useState({ assumption: true, message: false, compact: true });
  const [flow, setFlow] = useState<ReactFlowInstance<Node<ProvData>, Edge> | null>(null);
  const [tab, setTab] = useState<"graph" | "steps">("graph");
  const ids = { caveats: useId(), messages: useId(), compact: useId(), compactHint: useId() };

  // A newly selected claim (from chat or inspector) becomes the focus.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the nonce is the trigger
  useEffect(() => setFocusId(selectedClaimId), [selectedClaimId, claimFocusNonce]);

  const visible = useMemo(() => {
    if (!graph) return null;
    const base = show.compact ? compactGraph(graph) : graph;
    const hidden = (n: GraphNode) =>
      (!show.assumption && n.type === "assumption") || (!show.message && n.type.endsWith("_message"));
    const nodes = base.nodes.filter((n) => !hidden(n));
    const keep = new Set(nodes.map((n) => n.id));
    return { nodes, edges: base.edges.filter((e) => keep.has(e.source) && keep.has(e.target)) };
  }, [graph, show]);

  // Focus is kept even while it is absent (another run's graph still showing, an earlier
  // snapshot, or a node compact mode or a toggle hides) and takes effect again once the
  // node is drawn.
  const activeFocus = focusId && visible?.nodes.some((n) => n.id === focusId) ? focusId : null;

  // Layout depends only on what is visible, not on hover or focus.
  const positions = useMemo(() => (visible ? layout(visible.nodes, visible.edges) : null), [visible]);
  // Lineage is traced on the full graph, so focus means the same in compact mode; only the
  // visible part of it is drawn.
  const focusSet = useMemo(() => (graph && activeFocus ? lineage(graph, activeFocus) : null), [graph, activeFocus]);

  // Node sizes React Flow has measured. The nodes below are rebuilt whenever focus or hover
  // changes, and React Flow treats a node object it has not seen before as unmeasured
  // unless it carries `measured`: it resets the node's handle bounds and hides it until the
  // next resize, which never comes. Passing the sizes back keeps rebuilt nodes visible.
  // Sizes belong to one React Flow instance (one `flowKey`): a remount or another run's
  // graph starts empty, so a node with the same ID but other content is measured afresh.
  const measured = useRef({ key: "", sizes: new Map<string, { width: number; height: number }>() });
  const flowKey = graph ? `${graph.run_id}:${show.assumption}:${show.message}:${show.compact}:${layoutKey}` : "";
  if (measured.current.key !== flowKey) measured.current = { key: flowKey, sizes: new Map() };
  const onNodesChange = (changes: NodeChange<Node<ProvData>>[]) => {
    for (const c of changes)
      if (c.type === "dimensions" && c.dimensions) measured.current.sizes.set(c.id, c.dimensions);
  };

  const { nodes, edges } = useMemo(() => {
    if (!visible || !positions) return { nodes: [] as Node<ProvData>[], edges: [] as Edge[] };
    const nodes: Node<ProvData>[] = visible.nodes.map((n) => ({
      id: n.id,
      type: "prov",
      position: positions.get(n.id)!,
      measured: measured.current.sizes.get(n.id),
      data: { node: n, selected: n.id === activeFocus, dim: focusSet !== null && !focusSet.has(n.id) },
      ariaLabel: `${n.label}: ${n.subtitle}`,
    }));
    const edges: Edge[] = visible.edges.map((e) => {
      const id = `${e.source}-${e.type}-${e.target}`;
      const highlighted = focusSet !== null && focusSet.has(e.source) && focusSet.has(e.target);
      const labelled = highlighted || hoverEdge === id;
      return {
        id,
        source: e.source,
        target: e.target,
        label: labelled ? EDGE_NAMES[e.type] ?? e.type : undefined,
        labelStyle: { fontSize: 10, fill: "#1f2733" },
        labelBgStyle: { fill: "#ffffff", fillOpacity: 0.9 },
        style: {
          ...(EDGE_STYLE[e.origin] ?? {}),
          strokeWidth: highlighted ? 2.4 : 1.1,
          opacity: focusSet && !highlighted ? 0.15 : 1,
        },
        markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 },
      };
    });
    return { nodes, edges };
  }, [visible, positions, activeFocus, focusSet, hoverEdge]);

  // Frame the focused node's lineage (usually a readable horizontal chain) rather than the
  // whole graph; the Controls' fit button still shows everything. Keyed on a stable string
  // so hovering never re-frames; live-run growth is handled separately below.
  const focusKey = useMemo(() => {
    if (!focusSet || !visible) return "";
    const shown = new Set(visible.nodes.map((n) => n.id));
    return [...focusSet].filter((id) => shown.has(id)).sort().join(",");
  }, [focusSet, visible]);
  const fitOptions = useMemo(
    () => ({ nodes: focusKey ? focusKey.split(",").map((id) => ({ id })) : undefined, padding: 0.12, maxZoom: 1.1 }),
    [focusKey],
  );
  useEffect(() => {
    if (!flow || !focusKey) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = window.setTimeout(() => void flow.fitView({ ...fitOptions, duration: reduce ? 0 : 300 }), 60);
    return () => window.clearTimeout(timer);
  }, [flow, focusKey, fitOptions]);

  // A live run adds nodes: keep them in view, but only until the user pans or zooms.
  const userMoved = useRef(false);
  useEffect(() => {
    userMoved.current = false; // a new run or a new focus is a fresh view
  }, [graph?.run_id, focusKey]);
  const nodeCount = nodes.length;
  const lastCount = useRef(0);
  useEffect(() => {
    const grew = nodeCount > lastCount.current && lastCount.current > 0;
    lastCount.current = nodeCount;
    // Only growth re-fits: the first fit comes from mounting and from the focus effect.
    if (!flow || !grew || userMoved.current) return;
    const timer = window.setTimeout(() => void flow.fitView(fitOptions), 60);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- growth is the trigger here
  }, [flow, nodeCount]);

  const selectNode = (id: string) => {
    const type = graph?.nodes.find((n) => n.id === id)?.type ?? "";
    setFocusId(id);
    onSelectNode(id, type);
  };

  const runNode = graph?.nodes.find((n) => n.id === graph.run_id);
  const focusNode = graph?.nodes.find((n) => n.id === activeFocus) ?? null;
  // Legend lists only kinds that are on the canvas.
  const kindsPresent = LEGEND.filter((k) => visible?.nodes.some((n) => k.types.includes(n.type)));

  return (
    <section className={`panel graph${wide ? " wide" : ""}`}>
      <header className="panel-header graph-header">
        <h2>Provenance graph</h2>
        <div className="view-switch" role="group" aria-label="Show as">
          <button type="button" aria-pressed={tab === "graph"} onClick={() => setTab("graph")}>
            Graph
          </button>
          <button type="button" aria-pressed={tab === "steps"} onClick={() => setTab("steps")}>
            Steps
          </button>
        </div>
        <button type="button" className="link" aria-pressed={focused} onClick={onToggleFocus}>
          {focused ? "Exit graph focus" : "Graph focus"}
        </button>
        {!runNode && graph && atSequence !== null && (
          <p className="graph-run">
            <strong>As of event {atSequence}:</strong> this run had not started yet; showing what existed then.
          </p>
        )}
        {runNode && (
          <p className="graph-run">
            <strong>{runNode.label}:</strong> {runNode.subtitle}
            {atSequence !== null && <span className="badge badge-untested">as of event {atSequence}</span>}
          </p>
        )}
      </header>
      {tab === "graph" && (
      <div className="graph-toolbar">
        <span className="hint">Click any node to inspect it and highlight what it came from.</span>
        <span className="graph-toggles">
          <input
            id={ids.compact}
            type="checkbox"
            checked={show.compact}
            onChange={(e) => setShow((s) => ({ ...s, compact: e.target.checked }))}
            aria-describedby={ids.compactHint}
          />
          <label htmlFor={ids.compact}>Compact</label>
          <span id={ids.compactHint} className="visually-hidden">
            Hides row selections and computed results, linking tool calls directly to the claims they support
          </span>
          <input
            id={ids.caveats}
            type="checkbox"
            checked={show.assumption}
            onChange={(e) => setShow((s) => ({ ...s, assumption: e.target.checked }))}
          />
          <label htmlFor={ids.caveats}>Show caveats</label>
          <input
            id={ids.messages}
            type="checkbox"
            checked={show.message}
            onChange={(e) => setShow((s) => ({ ...s, message: e.target.checked }))}
          />
          <label htmlFor={ids.messages}>Show messages</label>
        </span>
      </div>
      )}
      <div className="graph-body">
      {tab === "steps" ? (
        graph ? (
          <StepList graph={graph} focusId={activeFocus} onSelect={selectNode} />
        ) : (
          <p className="empty step-list">The steps appear when a run starts.</p>
        )
      ) : (
      <div
        className="graph-canvas"
        // React Flow selects a node on Enter/Space but never calls onNodeClick: route the
        // key to the same handler so keyboard users can open details too.
        onKeyDownCapture={(e) => {
          if (e.key !== "Enter" && e.key !== " ") return;
          const id = (e.target as HTMLElement).closest(".react-flow__node")?.getAttribute("data-id");
          if (id) {
            e.preventDefault();
            selectNode(id);
          }
        }}
      >
        {graph ? (
          <ReactFlow
            // Remount when the graph or the panel size changes, so the initial fit is right.
            key={flowKey}
            nodes={nodes}
            edges={edges}
            onNodesChange={onNodesChange}
            nodeTypes={NODE_TYPES}
            fitView
            fitViewOptions={fitOptions}
            minZoom={0.2}
            // Positions come from the layout (controlled nodes): dragging is off.
            nodesDraggable={false}
            nodesConnectable={false}
            onNodeClick={(_, node) => selectNode(node.id)}
            onPaneClick={() => setFocusId(null)}
            onEdgeMouseEnter={(_, edge) => setHoverEdge(edge.id)}
            onEdgeMouseLeave={() => setHoverEdge(null)}
            onInit={setFlow}
            onMoveStart={(event) => {
              if (event) userMoved.current = true; // user pan/zoom (programmatic fits have no event)
            }}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={18} size={1} />
            <Controls showInteractive={false} />
          </ReactFlow>
        ) : (
          <p className="empty">The graph appears when a run starts.</p>
        )}
      </div>
      )}
      {focusNode && (focusNode.type !== "claim" || wide) && (
        <NodeDetails
          node={focusNode}
          onClose={() => setFocusId(null)}
          onOpenRun={onOpenRun}
          onShowInInspector={onShowInInspector}
        />
      )}
      </div>
      {tab === "graph" && (
      <div className="legend" aria-label="Legend">
        {kindsPresent.map((k) => (
          <span key={k.type}>
            <b className="swatch" style={{ background: k.color }} /> {k.name}
          </span>
        ))}
        <span><i className="edge-solid" /> recorded by the backend</span>
        <span><i className="edge-dashed" /> proposed by the agent (citation, verdict, revision)</span>
        <span><i className="edge-dotted" /> caveat (stated or method)</span>
      </div>
      )}
      {sequenceRange && (
        <div className="time-slider">
          <label htmlFor="seq">
            Timeline: event {atSequence ?? sequenceRange[1]} of {sequenceRange[1]}
          </label>
          <input
            id="seq"
            type="range"
            min={sequenceRange[0]}
            max={sequenceRange[1]}
            value={atSequence ?? sequenceRange[1]}
            aria-valuetext={`event ${atSequence ?? sequenceRange[1]} of ${sequenceRange[1]}`}
            onChange={(e) => {
              const value = Number(e.target.value);
              onSequence(value >= sequenceRange[1] ? null : value);
            }}
          />
          <span className="hint">graph as it existed at that moment (time order is not dependency)</span>
        </div>
      )}
    </section>
  );
}

/** Details of a node. Claims normally open in the inspector; while the inspector is
 *  hidden they are shown here with a way back. */
function NodeDetails({
  node,
  onClose,
  onOpenRun,
  onShowInInspector,
}: {
  node: GraphNode;
  onClose: () => void;
  onOpenRun: (id: string) => void;
  onShowInInspector: (id: string) => void;
}) {
  const headingId = useId();
  const [chart, setChart] = useState<ChartSpec | null>(null);
  const [raw, setRaw] = useState<unknown>(null);
  useEffect(() => {
    setChart(null);
    setRaw(null);
    if (node.type !== "evidence") return;
    let cancelled = false;
    api.evidenceChart(node.id).then((c) => !cancelled && setChart(c)).catch(() => undefined);
    api.evidence(node.id).then((e) => !cancelled && setRaw(e.result)).catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [node.id, node.type]);

  const d = node.data;
  const json = (v: unknown) => JSON.stringify(v, null, 2);
  return (
    <section className="node-details" aria-labelledby={headingId}>
      <div className="node-details-head">
        <h3 id={headingId}>{node.label}</h3>
        <button type="button" className="link" onClick={onClose}>
          Close
        </button>
      </div>
      <p className="node-details-subtitle">{node.subtitle}</p>
      <dl className="node-details-list">
        <dt>ID</dt>
        <dd>
          <code>{shortId(node.id)}</code>
        </dd>
        {node.type === "operation" && (
          <>
            <dt>Status</dt>
            <dd>{String(d.status)}</dd>
            {d.error ? (
              <>
                <dt>Error</dt>
                <dd>{json(d.error)}</dd>
              </>
            ) : null}
            <dt>Arguments</dt>
            <dd>
              <pre className="raw">{json(d.args)}</pre>
            </dd>
          </>
        )}
        {node.type === "view" && (
          <>
            <dt>Filters</dt>
            <dd>{describeFilters(d.filters)}</dd>
            <dt>Rows</dt>
            <dd>{String(d.row_count)}</dd>
          </>
        )}
        {node.type === "assumption" && (
          <>
            <dt>Source</dt>
            <dd>{d.source === "method_template" ? "backend method template" : "stated by the agent"}</dd>
            <dt>Status</dt>
            <dd>{String(d.status).replace("_", " ")}</dd>
          </>
        )}
        {node.type === "verdict" && (
          <>
            <dt>Origin</dt>
            <dd>proposed by the agent; not verified</dd>
          </>
        )}
        {node.type === "run" && (
          <>
            <dt>Status</dt>
            <dd>{String(d.status)}</dd>
          </>
        )}
        {node.created_seq !== null && (
          <>
            <dt>Created at</dt>
            <dd>event {node.created_seq}</dd>
          </>
        )}
      </dl>
      {node.type === "claim" && !d.role && (
        <button type="button" className="link" onClick={() => onShowInInspector(node.id)}>
          Show in the inspector (charts, evidence, challenge)
        </button>
      )}
      {node.type === "run" && Boolean(d.role) && (
        <button type="button" className="link" onClick={() => onOpenRun(node.id)}>
          Open this run
        </button>
      )}
      {chart && <ChartView spec={chart} />}
      {raw !== null && (
        <details className="chart-data">
          <summary>Raw result</summary>
          <pre className="raw">{json(raw)}</pre>
        </details>
      )}
    </section>
  );
}

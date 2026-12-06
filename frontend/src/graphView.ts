// Compact view of a provenance graph (frontend layout experiment, docs/implementation/graph-rework.md).
// Pure functions over the backend's GraphOut; nothing here changes what the backend recorded.
import type { GraphEdge, GraphNode, GraphOut } from "./api";

/** Nodes compact mode hides. Evidence cited from an earlier run is kept: no operation in
 *  this graph produced it, so hiding it would drop the branch's citation. */
export function hiddenInCompact(node: GraphNode): boolean {
  return node.type === "view" || (node.type === "evidence" && node.data.role !== "ancestor");
}

/**
 * Hide views and this run's evidence, and contract the paths through them
 * (in the spirit of VisTrails' history view, which hides intermediate versions):
 *  - operation -PRODUCES-> evidence -SUPPORTS-> claim  becomes  operation -SUPPORTS-> claim
 *    with the citation's own origin. An operation has at most one evidence (unique in the
 *    schema), so two different citations are never merged into one edge;
 *  - operation -CONSUMES-> view  becomes  operation -CONSUMES-> the operation that produced
 *    the view, or, following the view's DERIVED_FROM ancestry, the dataset it came from.
 * Every other edge between kept nodes is unchanged.
 */
export function compactGraph(graph: GraphOut): GraphOut {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const hidden = new Set(graph.nodes.filter(hiddenInCompact).map((n) => n.id));
  const isHidden = (id: string) => hidden.has(id);

  const producer = new Map<string, string>(); // view or evidence -> operation that produced it
  const parent = new Map<string, string>(); // view -> parent view or source (DERIVED_FROM)
  for (const e of graph.edges) {
    if (e.type === "PRODUCES") producer.set(e.target, e.source);
    if (e.type === "DERIVED_FROM") parent.set(e.source, e.target);
  }

  /** Nearest kept node upstream of a view: its producing operation, else its ancestry. */
  const upstream = (view: string): string | null => {
    const seen = new Set<string>();
    let current: string | undefined = view;
    while (current && !seen.has(current)) {
      seen.add(current);
      if (!isHidden(current)) return current;
      const op = producer.get(current);
      if (op && byId.has(op) && !isHidden(op)) return op;
      current = parent.get(current);
    }
    return null;
  };

  const out = new Map<string, GraphEdge>();
  const add = (edge: GraphEdge) => {
    if (edge.source === edge.target) return;
    // Several views can resolve to the same upstream node: draw that edge once.
    const key = `${edge.source}|${edge.type}|${edge.target}`;
    if (!out.has(key)) out.set(key, edge);
  };

  for (const e of graph.edges) {
    const sourceHidden = isHidden(e.source);
    const targetHidden = isHidden(e.target);
    if (!sourceHidden && !targetHidden) {
      add(e);
    } else if (e.type === "SUPPORTS" && sourceHidden && !targetHidden) {
      const op = producer.get(e.source);
      if (op && byId.has(op)) add({ ...e, source: op });
    } else if (e.type === "CONSUMES" && !sourceHidden && targetHidden) {
      const target = upstream(e.target);
      if (target) add({ ...e, target });
    }
    // PRODUCES into, and DERIVED_FROM between, hidden nodes are absorbed by the above.
  }

  return { ...graph, nodes: graph.nodes.filter((n) => !isHidden(n.id)), edges: [...out.values()] };
}

/** One tool call in the step list. */
export interface Step {
  node: GraphNode;
  index: number; // 1-based, in event order
  failed: boolean;
  errorCode: string | null;
  /** Failed, and a later call of the same tool succeeded (the inspector's rule). */
  repaired: boolean;
  /** Claims citing this step's evidence. */
  claims: GraphNode[];
}

/** A claim in the answer, with the steps (or earlier-run evidence) it cites. */
export interface AnswerClaim {
  node: GraphNode;
  steps: number[];
  citesEarlierRun: boolean;
}

export interface StepList {
  question: GraphNode | null;
  steps: Step[];
  answer: AnswerClaim[];
  verdict: GraphNode | null;
}

/**
 * The run as an ordered list (trace-viewer style): its question, tool calls by event
 * order, and the claims of its answer. Built from the graph, so it follows the snapshot.
 */
export function stepList(graph: GraphOut): StepList {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const ops = graph.nodes
    .filter((n) => n.type === "operation")
    .sort((a, b) => (a.created_seq ?? Infinity) - (b.created_seq ?? Infinity));
  const evidenceOf = new Map<string, string>(); // evidence -> operation
  for (const e of graph.edges)
    if (e.type === "PRODUCES" && byId.get(e.target)?.type === "evidence") evidenceOf.set(e.target, e.source);
  const index = new Map(ops.map((op, i) => [op.id, i + 1]));

  const citing = new Map<string, GraphNode[]>(); // operation -> claims
  const answer = new Map<string, AnswerClaim>();
  const claims = graph.nodes
    .filter((n) => n.type === "claim" && !n.data.role) // this run's claims, not revised ones
    .sort((a, b) => (a.created_seq ?? Infinity) - (b.created_seq ?? Infinity));
  for (const claim of claims) answer.set(claim.id, { node: claim, steps: [], citesEarlierRun: false });
  for (const e of graph.edges) {
    const entry = answer.get(e.target);
    if (e.type !== "SUPPORTS" || !entry) continue;
    const op = evidenceOf.get(e.source);
    if (op && index.has(op)) {
      entry.steps.push(index.get(op)!);
      citing.set(op, [...(citing.get(op) ?? []), entry.node]);
    } else if (byId.get(e.source)?.data.role === "ancestor") entry.citesEarlierRun = true;
  }

  const steps = ops.map((node, i) => {
    const failed = node.data.status === "failed";
    const error = node.data.error as { code?: string } | null | undefined;
    return {
      node,
      index: i + 1,
      failed,
      errorCode: error?.code ?? null,
      repaired: failed && ops.slice(i + 1).some((o) => o.data.tool === node.data.tool && o.data.status === "succeeded"),
      claims: citing.get(node.id) ?? [],
    };
  });
  for (const entry of answer.values()) entry.steps.sort((a, b) => a - b);
  return {
    question: graph.nodes.find((n) => n.type === "user_message") ?? null,
    steps,
    answer: [...answer.values()],
    verdict: graph.nodes.find((n) => n.type === "verdict") ?? null,
  };
}

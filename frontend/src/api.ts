// Typed client for the TraceVA backend (/api/v1). Types mirror backend/app/schemas/api.py.

export type RunStatus = "running" | "completed" | "failed";

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
  request_id: string;
}

export class ApiError extends Error {
  constructor(public status: number, public body: ApiErrorBody) {
    super(body.message);
  }
}

export interface MessageOut {
  id: string;
  conversation_id: string;
  run_id: string | null;
  role: "user" | "assistant";
  content: string;
  sequence_no: number;
  created_at: string;
  verified: boolean | null;
  unverified_numbers: string[] | null;
}

export interface AssumptionOut {
  id: string;
  text: string;
  source: "agent_stated" | "method_template";
  status: string;
  template_key: string | null;
  scope: "claim" | "answer" | null;
  operations: string[] | null;
}

export type RevisionKind = "confirms" | "refines" | "weakens" | "contradicts" | "inconclusive";

/** The agent's stated relation to a challenged claim (agent-proposed, not verified). */
export interface VerdictOut {
  kind: RevisionKind;
  rationale: string;
  origin: "agent_proposed";
}

export interface BranchOut {
  revision_id: string;
  parent_run_id: string;
  target_claim_id: string;
  challenge_message_id: string;
  verdict: VerdictOut | null;
}

export interface ChildBranchOut {
  run_id: string;
  revision_id: string;
  target_claim_id: string;
  status: RunStatus;
  verdict: VerdictOut | null;
}

export interface ClaimOut {
  id: string;
  sequence_no: number;
  text: string;
  status: string;
  evidence_ids: string[];
  citation_origin: "agent_proposed";
  assumptions: { stated: AssumptionOut[]; derived: AssumptionOut[] };
  revises: { claim_id: string; run_id: string; kind: RevisionKind; origin: "agent_proposed" }[];
  /** The operation behind each cited evidence, from this run or an earlier run (M4). */
  cited_operations: OperationOut[];
}

export interface OperationOut {
  id: string;
  run_id: string;
  sequence_no: number;
  tool_name: string;
  status: "succeeded" | "failed";
  raw_arguments: string;
  args: Record<string, unknown> | null;
  error: { code: string; message: string; details?: Record<string, unknown> } | null;
  input_ids: string[];
  output_ids: string[];
  evidence_id: string | null;
}

export interface RunDetail {
  id: string;
  conversation_id: string;
  parent_run_id: string | null;
  status: RunStatus;
  created_at: string;
  completed_at: string | null;
  error: { code: string; message: string } | null;
  usage: Record<string, number> | null;
  config: { prompt_version?: string; llm?: Record<string, unknown> };
  question: MessageOut | null;
  answer: MessageOut | null;
  operations: OperationOut[];
  claims: ClaimOut[];
  assumptions: AssumptionOut[];
  last_event_sequence: number | null;
  branch: BranchOut | null;
  children: ChildBranchOut[];
}

export interface MethodSignature {
  tool: string;
  view?: string;
  columns?: string[];
  group_by?: string[];
  metrics?: string[];
  filters?: { column: string; op: string; value?: unknown }[];
  source_id?: string;
}

export interface Measure {
  view: string;
  group: string;
  column: string;
  metric: string;
  value?: number;
  n?: number;
  value_a?: number;
  value_b?: number;
}

export interface RunComparison {
  run_a: string;
  run_b: string;
  relation: "same" | "a_is_ancestor" | "b_is_ancestor" | "siblings" | "same_conversation" | "unrelated";
  revision: {
    revision_id: string;
    target_claim_id: string;
    challenge: string | null;
    verdict: VerdictOut | null;
  } | null;
  methods: { only_a: MethodSignature[]; only_b: MethodSignature[]; shared: MethodSignature[] };
  measures: { only_a: Measure[]; only_b: Measure[]; changed: Measure[]; unchanged_count: number };
  claims: {
    a: { id: string; text: string }[];
    b: { id: string; text: string }[];
    revises: { claim_id: string; revised_claim_id: string; kind: RevisionKind }[];
  };
  assumptions: {
    only_a: { text: string; source: string }[];
    only_b: { text: string; source: string }[];
    shared: { text: string; source: string }[];
  };
}

export interface GraphNode {
  id: string;
  type: string;
  /** What the node is, in context (e.g. "Challenged claim"); owned by the backend. */
  label: string;
  /** Its specific content: question, arguments, result, or filter definition. */
  subtitle: string;
  created_seq: number | null;
  data: Record<string, unknown>;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  origin: string;
}

export interface GraphOut {
  run_id: string;
  at_sequence: number | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface ChartSeries {
  name: string;
  x: (string | number | null)[];
  y: (number | null)[];
  n: number[];
}

export interface ChartSpec {
  chart_type: "bar";
  title: string;
  x_label: string;
  y_label: string;
  series: ChartSeries[];
  barmode: "group" | "stack";
  y_format: "number" | "percent";
  evidence_id: string;
  notes: string[];
}

/** A registered dataset (GET /datasets); `id` is the source ID a question can be scoped to. */
export interface DatasetSummary {
  id: string;
  name: string;
  row_count: number;
  root_view_id: string;
}

export interface DemoInfo {
  enabled: boolean;
  notice: string | null;
  questions: {
    question: string;
    /** Registered dataset name the recording used (null if it saw several). */
    dataset: string | null;
    original_model: string;
    prompt_version: string;
    recorded_wall_s: number | null;
    recorded_model_calls: number | null;
    recorded_failed_operations: number | null;
  }[];
  /** Recorded challenges: offered on the claim with `claim_text` in a run started by `question`. */
  challenges: {
    question: string;
    claim_text: string;
    claim_index: number;
    challenge: string;
    original_model: string;
    dataset: string | null;
  }[];
}

export interface EvidenceOut {
  id: string;
  operation_id: string;
  run_id: string;
  tool_name: string;
  result: Record<string, unknown>;
}

const BASE = "/api/v1";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  // A down backend reaches us as the dev proxy's 502/504 with an HTML or empty body:
  // never assume JSON, and never assume the error envelope is present.
  const isJson = response.headers.get("content-type")?.includes("application/json") ?? false;
  const body: unknown = isJson ? await response.json().catch(() => null) : null;
  if (!response.ok) {
    const envelope = (body as { error?: ApiErrorBody } | null)?.error;
    throw new ApiError(
      response.status,
      envelope ?? {
        code: `HTTP_${response.status}`,
        message: response.status >= 502 ? "backend unavailable" : response.statusText || "request failed",
        request_id: "",
      },
    );
  }
  if (body === null) throw new ApiError(response.status, { code: "BAD_RESPONSE", message: "expected JSON", request_id: "" });
  return body as T;
}

export const api = {
  demo: () => request<DemoInfo>("/demo"),
  datasets: () => request<DatasetSummary[]>("/datasets"),
  createConversation: () => request<{ id: string }>("/conversations", { method: "POST" }),
  messages: (conversationId: string) =>
    request<{ items: MessageOut[] }>(`/conversations/${conversationId}/messages?limit=500`),
  /** `datasetId` limits the run to one registered dataset (a source ID). */
  ask: (conversationId: string, content: string, datasetId?: string) =>
    request<{ run_id: string; message_id: string }>(`/conversations/${conversationId}/messages`, {
      method: "POST",
      body: JSON.stringify(datasetId ? { content, dataset_id: datasetId } : { content }),
    }),
  run: (runId: string) => request<RunDetail>(`/runs/${runId}`),
  challenge: (runId: string, targetClaimId: string, content: string) =>
    request<{ run_id: string; message_id: string; revision_id: string }>(`/runs/${runId}/challenges`, {
      method: "POST",
      body: JSON.stringify({ target_claim_id: targetClaimId, content }),
    }),
  compare: (runA: string, runB: string) => request<RunComparison>(`/runs/${runA}/compare/${runB}`),
  graph: (runId: string, atSequence?: number) =>
    request<GraphOut>(
      `/runs/${runId}/graph${atSequence === undefined ? "" : `?at_sequence=${atSequence}`}`,
    ),
  claimCharts: (claimId: string) =>
    request<{ claim_id: string; charts: ChartSpec[] }>(`/claims/${claimId}/charts`),
  evidence: (evidenceId: string) => request<EvidenceOut>(`/evidence/${evidenceId}`),
  evidenceChart: (evidenceId: string) => request<ChartSpec>(`/evidence/${evidenceId}/chart`),
};

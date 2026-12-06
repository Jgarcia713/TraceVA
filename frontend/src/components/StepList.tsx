// The run as an ordered list of steps (graph panel's "Steps" tab). Trace viewers such as
// LangSmith and Phoenix lead with this reading; the graph stays one tab away.
import { useMemo } from "react";
import type { GraphNode, GraphOut } from "../api";
import { stepList } from "../graphView";

interface Props {
  graph: GraphOut;
  focusId: string | null;
  onSelect: (id: string) => void;
}

export function StepList({ graph, focusId, onSelect }: Props) {
  const list = useMemo(() => stepList(graph), [graph]);
  const pick = (node: GraphNode) => (
    <button
      type="button"
      className={`step-claim${focusId === node.id ? " selected" : ""}`}
      aria-pressed={focusId === node.id}
      onClick={() => onSelect(node.id)}
    >
      {node.subtitle || node.label}
    </button>
  );

  return (
    <div className="step-list">
      {list.question && (
        <div className="step-header">
          <span className="step-kind">Question</span>
          <p>{list.question.subtitle || list.question.label}</p>
        </div>
      )}
      {list.steps.length === 0 ? (
        <p className="empty">No tool calls yet.</p>
      ) : (
        <ol className="steps" aria-label="Tool calls in order">
          {list.steps.map((step) => (
            <li key={step.node.id} className={`step${step.failed ? " failed" : ""}${focusId === step.node.id ? " selected" : ""}`}>
              <button
                type="button"
                className="step-main"
                aria-pressed={focusId === step.node.id}
                onClick={() => onSelect(step.node.id)}
              >
                <span className="step-index">{step.index}</span>
                <span className="step-status" aria-label={step.failed ? "failed" : "succeeded"}>
                  {step.failed ? "✗" : "✓"}
                </span>
                <span className="step-text">
                  <span className="step-tool">{String(step.node.data.tool ?? step.node.label)}</span>
                  {/* A failed call's subtitle is its error code, shown just below. */}
                  {step.node.subtitle !== step.errorCode && <span className="step-args">{step.node.subtitle}</span>}
                  {step.failed && (
                    <span className="step-error">
                      {step.errorCode ?? "failed"}
                      {step.repaired && <span className="badge badge-ok">repaired next</span>}
                    </span>
                  )}
                </span>
              </button>
              {step.claims.length > 0 && (
                <div className="step-claims">
                  <span className="step-claims-label">Supports</span>
                  {step.claims.map((c) => (
                    <span key={c.id}>{pick(c)}</span>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ol>
      )}
      {list.answer.length > 0 && (
        <div className="step-header">
          <span className="step-kind">Answer</span>
          <ul className="answer-claims">
            {list.answer.map((a) => (
              <li key={a.node.id}>
                {pick(a.node)}
                <span className="step-cites">
                  {a.steps.length > 0 ? `cites step ${a.steps.join(", ")}` : ""}
                  {a.steps.length > 0 && a.citesEarlierRun ? "; " : ""}
                  {a.citesEarlierRun ? "cites evidence from the earlier run" : ""}
                  {a.steps.length === 0 && !a.citesEarlierRun ? "no citation" : ""}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {list.verdict && (
        <div className="step-header">
          <span className="step-kind">Verdict (agent-stated)</span>
          <button type="button" className="step-claim" onClick={() => onSelect(list.verdict!.id)}>
            {list.verdict.subtitle || list.verdict.label}
          </button>
        </div>
      )}
    </div>
  );
}

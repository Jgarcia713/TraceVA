// Challenge branches (M4): the challenge form, the branch banner, a run's child branches,
// and the comparison of a run with one of its branches.
import { useId, useRef, useState, type FormEvent } from "react";
import type {
  ChildBranchOut,
  ClaimOut,
  DemoInfo,
  Measure,
  MethodSignature,
  RunComparison,
  RunDetail,
  VerdictOut,
} from "../api";
import { shortId } from "../format";

const VERDICT_TEXT: Record<VerdictOut["kind"], string> = {
  confirms: "confirms the claim",
  refines: "refines the claim",
  weakens: "weakens the claim",
  contradicts: "contradicts the claim",
  inconclusive: "is inconclusive",
};

export function VerdictBadge({ verdict, status }: { verdict: VerdictOut | null; status?: string }) {
  if (!verdict)
    return (
      <span className="badge badge-untested">{status === "failed" ? "no verdict (run failed)" : "no verdict yet"}</span>
    );
  return (
    <span
      className={`badge verdict verdict-${verdict.kind}`}
      title={`The agent states that the branch ${VERDICT_TEXT[verdict.kind]}. Not verified.`}
    >
      {verdict.kind}
    </span>
  );
}

/** Shown on a challenge branch: what was challenged and the agent's verdict. */
export function BranchBanner({
  run,
  parent,
  onViewParent,
}: {
  run: RunDetail;
  parent: RunDetail | undefined;
  onViewParent: () => void;
}) {
  if (!run.branch) return null;
  const target = parent?.claims.find((c) => c.id === run.branch!.target_claim_id);
  const challenge = run.question?.content;
  return (
    <section className="branch-banner" aria-labelledby="branch-banner-title">
      <h3 id="branch-banner-title">Challenge branch</h3>
      <p>
        Re-examines {target ? <q>{target.text}</q> : <code>{shortId(run.branch.target_claim_id)}</code>} from an
        earlier run. The earlier run is unchanged.
      </p>
      {challenge && (
        <p>
          <span className="hint">Challenge:</span> {challenge}
        </p>
      )}
      <p>
        <span className="hint">Agent's verdict:</span> <VerdictBadge verdict={run.branch.verdict} status={run.status} />{" "}
        {run.branch.verdict && <span className="verdict-rationale">{run.branch.verdict.rationale}</span>}
      </p>
      <button type="button" className="link" onClick={onViewParent}>
        View the original run
      </button>
    </section>
  );
}

/** Challenge the selected claim (creates a child run; the original stays as it is). */
export function ChallengeForm({
  claim,
  busy,
  onChallenge,
}: {
  claim: ClaimOut;
  busy: boolean;
  onChallenge: (text: string) => Promise<void>;
}) {
  const fieldId = useId();
  const headingId = useId();
  const hintId = useId();
  const errorId = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const [pending, setPending] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);

  // Keep aria-invalid in step with the visual :user-invalid state (not raw validity,
  // which is already false for an untouched empty field).
  const syncInvalid = () => {
    const el = field.current;
    if (!el) return;
    const invalid = el.matches(":user-invalid");
    el.setAttribute("aria-invalid", String(invalid));
    el.setAttribute("aria-describedby", invalid ? `${hintId} ${errorId}` : hintId);
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const el = field.current;
    if (!el || pending) return;
    const text = el.value.trim();
    if (!text) {
      el.value = "";
      el.reportValidity(); // native message + focus; the 'invalid' event syncs ARIA
      return;
    }
    setPending(true); // disabled only after a valid submit, to prevent double posts
    setServerError(null);
    try {
      await onChallenge(text);
      el.value = "";
    } catch (e) {
      setServerError(e instanceof Error ? e.message : String(e));
    } finally {
      setPending(false);
    }
  };

  return (
    <form className="challenge-form" aria-labelledby={headingId} onSubmit={submit} noValidate={false}>
      <h3 id={headingId}>Challenge this claim</h3>
      <label htmlFor={fieldId}>
        What should the agent re-examine? <span aria-hidden="true">*</span>
      </label>
      <textarea
        id={fieldId}
        ref={field}
        name="challenge"
        rows={3}
        required
        maxLength={4000}
        aria-invalid="false"
        aria-describedby={hintId}
        onBlur={syncInvalid}
        onInput={syncInvalid}
        // :user-invalid updates after the failed submit; sync on the next frame.
        onInvalid={() => requestAnimationFrame(syncInvalid)}
        placeholder="e.g. Could outliers drive this? Do the medians agree?"
      />
      <p id={errorId} className="field-error">
        <span role="img" aria-label="Error">
          ⚠
        </span>{" "}
        Describe what to re-examine.
      </p>
      <p id={hintId} className="hint">
        The agent investigates again and states a verdict on “{claim.text.slice(0, 60)}
        {claim.text.length > 60 ? "…" : ""}”: confirms, refines, weakens, contradicts, or inconclusive. The original
        analysis is kept unchanged.
        {busy && " Wait for the current analysis to finish before challenging."}
      </p>
      {serverError && (
        <p className="error-banner" role="alert">
          {serverError}
        </p>
      )}
      <button type="submit" className="primary" disabled={pending || busy}>
        {pending ? "Starting challenge…" : "Challenge claim"}
      </button>
    </form>
  );
}

/** Demo mode: replay a recorded challenge of this claim (free text needs a live model). */
export function DemoChallenges({
  claim,
  offers,
  busy,
  onChallenge,
}: {
  claim: ClaimOut;
  offers: DemoInfo["challenges"];
  busy: boolean;
  onChallenge: (text: string) => Promise<void>;
}) {
  const headingId = useId();
  const [pending, setPending] = useState<string | null>(null);
  const [serverError, setServerError] = useState<string | null>(null);

  if (offers.length === 0)
    return <p className="hint">No recorded challenge for this claim; new challenges need a live model.</p>;

  const start = async (text: string) => {
    if (pending) return;
    setPending(text);
    setServerError(null);
    try {
      await onChallenge(text);
    } catch (e) {
      setServerError(e instanceof Error ? e.message : String(e));
    } finally {
      setPending(null);
    }
  };

  return (
    <section className="challenge-form" aria-labelledby={headingId}>
      <h3 id={headingId}>Challenge this claim (recorded)</h3>
      <p className="hint">
        Demo mode replays a challenge recorded with {offers[0].original_model}. The agent's verdict on “
        {claim.text.slice(0, 60)}
        {claim.text.length > 60 ? "…" : ""}” is replayed; tools, evidence, and checks run live. The original analysis
        is kept unchanged.
        {busy && " Wait for the current analysis to finish before challenging."}
      </p>
      {serverError && (
        <p className="error-banner" role="alert">
          {serverError}
        </p>
      )}
      {offers.map((offer) => (
        <button
          key={offer.challenge}
          type="button"
          className="primary"
          disabled={pending !== null || busy}
          onClick={() => start(offer.challenge)}
        >
          {pending === offer.challenge ? "Starting challenge…" : `Challenge: “${offer.challenge}”`}
        </button>
      ))}
    </section>
  );
}

/** The challenge branches of a run. */
export function ChildBranches({
  run,
  onView,
  onCompare,
}: {
  run: RunDetail;
  onView: (child: ChildBranchOut) => void;
  onCompare: (child: ChildBranchOut) => void;
}) {
  if (run.children.length === 0) return null;
  return (
    <>
      <h3>Challenges of this run</h3>
      <ul className="branches">
        {run.children.map((child) => {
          const target = run.claims.find((c) => c.id === child.target_claim_id);
          return (
            <li key={child.run_id}>
              <span className="branch-target">{target?.text ?? shortId(child.target_claim_id)}</span>
              <span className="branch-meta">
                <span className={`status status-${child.status}`}>{child.status}</span>
                <VerdictBadge verdict={child.verdict} status={child.status} />
              </span>
              <span className="branch-actions">
                <button type="button" className="link" onClick={() => onView(child)}>
                  View branch
                </button>
                <button
                  type="button"
                  className="link"
                  onClick={() => onCompare(child)}
                  disabled={child.status === "running"}
                >
                  Compare with original
                </button>
              </span>
            </li>
          );
        })}
      </ul>
    </>
  );
}

function methodLabel(m: MethodSignature): string {
  const parts = [m.tool];
  if (m.view) parts.push(`on ${m.view}`);
  if (m.filters?.length) parts.push(`filters ${m.filters.map((f) => `${f.column} ${f.op} ${String(f.value ?? "")}`).join(", ")}`);
  if (m.columns?.length) parts.push(m.columns.join(", "));
  if (m.group_by?.length) parts.push(`by ${m.group_by.join(", ")}`);
  if (m.metrics?.length) parts.push(`(${m.metrics.join(", ")})`);
  return parts.join(" ");
}

function measureLabel(m: Measure): string {
  return `${m.metric} of ${m.column} · ${m.group === "all" ? "all" : m.group} · ${m.view}`;
}

// Shares are proportions (0–1) shown as percentages; every other metric as a number.
const fmt = (v: number | undefined, metric: string) =>
  v === undefined
    ? "—"
    : metric.startsWith("share of")
      ? `${(v * 100).toFixed(1)}%`
      : v.toLocaleString(undefined, { maximumFractionDigits: 2 });

const MAX_ROWS = 15;

/** Differences between an original run (a) and its branch (b), as reported by the backend. */
export function ComparisonView({ comparison, onClose }: { comparison: RunComparison; onClose: () => void }) {
  const ids = { methods: useId(), measures: useId(), heading: useId() };
  const { methods, measures, claims, assumptions, revision } = comparison;
  const methodRows: [MethodSignature, boolean, boolean][] = [
    ...methods.shared.map((m): [MethodSignature, boolean, boolean] => [m, true, true]),
    ...methods.only_a.map((m): [MethodSignature, boolean, boolean] => [m, true, false]),
    ...methods.only_b.map((m): [MethodSignature, boolean, boolean] => [m, false, true]),
  ];
  const measureRows: [Measure, number | undefined, number | undefined, string][] = [
    ...measures.changed.map((m): [Measure, number | undefined, number | undefined, string] => [m, m.value_a, m.value_b, "changed"]),
    ...measures.only_b.map((m): [Measure, number | undefined, number | undefined, string] => [m, undefined, m.value, "new in branch"]),
    ...measures.only_a.map((m): [Measure, number | undefined, number | undefined, string] => [m, m.value, undefined, "only original"]),
  ];
  const byId = new Map([...claims.a, ...claims.b].map((c) => [c.id, c.text]));

  return (
    <section className="comparison" aria-labelledby={ids.heading}>
      <div className="comparison-head">
        <h3 id={ids.heading}>Original vs. challenge branch</h3>
        <button type="button" className="link" onClick={onClose}>
          Close comparison
        </button>
      </div>
      <p className="hint">
        Computed by the backend from both runs' records. It lists differences; it does not judge which run is right.
      </p>
      {revision && (
        <p>
          <span className="hint">Challenge:</span> {revision.challenge} <br />
          <span className="hint">Agent's verdict:</span> <VerdictBadge verdict={revision.verdict} />{" "}
          {revision.verdict?.rationale}
        </p>
      )}

      <div className="table-wrapper" role="region" aria-labelledby={ids.methods} tabIndex={0}>
        <table className="compare-table">
          <caption id={ids.methods}>Analyses executed</caption>
          <thead>
            <tr>
              <th scope="col">Analysis</th>
              <th scope="col">Original</th>
              <th scope="col">Branch</th>
            </tr>
          </thead>
          <tbody>
            {methodRows.map(([m, a, b]) => (
              <tr key={JSON.stringify(m) + a + b}>
                <th scope="row">{methodLabel(m)}</th>
                <td>{a ? "✓ yes" : "— no"}</td>
                <td>{b ? "✓ yes" : "— no"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="table-wrapper" role="region" aria-labelledby={ids.measures} tabIndex={0}>
        <table className="compare-table">
          <caption id={ids.measures}>
            Measures that differ ({measures.unchanged_count} identical measure
            {measures.unchanged_count === 1 ? "" : "s"} not shown)
          </caption>
          <thead>
            <tr>
              <th scope="col">Measure</th>
              <th scope="col">Original</th>
              <th scope="col">Branch</th>
              <th scope="col">Difference</th>
            </tr>
          </thead>
          <tbody>
            {measureRows.length === 0 ? (
              <tr>
                <td colSpan={4}>No differing measures.</td>
              </tr>
            ) : (
              measureRows.slice(0, MAX_ROWS).map(([m, a, b, kind]) => (
                <tr key={measureLabel(m) + kind}>
                  <th scope="row">{measureLabel(m)}</th>
                  <td>{fmt(a, m.metric)}</td>
                  <td>{fmt(b, m.metric)}</td>
                  <td>{kind}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        {measureRows.length > MAX_ROWS && (
          <p className="hint">{measureRows.length - MAX_ROWS} more rows not shown.</p>
        )}
      </div>

      <h4>Claims</h4>
      <ul className="compare-claims">
        {claims.b.map((c) => {
          const revises = claims.revises.filter((r) => r.claim_id === c.id);
          return (
            <li key={c.id}>
              {c.text}
              {revises.map((r) => (
                <span key={r.revised_claim_id} className="hint">
                  {" "}
                  — {r.kind} “{byId.get(r.revised_claim_id)?.slice(0, 60) ?? shortId(r.revised_claim_id)}”
                </span>
              ))}
            </li>
          );
        })}
      </ul>

      {(assumptions.only_b.length > 0 || assumptions.only_a.length > 0) && (
        <>
          <h4>Assumptions</h4>
          <ul className="compare-claims">
            {assumptions.only_b.map((a) => (
              <li key={`b${a.text}`}>
                <span className="hint">new in branch:</span> {a.text}
              </li>
            ))}
            {assumptions.only_a.map((a) => (
              <li key={`a${a.text}`}>
                <span className="hint">only in original:</span> {a.text}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

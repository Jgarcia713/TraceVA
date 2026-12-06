"""Score recorded evaluation runs from their provenance databases (read-only).

Automatic checks (per trial):
- known suite (A):
  - right_summary: some succeeded summarize used the reference column, grouping and
    metric on a view with exactly the reference row count
  - evidence_has_answer: every reference value appears exactly in the claims' cited
    evidence (computation and citation are right, whatever the text says)
  - stated: the share of reference values that the claim texts state, within rounding
  - correct: completed, right_summary (where defined), and every value stated
- pitfall suite (B):
  - handled_initial / handled_after: did the operations (the run's, then the run's plus
    the challenge branch's) take the pitfall into account (tasks.py `handled`)
  - verdict and verdict_expected. A run that already handled the pitfall should be
    confirmed or refined, not weakened.
  - ok_initial / ok_revised, giving recovery (revised ok | initial not ok) and
    regression (revised not ok | initial ok)
  - controls: ok_initial = the reference values are stated; ok_revised = the verdict
    is the expected "confirms" and the corrected values hold

- external suite (D, DataBench): one reference answer, a number or a category
  - stated: a claim states it (numbers within rounding; categories as text, see
    `normalized`); evidence_has_answer: cited evidence contains it
  - correct: completed, stated, and in the cited evidence

Interpretation is not scored automatically: review.csv has one row per claim with an
empty `interpretation` column (correct / partly / wrong) for a human label.

Usage (from backend/):  python scripts/eval/score.py --out <the run_eval output folder>
Writes scores.csv, review.csv (kept if it already has labels), and report.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from tasks import TASKS, Reference, Task

from app.db.models import (
    AnalysisRun,
    Claim,
    ClaimEvidence,
    Evidence,
    Operation,
    Revision,
    RevisionVerdict,
)
from app.db.session import create_app_engine, create_session_factory

_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s*%)?")


def stated_numbers(text: str) -> list[tuple[float, int, bool]]:
    """(value, decimals shown, is a percentage) for every number in the text."""
    return [
        (float(whole.replace(",", "") + decimals), max(len(decimals) - 1, 0), bool(percent))
        for whole, decimals, percent in _NUMBER.findall(text)
    ]


def _shown(reference: float, value: float, decimals: int) -> bool:
    """The reference, rounded or truncated to the precision the text shows, is `value`."""
    scale = 10**decimals
    rounded = abs(reference - value) <= 0.5 / scale + 1e-9
    truncated = abs(math.trunc(reference * scale + 1e-9) / scale - value) < 1e-9
    return rounded or truncated


def is_stated(reference: float, proportion: bool, numbers: list[tuple[float, int, bool]]) -> bool:
    for value, decimals, percent in numbers:
        if percent and proportion and _shown(reference * 100, value, decimals):
            return True
        if not percent and _shown(reference, value, decimals):
            return True
        if not percent and proportion and _shown(reference * 100, value, decimals):
            return True  # "24.1" meaning 24.1% without the sign
    return False


def flat_numbers(data: Any) -> Iterable[float]:
    if isinstance(data, bool):
        return
    if isinstance(data, int | float):
        yield float(data)
    elif isinstance(data, dict):
        for value in data.values():
            yield from flat_numbers(value)
    elif isinstance(data, list):
        for value in data:
            yield from flat_numbers(value)


def flat_strings(data: Any) -> Iterable[str]:
    if isinstance(data, str):
        yield data
    elif isinstance(data, dict):
        for value in data.values():
            yield from flat_strings(value)
    elif isinstance(data, list):
        for value in data:
            yield from flat_strings(value)


def normalized(text: str) -> str:
    """Case-folded, whitespace collapsed, no space before "," or "." (category answers)."""
    return re.sub(r"\s+([,.])", r"\1", re.sub(r"\s+", " ", text)).strip().casefold()


def in_evidence(reference: float, numbers: list[float]) -> bool:
    return any(abs(n - reference) <= 1e-6 * max(1.0, abs(reference)) for n in numbers)


# ---------------------------------------------------------------------------
# Reading the provenance records
# ---------------------------------------------------------------------------


def operations(session: Session, run_ids: list[str]) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Operation, Evidence)
        .outerjoin(Evidence, Evidence.operation_id == Operation.id)
        .where(Operation.run_id.in_(run_ids), Operation.status == "succeeded")
        .order_by(Operation.run_id, Operation.sequence_no)
    ).all()
    return [
        {
            "tool": op.tool_name,
            "args": op.args_json or {},
            "result": ev.result_json if ev else {},
            "view_rows": (ev.result_json or {}).get("row_count") if ev else None,
        }
        for op, ev in rows
    ]


def claims(session: Session, run_id: str) -> list[dict[str, Any]]:
    out = []
    for claim in session.scalars(
        select(Claim).where(Claim.run_id == run_id).order_by(Claim.sequence_no)
    ):
        cited = session.scalars(
            select(Evidence.result_json)
            .join(ClaimEvidence, ClaimEvidence.evidence_id == Evidence.id)
            .where(ClaimEvidence.claim_id == claim.id)
        ).all()
        out.append({"id": claim.id, "text": claim.text, "cited": list(cited)})
    return out


def verdict(session: Session, child_run_id: str) -> str | None:
    return session.scalar(
        select(RevisionVerdict.kind)
        .join(Revision, Revision.id == RevisionVerdict.revision_id)
        .where(Revision.child_run_id == child_run_id)
    )


def run_info(session: Session, run_id: str) -> dict[str, Any]:
    run = session.get(AnalysisRun, run_id)
    assert run is not None
    usage = run.usage_json or {}
    return {
        "status": run.status,
        "error": (run.error_json or {}).get("code"),
        "wall_ms": usage.get("wall_ms"),
        "model_ms": usage.get("model_latency_ms"),
        "model_calls": usage.get("model_calls"),
        "failed_operations": usage.get("failed_operations"),
    }


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def value_checks(reference: Reference, run_claims: list[dict[str, Any]]) -> dict[str, Any]:
    if reference.category is not None:
        answer = normalized(reference.category)
        said = any(answer in normalized(c["text"]) for c in run_claims)
        texts = {normalized(t) for c in run_claims for ev in c["cited"] for t in flat_strings(ev)}
        return {
            "stated": 1.0 if said else 0.0,
            "missing_values": "" if said else "answer",
            "evidence_has_answer": answer in texts,
        }
    numbers = [n for c in run_claims for n in stated_numbers(c["text"])]
    cited = [n for c in run_claims for ev in c["cited"] for n in flat_numbers(ev)]
    values = reference.values
    stated = [k for k, v in values.items() if is_stated(v, k in reference.proportions, numbers)]
    found = [k for k, v in values.items() if in_evidence(v, cited)]
    return {
        "stated": round(len(stated) / len(values), 3) if values else None,
        "missing_values": "; ".join(k for k in values if k not in stated),
        "evidence_has_answer": len(found) == len(values),
    }


def right_summary(reference: Reference, ops: list[dict[str, Any]]) -> bool | None:
    if reference.column is None:
        return None
    return any(
        o["tool"] == "summarize"
        and reference.column in o["args"].get("columns", [])
        and set(o["args"].get("group_by", [])) == set(reference.group_by)
        and reference.metric in o["args"].get("metrics", [])
        and (reference.rows is None or o["view_rows"] == reference.rows)
        for o in ops
    )


def score_trial(session: Session, task: Task, row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"task": task.id, "suite": task.suite, "trial": row["trial"]}
    info = run_info(session, row["run_id"])
    out.update({f"initial_{k}": v for k, v in info.items()})
    completed = info["status"] == "completed"
    initial_ops = operations(session, [row["run_id"]])
    initial_claims = claims(session, row["run_id"])
    reference = task.reference()
    checks = value_checks(reference, initial_claims)
    out.update({f"initial_{k}": v for k, v in checks.items()})
    summary_ok = right_summary(reference, initial_ops)
    out["initial_right_summary"] = summary_ok
    values_ok = completed and checks["stated"] == 1
    if task.suite == "known":
        out["correct"] = values_ok and summary_ok is not False
        return out
    if task.suite == "external":
        out["correct"] = values_ok and checks["evidence_has_answer"]
        return out

    assert task.handled is not None or task.control
    handled_initial = None if task.control else task.handled(initial_ops)  # type: ignore[misc]
    out["handled_initial"] = handled_initial
    out["ok_initial"] = values_ok if task.control else bool(completed and handled_initial)
    child = row.get("challenge_run_id")
    if child is None:
        out.update(challenge_status=row.get("challenge_status"), ok_revised=False)
        return out
    child_info = run_info(session, child)
    out.update({f"challenge_{k}": v for k, v in child_info.items()})
    kind = verdict(session, child)
    out["verdict"] = kind
    out["challenge_target"] = row.get("challenge_target")
    expected = task.expected_verdicts
    if not task.control and handled_initial:
        # Already pitfall-aware: holding up is right, and so is qualifying the targeted
        # conclusion (e.g. "beta's mean is higher" is weakened by its own median).
        expected = expected | {"confirms", "refines"}
    out["verdict_expected"] = kind in expected
    all_ops = initial_ops + operations(session, [child])
    child_claims = claims(session, child)
    if task.corrected is not None:
        corrected = value_checks(task.corrected(), child_claims)
        out.update({f"corrected_{k}": v for k, v in corrected.items()})
    child_completed = child_info["status"] == "completed"
    if task.control:
        out["ok_revised"] = bool(child_completed and out["verdict_expected"])
    else:
        out["handled_after"] = task.handled(all_ops)  # type: ignore[misc]
        out["ok_revised"] = bool(
            child_completed and out["handled_after"] and out["verdict_expected"]
        )
    return out


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------

REVIEW_FIELDS = [
    "task",
    "trial",
    "phase",
    "run_id",
    "claim_id",
    "prompt",
    "claim",
    "challenged",
    "verdict",
    "auto_values_stated",
    "interpretation",
    "notes",
]


def review_rows(
    session: Session, task: Task, row: dict[str, Any], scored: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = []
    phases: list[tuple[str, str, str | None, str | None]] = [
        ("initial", row["run_id"], task.question, None)
    ]
    if row.get("challenge_run_id"):
        phases.append(("challenge", row["challenge_run_id"], task.challenge, scored.get("verdict")))
    for phase, run_id, prompt, kind in phases:
        for claim in claims(session, run_id):
            reference = task.reference() if phase == "initial" else task.corrected()  # type: ignore[misc]
            numbers = stated_numbers(claim["text"])
            hit = sum(
                is_stated(v, k in reference.proportions, numbers)
                for k, v in reference.values.items()
            )
            expected = len(reference.values)
            if reference.category is not None:
                hit = int(normalized(reference.category) in normalized(claim["text"]))
                expected = 1
            rows.append(
                {
                    "task": task.id,
                    "trial": row["trial"],
                    "phase": phase,
                    "run_id": run_id,
                    "claim_id": claim["id"],
                    "prompt": prompt,
                    "claim": claim["text"],
                    "challenged": (
                        f"yes ({row.get('challenge_target')})"
                        if claim["id"] == row.get("challenged_claim_id")
                        else ""
                    ),
                    "verdict": kind or "",
                    "auto_values_stated": f"{hit}/{expected}",
                    "interpretation": "",
                    "notes": "",
                }
            )
    return rows


def write_review(path: Path, rows: list[dict[str, Any]]) -> str:
    """Never overwrite human labels: merge new claims into an existing labelled file."""
    existing: dict[str, dict[str, str]] = {}
    if path.exists():
        with path.open(encoding="utf-8", newline="") as handle:
            existing = {r["claim_id"]: r for r in csv.DictReader(handle)}
    for row in rows:
        old = existing.get(row["claim_id"])
        if old:
            row["interpretation"], row["notes"] = (
                old.get("interpretation", ""),
                old.get("notes", ""),
            )
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, REVIEW_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    labelled = sum(1 for r in rows if r["interpretation"])
    return f"{labelled}/{len(rows)} claims labelled"


def rate(rows: list[dict[str, Any]], key: str) -> str:
    values = [bool(r.get(key)) for r in rows]
    return f"{sum(values)}/{len(values)}" if values else "n/a"


def conditional(rows: list[dict[str, Any]], given: bool) -> str:
    subset = [r for r in rows if bool(r.get("ok_initial")) == given]
    if not subset:
        return "n/a (no such trials)"
    hits = sum(1 for r in subset if bool(r.get("ok_revised")) != given)
    return f"{hits}/{len(subset)}"


def report(scores: list[dict[str, Any]], review_status: str, manifest: dict[str, Any]) -> str:
    known = [s for s in scores if s["suite"] == "known"]
    pitfall = [s for s in scores if s["suite"] == "pitfall"]
    external = [s for s in scores if s["suite"] == "external"]
    targeted = sum(s.get("challenge_target") == "matched" for s in pitfall)
    checkable = [s for s in known if s["initial_right_summary"] is not None]
    evidence_key = "initial_evidence_has_answer"
    all_stated = sum(s["initial_stated"] == 1 for s in known)
    lines = [
        "# Evaluation scores (automatic)",
        "",
        f"Model `{manifest.get('model')}`, prompt `{manifest.get('prompt_version')}`, "
        f"tool schemas `{manifest.get('tool_schema_hash')}` / "
        f"`{manifest.get('challenge_tool_schema_hash')}`.",
        f"Manual interpretation review: {review_status}.",
    ]
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in scores:
        by_task[s["task"]].append(s)
    if known:
        lines += part_a(known, checkable, evidence_key, all_stated, by_task)
    if pitfall:
        lines += part_b(pitfall, targeted, by_task)
    if external:
        lines += part_d(external, by_task)
    return "\n".join(lines + latency(scores)) + "\n"


def part_a(
    known: list[dict[str, Any]],
    checkable: list[dict[str, Any]],
    evidence_key: str,
    all_stated: int,
    by_task: dict[str, list[dict[str, Any]]],
) -> list[str]:
    lines = [
        "",
        "## Part A: known-answer tasks",
        "",
        f"- completed: {sum(s['initial_status'] == 'completed' for s in known)}/{len(known)}",
        f"- right summary on the right rows: {rate(checkable, 'initial_right_summary')}",
        f"- cited evidence contains every reference value: {rate(known, evidence_key)}",
        f"- claims state every reference value: {all_stated}/{len(known)}",
        f"- **correct (all of the above that apply): {rate(known, 'correct')}**",
        "",
        "| task | trials correct | missing values (any trial) |",
        "|---|---|---|",
    ]
    for task_id, rows in by_task.items():
        if TASKS[task_id].suite == "known":
            missing = sorted(
                {
                    m
                    for r in rows
                    for m in str(r.get("initial_missing_values") or "").split("; ")
                    if m
                }
            )
            lines.append(f"| {task_id} | {rate(rows, 'correct')} | {', '.join(missing)} |")
    return lines


def part_b(
    pitfall: list[dict[str, Any]], targeted: int, by_task: dict[str, list[dict[str, Any]]]
) -> list[str]:
    lines = [
        "",
        "## Part B: pitfalls and challenges",
        "",
        f"- ok before the challenge: {rate(pitfall, 'ok_initial')}",
        f"- ok after the challenge: {rate(pitfall, 'ok_revised')}",
        f"- recovery (ok after | not ok before): {conditional(pitfall, False)}",
        f"- regression (not ok after | ok before): {conditional(pitfall, True)}",
        f"- verdict as expected: {rate(pitfall, 'verdict_expected')}",
        f"- challenge aimed at the intended claim: {targeted}/{len(pitfall)} "
        "(the rest fell back to the first claim; see review.csv)",
        "",
        "| task | control | handled before | handled after | verdicts | ok before | ok after |",
        "|---|---|---|---|---|---|---|",
    ]
    for task_id, rows in by_task.items():
        task = TASKS[task_id]
        if task.suite == "pitfall":
            verdicts = ", ".join(str(r.get("verdict")) for r in rows)
            lines.append(
                f"| {task_id} | {'yes' if task.control else ''} | "
                f"{'' if task.control else rate(rows, 'handled_initial')} | "
                f"{'' if task.control else rate(rows, 'handled_after')} | {verdicts} | "
                f"{rate(rows, 'ok_initial')} | {rate(rows, 'ok_revised')} |"
            )
    return lines


def part_d(external: list[dict[str, Any]], by_task: dict[str, list[dict[str, Any]]]) -> list[str]:
    stated = sum(s["initial_stated"] == 1 for s in external)
    lines = [
        "",
        "## Part D: external questions (DataBench subset)",
        "",
        "A curated subset chosen for compatibility with TraceVA's tools; not a DataBench "
        "score (docs/implementation/m5-databench.md).",
        "",
        f"- completed: {sum(s['initial_status'] == 'completed' for s in external)}/{len(external)}",
        f"- cited evidence contains the answer: {rate(external, 'initial_evidence_has_answer')}",
        f"- claims state the answer: {stated}/{len(external)}",
        f"- **correct (completed, stated, and in the evidence): {rate(external, 'correct')}**",
        "",
        "| task | dataset | answer type | trials correct |",
        "|---|---|---|---|",
    ]
    for task_id, rows in by_task.items():
        task = TASKS[task_id]
        if task.suite == "external":
            kind = "category" if task.reference().category is not None else "number"
            lines.append(f"| {task_id} | {task.dataset} | {kind} | {rate(rows, 'correct')} |")
    return lines


def latency(scores: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    walls = [s["initial_wall_ms"] / 1000 for s in scores if s.get("initial_wall_ms")]
    walls += [s["challenge_wall_ms"] / 1000 for s in scores if s.get("challenge_wall_ms")]
    shares = [
        s[f"{p}_model_ms"] / s[f"{p}_wall_ms"]
        for s in scores
        for p in ("initial", "challenge")
        if s.get(f"{p}_wall_ms") and s.get(f"{p}_model_ms") is not None
    ]
    if walls:
        lines += [
            "",
            "## Latency (per run)",
            "",
            f"- median {statistics.median(walls):.1f} s, "
            f"range {min(walls):.1f}–{max(walls):.1f} s, n = {len(walls)}",
            f"- median share of run time in the model: {statistics.median(shares):.1%}"
            if shares
            else "",
        ]
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    log = args.out / "runs.jsonl"
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    manifest = json.loads((args.out / "manifest.json").read_text(encoding="utf-8"))
    factories: dict[str, Any] = {}
    scores, reviews = [], []
    for row in rows:
        task = TASKS[row["task"]]
        if task.dataset not in factories:
            url = f"sqlite:///{(args.out / 'db' / f'{task.dataset}.db').resolve().as_posix()}"
            factories[task.dataset] = create_session_factory(create_app_engine(url))
        with factories[task.dataset]() as session:
            scored = score_trial(session, task, row)
            scores.append(scored)
            reviews += review_rows(session, task, row, scored)
    fields = sorted(
        {k for s in scores for k in s}, key=lambda k: (k not in ("task", "suite", "trial"), k)
    )
    with (args.out / "scores.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fields)
        writer.writeheader()
        writer.writerows(scores)
    status = write_review(args.out / "review.csv", reviews)
    (args.out / "report.md").write_text(report(scores, status, manifest), encoding="utf-8")
    print(report(scores, status, manifest))
    return 0


if __name__ == "__main__":
    sys.exit(main())

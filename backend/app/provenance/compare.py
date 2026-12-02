"""Structured comparison of two runs (M4, brief §9 `compare`). Computed on read, never
stored, and deterministic: the same records always give the same comparison.

Reports how the runs relate (lineage), the challenge and verdict when one is the other's
branch, method differences (which analyses each run executed), measure differences
(summarize values under comparable keys), claims with REVISES links, and assumptions by
text. It reports differences; it does not judge which run is right.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.charts import describe_filters
from app.db.models import (
    AnalysisRun,
    Assumption,
    ChatMessage,
    Claim,
    ClaimRevision,
    DatasetSource,
    DatasetView,
    Evidence,
    Operation,
    Revision,
    RevisionVerdict,
)

NUMERIC_METRICS = ("mean", "median", "std", "min", "max")
MAX_ITEMS = 200


def _ancestors(session: Session, run: AnalysisRun) -> list[str]:
    chain: list[str] = []
    current = run.parent_run_id
    while current is not None and current not in chain:
        chain.append(current)
        parent = session.get(AnalysisRun, current)
        current = parent.parent_run_id if parent else None
    return chain


def _relation(session: Session, a: AnalysisRun, b: AnalysisRun) -> str:
    if a.id == b.id:
        return "same"
    if a.id in _ancestors(session, b):
        return "a_is_ancestor"
    if b.id in _ancestors(session, a):
        return "b_is_ancestor"
    if a.parent_run_id is not None and a.parent_run_id == b.parent_run_id:
        return "siblings"
    if a.conversation_id == b.conversation_id:
        return "same_conversation"
    return "unrelated"


def _view_info(session: Session, view_id: str | None) -> tuple[str, str, str]:
    """(identity, dataset name, filter label). Views are compared by definition: the
    identity is the source plus the canonical filters as JSON, never the display label
    (two different list filters can render alike, and every root view is "all rows")."""
    view = session.get(DatasetView, view_id) if view_id else None
    if view is None:
        return "unknown", "unknown dataset", "unknown view"
    source = session.get(DatasetSource, view.source_id)
    name = source.name if source else view.source_id
    identity = json.dumps(
        [view.source_id, view.canonical_filters_json], sort_keys=True, separators=(",", ":")
    )
    return identity, name, describe_filters(view.canonical_filters_json)


def _method_signature(session: Session, op: Operation) -> dict[str, Any]:
    args = op.args_json or {}
    signature: dict[str, Any] = {"tool": op.tool_name}
    if "view_id" in args:  # identify views by definition (dataset + filters), not by ID
        identity, dataset, label = _view_info(session, args["view_id"])
        signature["dataset"] = dataset
        signature["view"] = label
        signature["view_definition"] = identity  # the identity; "view" is for display
    for key in ("columns", "group_by", "metrics", "filters", "source_id"):
        if key in args:
            signature[key] = args[key]
    return signature


def _methods(session: Session, run_id: str) -> dict[str, dict[str, Any]]:
    ops = session.scalars(
        select(Operation)
        .where(Operation.run_id == run_id, Operation.status == "succeeded")
        .order_by(Operation.sequence_no)
    )
    out: dict[str, dict[str, Any]] = {}
    for op in ops:
        signature = _method_signature(session, op)
        out.setdefault(json.dumps(signature, sort_keys=True), signature)
    return out


def _group_label(key: dict[str, Any]) -> str:
    if not key:
        return "all"
    return ", ".join(f"{k} = {'missing' if v is None else v}" for k, v in key.items())


def _measures(session: Session, run_id: str) -> dict[str, dict[str, Any]]:
    """Flatten summarize evidence to {measure key: {view, group, column, metric, value}}."""
    out: dict[str, dict[str, Any]] = {}
    rows = session.scalars(
        select(Evidence)
        .join(Operation, Operation.id == Evidence.operation_id)
        .where(Operation.run_id == run_id, Operation.tool_name == "summarize")
        .order_by(Operation.sequence_no)
    )
    for evidence in rows:
        result = evidence.result_json
        identity, dataset, view = _view_info(session, result.get("view_id"))
        for group in result.get("groups", []):
            group_label = _group_label(group.get("key", {}))
            for column, summary in group.get("columns", {}).items():
                entries: list[tuple[str, Any]] = [
                    (m, summary[m]) for m in NUMERIC_METRICS if summary.get(m) is not None
                ]
                for share in summary.get("proportions") or []:
                    entries.append((f"share of {share['value']}", share["proportion"]))
                for metric, value in entries:
                    measure = {
                        "dataset": dataset,
                        "view": view,
                        "group": group_label,
                        "column": column,
                        "metric": metric,
                        "value": value,
                        "n": summary.get("n"),
                        "evidence_id": evidence.id,
                    }
                    key = json.dumps([identity, group_label, column, metric])
                    out.setdefault(key, measure)
    return out


def _claims(session: Session, run_id: str) -> list[dict[str, Any]]:
    return [
        {"id": c.id, "text": c.text}
        for c in session.scalars(
            select(Claim).where(Claim.run_id == run_id).order_by(Claim.sequence_no)
        )
    ]


def _revision_info(session: Session, parent: AnalysisRun, child: AnalysisRun) -> Any:
    revision = session.scalar(
        select(Revision).where(
            Revision.parent_run_id == parent.id, Revision.child_run_id == child.id
        )
    )
    if revision is None:
        return None
    verdict = session.scalar(
        select(RevisionVerdict).where(RevisionVerdict.revision_id == revision.id)
    )
    challenge = session.get(ChatMessage, revision.challenge_message_id)
    return {
        "revision_id": revision.id,
        "parent_run_id": parent.id,
        "child_run_id": child.id,
        "target_claim_id": revision.target_claim_id,
        "challenge": challenge.content if challenge else None,
        "verdict": (
            {"kind": verdict.kind, "rationale": verdict.rationale, "origin": verdict.origin}
            if verdict
            else None
        ),
    }


def _split(a: dict[str, Any], b: dict[str, Any]) -> tuple[list[Any], list[Any], list[str]]:
    only_a = [a[k] for k in sorted(a.keys() - b.keys())][:MAX_ITEMS]
    only_b = [b[k] for k in sorted(b.keys() - a.keys())][:MAX_ITEMS]
    shared = sorted(a.keys() & b.keys())
    return only_a, only_b, shared


def compare_runs(session: Session, a_id: str, b_id: str) -> dict[str, Any]:
    a = session.get(AnalysisRun, a_id)
    b = session.get(AnalysisRun, b_id)
    if a is None or b is None:
        raise LookupError(f"unknown run: {a_id if a is None else b_id}")

    relation = _relation(session, a, b)
    revision = None
    if b.parent_run_id == a.id:
        revision = _revision_info(session, a, b)
    elif a.parent_run_id == b.id:
        revision = _revision_info(session, b, a)

    methods_a, methods_b = _methods(session, a.id), _methods(session, b.id)
    m_only_a, m_only_b, m_shared = _split(methods_a, methods_b)

    measures_a, measures_b = _measures(session, a.id), _measures(session, b.id)
    v_only_a, v_only_b, v_shared = _split(measures_a, measures_b)
    changed = [
        {
            **measures_a[k],
            "value_a": measures_a[k]["value"],
            "value_b": measures_b[k]["value"],
            "n_a": measures_a[k]["n"],
            "n_b": measures_b[k]["n"],
        }
        for k in v_shared
        if measures_a[k]["value"] != measures_b[k]["value"]
    ]
    for item in changed:
        item.pop("value", None)
        item.pop("n", None)
        item.pop("evidence_id", None)

    claims_a, claims_b = _claims(session, a.id), _claims(session, b.id)
    ids = {c["id"] for c in claims_a} | {c["id"] for c in claims_b}
    revises = [
        {
            "claim_id": r.claim_id,
            "revised_claim_id": r.revised_claim_id,
            "kind": r.kind,
            "origin": r.origin,
        }
        for r in session.scalars(
            select(ClaimRevision)
            .where(ClaimRevision.claim_id.in_(ids), ClaimRevision.revised_claim_id.in_(ids))
            .order_by(ClaimRevision.claim_id)
        )
    ]

    def assumption_texts(run_id: str) -> dict[str, dict[str, Any]]:
        return {
            x.text: {"text": x.text, "source": x.source}
            for x in session.scalars(
                select(Assumption).where(Assumption.run_id == run_id).order_by(Assumption.text)
            )
        }

    asm_a, asm_b = assumption_texts(a.id), assumption_texts(b.id)
    a_only_a, a_only_b, a_shared = _split(asm_a, asm_b)

    return {
        "run_a": a.id,
        "run_b": b.id,
        "relation": relation,
        "revision": revision,
        "methods": {
            "only_a": m_only_a,
            "only_b": m_only_b,
            "shared": [methods_a[k] for k in m_shared],
        },
        "measures": {
            "only_a": v_only_a,
            "only_b": v_only_b,
            "changed": changed,
            "unchanged_count": len(v_shared) - len(changed),
        },
        "claims": {"a": claims_a, "b": claims_b, "revises": revises},
        "assumptions": {
            "only_a": a_only_a,
            "only_b": a_only_b,
            "shared": [asm_a[k] for k in a_shared],
        },
    }

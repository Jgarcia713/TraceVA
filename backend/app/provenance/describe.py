"""Human-readable node descriptions for the provenance graph (Phase 2 rework).

The backend owns descriptions so the graph, the inspector, and any future client say
the same thing. Each node gets a `label` (what kind of thing it is, in context) and a
`subtitle` (its specific content: the question, the arguments, the result, the filter).
Descriptions are derived from stored records only; nothing here is model-generated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.charts import describe_filters
from app.db.models import (
    AnalysisRun,
    Assumption,
    ChatMessage,
    Claim,
    DatasetSource,
    DatasetView,
    Evidence,
    Operation,
    Revision,
)
from app.provenance.text_checks import explanation_part

MAX_GROUPS_SHOWN = 3


@dataclass
class Prefetch:
    """Lookups describe() would otherwise run once per node. Records run_graph already
    loaded (runs, claims, evidence, views) come from the session's identity map anyway."""

    questions: dict[str, str] = field(default_factory=dict)  # run_id -> question text
    challenge_messages: set[str] = field(default_factory=set)


def prefetch(session: Session, run_ids: list[str], user_message_ids: list[str]) -> Prefetch:
    rows = session.execute(
        select(ChatMessage.run_id, ChatMessage.content).where(
            ChatMessage.run_id.in_(run_ids), ChatMessage.role == "user"
        )
    ).all()
    return Prefetch(
        questions={run_id: content for run_id, content in rows if run_id is not None},
        challenge_messages=set(
            session.scalars(
                select(Revision.challenge_message_id).where(
                    Revision.challenge_message_id.in_(user_message_ids)
                )
            )
        ),
    )


def short(text: str, limit: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _num(value: Any) -> str:
    if isinstance(value, float):
        if value != 0 and abs(value) < 1:  # keep significant digits (0.004, not "0")
            return f"{value:.3g}"
        return f"{value:,.2f}".rstrip("0").rstrip(".") if abs(value) < 1e6 else f"{value:,.0f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _group_name(key: dict[str, Any]) -> str:
    return ", ".join("missing" if v is None else str(v) for v in key.values()) or "all"


def operation_summary(tool: str, args: dict[str, Any] | None) -> str:
    """Short arguments, e.g. 'hours_per_week · mean · by sex' or 'age > 40'."""
    if not args:
        return ""
    if tool == "summarize":
        by = f" · by {', '.join(args['group_by'])}" if args.get("group_by") else ""
        return f"{', '.join(args.get('columns', []))} · {', '.join(args.get('metrics', []))}{by}"
    if tool == "create_view":
        return describe_filters(args.get("filters", []))
    if tool == "inspect_dataset":
        return "profile the dataset"
    return ""


def result_summary(tool: str, result: dict[str, Any]) -> str:
    """Short result, e.g. 'mean hours_per_week: Male 42.43, Female 36.41'."""
    if tool == "summarize":
        groups = result.get("groups", [])
        if not groups:
            return "no rows"
        column = next(iter(groups[0]["columns"]))
        summaries = [g["columns"].get(column, {}) for g in groups]
        # Decide the measure from all groups, not the first: it may be empty (n = 0).
        metric = next(
            (
                m
                for m in ("mean", "median", "std", "min", "max")
                if any(s.get(m) is not None for s in summaries)
            ),
            None,
        )
        top_holder = next((s for s in summaries if s.get("proportions")), None)
        if metric is None and top_holder is not None:
            top = top_holder["proportions"][0]["value"]

            def share(summary: dict[str, Any]) -> str:
                hit = next((p for p in summary.get("proportions") or [] if p["value"] == top), None)
                if hit:
                    return f"{hit['proportion'] * 100:.1f}%"
                # Absent is 0% only if nothing was cut by the size cap and n > 0.
                if summary.get("n", 0) == 0 or (summary.get("other_count") or 0) > 0:
                    return "n/a"
                return "0%"

            head = f"share {column} = {top}"
            values = [(g, share(g["columns"][column])) for g in groups]
        elif metric is not None:
            head = f"{metric} {column}"
            values = [
                (
                    g,
                    "n/a"
                    if g["columns"][column].get(metric) is None
                    else _num(g["columns"][column][metric]),
                )
                for g in groups
            ]
        else:
            return f"{len(groups)} group(s)"
        if len(groups) == 1 and not groups[0]["key"]:
            n = groups[0]["columns"][column].get("n")
            return f"{head} = {values[0][1]} (n = {_num(n)})"
        shown = ", ".join(f"{_group_name(g['key'])} {v}" for g, v in values[:MAX_GROUPS_SHOWN])
        more = int(result.get("total_groups", len(groups))) - MAX_GROUPS_SHOWN
        return f"{head}: {shown}" + (f" (+{more} more)" if more > 0 else "")
    if tool == "create_view":
        text = f"{_num(result.get('row_count'))} of {_num(result.get('base_row_count'))} rows"
        excluded = sum(f.get("rows_excluded_missing", 0) for f in result.get("applied", []))
        return text + (f" · {_num(excluded)} excluded as missing" if excluded else "")
    if tool == "inspect_dataset":
        columns = result.get("columns", [])
        missing = sum(1 for c in columns if c.get("n_missing"))
        rows = _num(result.get("row_count"))
        return f"{rows} rows · {len(columns)} columns · {missing} with missing values"
    return ""


def describe(
    session: Session,
    node_type: str,
    node_id: str,
    data: dict[str, Any],
    snapshot: bool,
    pre: Prefetch | None = None,
) -> tuple[str, str]:
    """(label, subtitle) for one graph node. `pre` avoids per-node queries."""
    if node_type == "run":
        run = session.get(AnalysisRun, node_id)
        if pre is not None:
            question = pre.questions.get(node_id)
        else:
            question = session.scalar(
                select(ChatMessage.content).where(
                    ChatMessage.run_id == node_id, ChatMessage.role == "user"
                )
            )
        role = data.get("role")
        label = {"parent": "Earlier run", "child": "Challenge branch"}.get(
            role or "", "Challenge run" if run and run.parent_run_id else "Run"
        )
        status = data.get("status", run.status if run else "")
        marker = " (at this point)" if snapshot and run and status != run.status else ""
        return label, f"{short(question or '', 70)} · {status}{marker}"
    if node_type in ("user_message", "assistant_message"):
        message = session.get(ChatMessage, node_id)
        text = message.content if message else ""
        if node_type == "assistant_message":
            return "Answer (explanation not verified)", short(explanation_part(text))
        if pre is not None:
            is_challenge = node_id in pre.challenge_messages
        else:
            is_challenge = bool(
                session.scalar(select(Revision.id).where(Revision.challenge_message_id == node_id))
            )
        return ("Challenge" if is_challenge else "Question"), short(text)
    if node_type == "operation":
        tool = data.get("tool", "")
        if data.get("status") == "failed":
            code = (data.get("error") or {}).get("code", "error")
            return f"{tool} · failed", code
        args = data.get("args") or {}
        summary = operation_summary(tool, args)
        view = session.get(DatasetView, args["view_id"]) if args.get("view_id") else None
        if tool == "summarize" and view is not None:  # which rows it summarized
            summary += f" on {describe_filters(view.canonical_filters_json)}"
        return tool, summary
    if node_type == "evidence":
        evidence = session.get(Evidence, node_id)
        op = session.get(Operation, evidence.operation_id) if evidence else None
        label = "Evidence" + (" · earlier run" if data.get("role") == "ancestor" else "")
        if evidence is None or op is None:
            return label, ""
        return label, result_summary(op.tool_name, evidence.result_json)
    if node_type == "view":
        filters = data.get("filters") or []
        rows = data.get("row_count")
        label = "View" if filters else "All rows"
        return label, f"{describe_filters(filters)} ({_num(rows)} rows)"
    if node_type == "source":
        source = session.get(DatasetSource, node_id)
        return "Dataset", f"{source.name} · {_num(source.row_count)} rows" if source else node_id
    if node_type == "claim":
        label = {"challenged": "Challenged claim", "revised": "Earlier claim"}.get(
            data.get("role") or "", "Claim"
        )
        claim = session.get(Claim, node_id)
        return label, short(claim.text if claim else "")
    if node_type == "assumption":
        label = "Method caveat" if data.get("source") == "method_template" else "Stated caveat"
        assumption = session.get(Assumption, node_id)
        return label + " (not tested)", short(assumption.text if assumption else "")
    if node_type == "verdict":
        return f"Verdict: {data.get('kind', '')}", short(data.get("rationale") or "")
    return node_type, ""

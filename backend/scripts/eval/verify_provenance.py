"""Provenance integrity checks over one or more TraceVA databases (M5, part D).

For every database:
1. replay: every evidence record's operation, re-executed with its stored arguments
   on the hash-verified dataset, returns an identical result (in a transaction that
   is rolled back, so verification writes nothing)
2. links: every claim citation, operation input, revision, and timeline entity
   resolves; every citation stays within the claim's run and its ancestors
3. timeline: per conversation, sequence numbers run 1..n without gaps
4. immutability: for evaluation folders, each challenged run's records hash to the
   digest the runner recorded just before the challenge

Usage (from backend/):
    python scripts/eval/verify_provenance.py --out <run_eval output folder>
    python scripts/eval/verify_provenance.py --db path/to/traceva.db
Exits 1 if any check fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.tool_registry import execute
from app.analysis.tools import ToolContext
from app.config import get_settings
from app.db.models import (
    AnalysisRun,
    Assumption,
    ChatMessage,
    Claim,
    ClaimEvidence,
    DatasetSource,
    DatasetView,
    Evidence,
    Operation,
    Revision,
    RevisionVerdict,
    TimelineEvent,
)
from app.db.session import create_app_engine, create_session_factory

ENTITY_MODELS: dict[str, Any] = {
    "message": ChatMessage,
    "run": AnalysisRun,
    "operation": Operation,
    "view": DatasetView,
    "evidence": Evidence,
    "assumption": Assumption,
    "claim": Claim,
    "revision": Revision,
    "verdict": RevisionVerdict,
}


def run_digest(session: Session, run_id: str) -> str:
    """Hash of everything a run recorded: its status, messages, operations, evidence,
    claims, and citations. A later challenge must not change any of it."""
    run = session.get(AnalysisRun, run_id)
    assert run is not None
    ops = session.scalars(
        select(Operation).where(Operation.run_id == run_id).order_by(Operation.id)
    )
    claims = session.scalars(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id)).all()
    record = {
        "run": [run.status, run.error_json, str(run.completed_at)],
        "messages": [
            [m.id, m.role, m.content]
            for m in session.scalars(
                select(ChatMessage).where(ChatMessage.run_id == run_id).order_by(ChatMessage.id)
            )
        ],
        "operations": [
            [o.id, o.tool_name, o.args_json, o.status, o.error_json, o.output_ids_json] for o in ops
        ],
        "evidence": [
            [e.id, e.result_json]
            for e in session.scalars(
                select(Evidence)
                .join(Operation, Operation.id == Evidence.operation_id)
                .where(Operation.run_id == run_id)
                .order_by(Evidence.id)
            )
        ],
        "claims": [[c.id, c.text, c.status] for c in claims],
        "citations": sorted(
            [ce.claim_id, ce.evidence_id]
            for ce in session.scalars(
                select(ClaimEvidence).where(ClaimEvidence.claim_id.in_([c.id for c in claims]))
            )
        ),
    }
    text = json.dumps(record, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def lineage(session: Session, run_id: str) -> set[str]:
    seen: set[str] = set()
    current: str | None = run_id
    while current and current not in seen:
        seen.add(current)
        run = session.get(AnalysisRun, current)
        current = run.parent_run_id if run else None
    return seen


def check_database(url: str, data_dir: Path, max_rows: int) -> dict[str, Any]:
    sessions = create_session_factory(create_app_engine(url))
    problems: list[str] = []
    counts: dict[str, int] = defaultdict(int)
    with sessions() as session:
        # 1. replay
        ctx = ToolContext(session, data_dir, max_rows)
        pairs = session.execute(
            select(Operation, Evidence).join(Evidence, Evidence.operation_id == Operation.id)
        ).all()
        created: dict[str, list[tuple[Any, bool, str]]] = defaultdict(list)
        for op, ev in pairs:
            outcome = execute(ctx, op.tool_name, json.dumps(op.args_json))
            counts["evidence replayed"] += 1
            stored, replayed = ev.result_json, outcome.result
            if op.tool_name == "create_view" and replayed is not None:
                # `reused` describes the database when the view was requested, which a
                # replay cannot reproduce: the first request created the view, so on
                # replay it always exists. Compare everything else, and check `reused`
                # by its meaning below instead.
                stored = {k: v for k, v in stored.items() if k != "reused"}
                replayed = {k: v for k, v in replayed.items() if k != "reused"}
                created[ev.result_json["view_id"]].append(
                    (op.started_at, ev.result_json["reused"], ev.id)
                )
            if outcome.error is not None or replayed != stored:
                problems.append(f"replay differs: {ev.id} ({op.tool_name})")
        session.rollback()
        # A view is created exactly once: by its earliest create_view; later ones reuse it.
        for view_id, uses in created.items():
            uses.sort(key=lambda use: use[0])
            if [reused for _, reused, _ in uses] != [False] + [True] * (len(uses) - 1):
                problems.append(f"`reused` inconsistent for {view_id}: {[u[2] for u in uses]}")

        # 2. links
        for link in session.scalars(select(ClaimEvidence)):
            counts["citations"] += 1
            claim = session.get(Claim, link.claim_id)
            evidence = session.get(Evidence, link.evidence_id)
            source_op = session.get(Operation, evidence.operation_id) if evidence else None
            if claim is None or evidence is None or source_op is None:
                problems.append(f"citation does not resolve: {link.claim_id} -> {link.evidence_id}")
            elif source_op.run_id not in lineage(session, claim.run_id):
                problems.append(
                    f"citation outside the run's lineage: {link.claim_id} -> {link.evidence_id}"
                )
        for op in session.scalars(select(Operation)):
            for input_id in op.input_ids_json or []:
                kind: Any = DatasetSource if input_id.startswith("src_") else DatasetView
                if session.get(kind, input_id) is None:
                    problems.append(f"operation input does not resolve: {op.id} -> {input_id}")
        for revision in session.scalars(select(Revision)):
            counts["revisions"] += 1
            refs: list[tuple[str, Any]] = [
                (revision.parent_run_id, AnalysisRun),
                (revision.child_run_id, AnalysisRun),
                (revision.target_claim_id, Claim),
                (revision.challenge_message_id, ChatMessage),
            ]
            for ref, target in refs:
                if session.get(target, ref) is None:
                    problems.append(f"revision {revision.id} reference does not resolve: {ref}")
        # 3. timeline
        by_conversation: dict[str, list[int]] = defaultdict(list)
        for event in session.scalars(select(TimelineEvent)):
            counts["timeline events"] += 1
            by_conversation[event.conversation_id].append(event.sequence_no)
            if event.entity_type is not None:
                entity = ENTITY_MODELS.get(event.entity_type)
                if entity is None or session.get(entity, event.entity_id) is None:
                    problems.append(
                        f"timeline entity does not resolve: {event.id} ({event.entity_type})"
                    )
        for conversation, numbers in by_conversation.items():
            if sorted(numbers) != list(range(1, len(numbers) + 1)):
                problems.append(f"timeline gap in conversation {conversation}")
        counts["conversations"] = len(by_conversation)
    return {"counts": dict(counts), "problems": problems, "sessions": sessions}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="a run_eval output folder")
    group.add_argument("--db", type=Path, nargs="+", help="database file(s)")
    args = parser.parse_args()
    settings = get_settings()
    paths = sorted((args.out / "db").glob("*.db")) if args.out else args.db
    failed = False
    results = {}
    for path in paths:
        url = f"sqlite:///{path.resolve().as_posix()}"
        results[path.stem] = check_database(url, settings.data_dir, settings.max_tool_result_rows)

    immutability: list[str] = []
    checked = 0
    if args.out:
        log = args.out / "runs.jsonl"
        for line in log.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if "parent_digest" not in row:
                continue
            with results[row["dataset"]]["sessions"]() as session:
                checked += 1
                if run_digest(session, row["run_id"]) != row["parent_digest"]:
                    immutability.append(
                        f"{row['task']} trial {row['trial']}: run {row['run_id']} changed"
                    )

    lines = ["# Provenance integrity", ""]
    for name, result in results.items():
        counts = ", ".join(f"{v} {k}" for k, v in result["counts"].items())
        status = "ok" if not result["problems"] else f"{len(result['problems'])} problem(s)"
        lines.append(f"- **{name}**: {status} ({counts})")
        lines += [f"  - {p}" for p in result["problems"][:20]]
        failed |= bool(result["problems"])
    if args.out:
        status = "ok" if not immutability else f"{len(immutability)} changed"
        lines.append(
            f"- **challenged runs unchanged after their branch**: {status} ({checked} checked)"
        )
        lines += [f"  - {p}" for p in immutability]
        failed |= bool(immutability)
    text = "\n".join(lines) + "\n"
    print(text)
    if args.out:
        (args.out / "integrity.md").write_text(text, encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

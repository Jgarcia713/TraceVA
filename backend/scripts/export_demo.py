"""Export recorded real runs into a replay catalog for demo mode.

Writes model-visible responses (content and tool calls exactly as recorded) and each
operation's produced IDs. It contains no data rows and no reasoning text: reasoning was
never stored (ADR-004), and tool results are recomputed live during replay.

A challenge run is exported with its whole parent chain: the parents go in "runs" (or
"challenges" if they are challenges themselves), so the demo can replay the question
first and then offer the recorded challenge on the same claim.

Usage (from backend/):
    python scripts/export_demo.py run_abc... run_def... --out demo/catalog.json
    python scripts/export_demo.py run_xyz... --db sqlite:///../eval/.../admissions.db --append
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.agent.replay import CATALOG_VERSION, record_run
from app.config import get_settings
from app.db.models import AnalysisRun
from app.db.session import create_app_engine, create_session_factory


def export(run_ids: list[str], database_url: str) -> list[dict[str, Any]]:
    """Catalog entries for the runs and all their ancestors, parents first."""
    engine = create_app_engine(database_url)
    entries: dict[str, dict[str, Any]] = {}
    try:
        with create_session_factory(engine)() as db:
            for run_id in run_ids:
                chain: list[str] = []
                current: str | None = run_id
                while current is not None and current not in chain:
                    chain.append(current)
                    run = db.get(AnalysisRun, current)
                    current = run.parent_run_id if run else None
                for ancestor in reversed(chain):
                    if ancestor not in entries:
                        try:
                            entries[ancestor] = record_run(db, ancestor)
                        except ValueError as exc:
                            raise SystemExit(f"cannot export: {exc}") from exc
    finally:
        engine.dispose()
    return list(entries.values())


def merge(catalog: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Add entries to a catalog (same source run: replaced) and check the result."""
    existing = [*catalog.get("runs", []), *catalog.get("challenges", [])]
    by_source = {e["source_run_id"]: e for e in [*existing, *entries]}
    runs = [e for e in by_source.values() if e.get("parent_source_run_id") is None]
    challenges = [e for e in by_source.values() if e.get("parent_source_run_id") is not None]
    questions = [r["question"] for r in runs]
    if len(set(questions)) != len(questions):
        raise SystemExit("duplicate questions: replay matches by exact question text")
    for c in challenges:
        if c["parent_source_run_id"] not in by_source:
            raise SystemExit(f"challenge {c['source_run_id']}: its parent is not in the catalog")
    return {"version": CATALOG_VERSION, "runs": runs, "challenges": challenges}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_ids", nargs="+")
    parser.add_argument("--out", default="demo/catalog.json")
    parser.add_argument("--db", help="database URL to read from (default: DATABASE_URL)")
    parser.add_argument("--append", action="store_true", help="add to an existing catalog")
    args = parser.parse_args()
    out = Path(args.out)
    current: dict[str, Any] = {}
    if args.append and out.exists():
        current = json.loads(out.read_text(encoding="utf-8"))
        if current.get("version") != CATALOG_VERSION:
            raise SystemExit(f"{out}: unsupported catalog version {current.get('version')}")
    catalog = merge(current, export(args.run_ids, args.db or get_settings().database_url))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {len(catalog['runs'])} recorded runs and "
        f"{len(catalog['challenges'])} recorded challenges to {out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

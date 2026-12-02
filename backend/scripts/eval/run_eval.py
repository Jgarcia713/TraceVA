"""Run the M5 evaluation tasks through the real orchestrator and record what happened.

Each dataset gets its own SQLite database with only that dataset registered, because
every registered dataset is listed in the model's context. Every trial is a new
conversation. Pitfall scenarios run the question, then challenge the run's first claim
with the predefined challenge text, as a branch.

The runner records run IDs only; all scoring reads the provenance databases afterwards
(score.py), so a scoring change never needs a re-run. The output folder is resumable:
trials already recorded are skipped, and a folder created under a different
configuration (model, prompt, tool schemas, budgets, datasets) is refused, so results
from two configurations never mix.

Usage (from backend/, model settings from .env as for ask.py):
    python scripts/eval/run_eval.py --out ../eval/results/9b-final --trials 3
    python scripts/eval/run_eval.py --out <dir> --tasks A01,B02 --trials 1
    python scripts/eval/run_eval.py --out <dir> --smoke     # scripted model, no Ollama
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from smoke_model import SmokeModel
from sqlalchemy import select
from tasks import TASKS, Task
from verify_provenance import run_digest

from app.agent.model_client import LLMClient, OpenAICompatClient
from app.agent.orchestrator import AgentOrchestrator
from app.agent.prompts import PROMPT_VERSION
from app.agent.tool_registry import tool_schema_hash
from app.analysis.registry import DATASETS, register_dataset, root_view_id
from app.config import BACKEND_DIR, REPO_DIR, Settings, get_settings
from app.db.models import Claim
from app.db.session import create_app_engine, create_session_factory


def database(out: Path, dataset: str, settings: Settings) -> tuple[Settings, Any, str, str]:
    """Migrated database holding only `dataset`; returns settings, sessions, ids."""
    path = out / "db" / f"{dataset}.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{path.resolve().as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    scoped = settings.model_copy(update={"database_url": url})
    sessions = create_session_factory(create_app_engine(url))
    with sessions.begin() as session:
        source = register_dataset(session, dataset, scoped.data_dir)
        return scoped, sessions, source.id, root_view_id(session, source.id)


def manifest(settings: Settings, smoke: bool) -> dict[str, Any]:
    """Everything that must be identical for trials to be comparable."""
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_DIR, capture_output=True, text=True
    ).stdout.strip()
    return {
        "model": "smoke" if smoke else settings.llm_model,
        "thinking": settings.llm_thinking,
        "temperature": settings.llm_temperature,
        "context_tokens": settings.llm_context_tokens,
        "prompt_version": PROMPT_VERSION,
        "tool_schema_hash": tool_schema_hash(),
        "challenge_tool_schema_hash": tool_schema_hash(challenge=True),
        "budgets": {
            "max_agent_steps": settings.max_agent_steps,
            "max_run_seconds": settings.max_run_seconds,
            "max_tool_calls_per_step": settings.max_tool_calls_per_step,
            "max_tool_result_rows": settings.max_tool_result_rows,
            "max_tool_result_chars": settings.max_tool_result_chars,
        },
        "datasets": {n: s.sha256 for n, s in DATASETS.items() if not s.test_fixture},
        "code_commit_at_start": commit,  # informational; not compared
    }


def check_manifest(out: Path, current: dict[str, Any]) -> None:
    path = out / "manifest.json"
    if not path.exists():
        path.write_text(json.dumps(current, indent=2), encoding="utf-8")
        return
    stored = json.loads(path.read_text(encoding="utf-8"))
    keys = [k for k in current if k != "code_commit_at_start"]
    changed = [k for k in keys if stored.get(k) != current[k]]
    if changed:
        sys.exit(f"refusing to mix configurations in {out}: changed {changed}. Use a new --out.")


def done_trials(log: Path) -> set[tuple[str, int]]:
    if not log.exists():
        return set()
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return {(r["task"], r["trial"]) for r in rows}


def first_claim(sessions: Any, run_id: str) -> str | None:
    with sessions() as session:
        return session.scalar(
            select(Claim.id).where(Claim.run_id == run_id).order_by(Claim.sequence_no).limit(1)
        )


def run_task(
    task: Task, trial: int, db: tuple[Settings, Any, str, str], smoke: bool
) -> dict[str, Any]:
    settings, sessions, source_id, root = db

    def llm(challenge: bool) -> LLMClient:
        if smoke:
            return SmokeModel(task, root, source_id, challenge)  # type: ignore[return-value]
        return OpenAICompatClient(settings)

    row: dict[str, Any] = {"task": task.id, "trial": trial, "dataset": task.dataset}
    started = time.monotonic()
    orchestrator = AgentOrchestrator(sessions, llm(False), settings)
    result = orchestrator.run(orchestrator.start(task.question))
    row.update(
        run_id=result.run_id, status=str(result.status), wall_s=round(time.monotonic() - started, 2)
    )
    if task.challenge is None:
        return row
    claim_id = first_claim(sessions, result.run_id)
    row["challenged_claim_id"] = claim_id
    if claim_id is None:
        row["challenge_status"] = "skipped: no claim to challenge"
        return row
    with sessions() as session:  # the challenge must leave these records untouched
        row["parent_digest"] = run_digest(session, result.run_id)
    started = time.monotonic()
    branch = AgentOrchestrator(sessions, llm(True), settings)
    child = branch.run(branch.start_challenge(result.run_id, claim_id, task.challenge))
    row.update(
        challenge_run_id=child.run_id,
        challenge_status=str(child.status),
        challenge_wall_s=round(time.monotonic() - started, 2),
    )
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tasks", default="", help="comma-separated task IDs (default: all)")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--smoke", action="store_true", help="scripted model; no Ollama")
    args = parser.parse_args()

    settings = get_settings()
    selected = [TASKS[t] for t in args.tasks.split(",") if t] or list(TASKS.values())
    args.out.mkdir(parents=True, exist_ok=True)
    check_manifest(args.out, manifest(settings, args.smoke))
    log = args.out / "runs.jsonl"
    done = done_trials(log)
    databases: dict[str, tuple[Settings, Any, str, str]] = {}

    # Trial-major order: a stopped session leaves every task with similar coverage.
    for trial in range(1, args.trials + 1):
        for task in selected:
            if (task.id, trial) in done:
                continue
            if task.dataset not in databases:
                databases[task.dataset] = database(args.out, task.dataset, settings)
            row = run_task(task, trial, databases[task.dataset], args.smoke)
            row["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
            print(
                f"{task.id} trial {trial}: {row['status']}"
                + (f" / challenge {row.get('challenge_status')}" if task.challenge else "")
                + f"  ({row['wall_s']} s)",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())

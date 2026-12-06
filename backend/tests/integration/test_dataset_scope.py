"""Dataset scope: a run (and its challenge branches) can be limited to one dataset."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.model_client import FakeLLMClient, ModelResponse, ScriptStep, tool_call
from app.agent.orchestrator import AgentOrchestrator, RunStatus, UnknownDatasetSourceError
from app.analysis.registry import DATASETS, register_dataset, root_view_id
from app.config import Settings
from app.db.models import AnalysisRun
from app.main import create_app
from tests.reference import FIXTURES_DIR

Messages = Sequence[dict[str, Any]]
API = "/api/v1"


def calls(*tc: Any) -> ModelResponse:
    return ModelResponse(tool_calls=list(tc))


@pytest.fixture
def two_datasets(
    session_factory: sessionmaker[Session], sample_ids: dict[str, str]
) -> dict[str, dict[str, str]]:
    """The Adult fixture plus a renamed copy of it, both registered."""
    with session_factory.begin() as db:
        spec = dataclasses.replace(DATASETS["adult_sample"], name="adult_sample_copy")
        other = register_dataset(db, spec.name, FIXTURES_DIR, spec=spec)
        copy = {"source_id": other.id, "view_id": root_view_id(db, other.id)}
    return {"adult_sample": sample_ids, "adult_sample_copy": copy}


def system_text(messages: Messages) -> str:
    return "\n".join(str(m["content"]) for m in messages if m["role"] == "system")


def mean_age(view_id: str) -> list[ScriptStep]:
    def answer(messages: Messages) -> ModelResponse:
        ev = json.loads([m for m in messages if m["role"] == "tool"][-1]["content"])
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "Mean age.",
                    "claims": [{"text": "Mean age is N.", "evidence_ids": [ev["evidence_id"]]}],
                },
            )
        )

    return [
        calls(
            tool_call("summarize", {"view_id": view_id, "columns": ["age"], "metrics": ["mean"]})
        ),
        answer,
    ]


def config_datasets(session_factory: sessionmaker[Session], run_id: str) -> list[str]:
    with session_factory() as db:
        run = db.get(AnalysisRun, run_id)
        assert run is not None
        return [d["source_id"] for d in run.config_json["datasets"]]


def test_scoped_run_sees_only_the_chosen_dataset(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    copy = two_datasets["adult_sample_copy"]
    llm = FakeLLMClient(mean_age(copy["view_id"]))
    orchestrator = AgentOrchestrator(session_factory, llm, settings)
    result = orchestrator.run(orchestrator.start("Mean age?", dataset_ids=[copy["source_id"]]))
    assert result.status == RunStatus.COMPLETED
    prompt = system_text(llm.requests[0])
    assert "adult_sample_copy:" in prompt and "- adult_sample:" not in prompt
    assert config_datasets(session_factory, result.run_id) == [copy["source_id"]]


def test_unscoped_run_sees_every_dataset(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    llm = FakeLLMClient(mean_age(two_datasets["adult_sample"]["view_id"]))
    result = AgentOrchestrator(session_factory, llm, settings).ask("Mean age?")
    assert config_datasets(session_factory, result.run_id) == [
        two_datasets["adult_sample"]["source_id"],
        two_datasets["adult_sample_copy"]["source_id"],
    ]


def test_unknown_dataset_is_rejected_before_any_run(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> None:
    orchestrator = AgentOrchestrator(session_factory, FakeLLMClient([]), settings)
    with pytest.raises(UnknownDatasetSourceError):
        orchestrator.start("Mean age?", dataset_ids=["src_nope"])
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(AnalysisRun)) == 0


def test_challenge_inherits_the_parent_scope(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    copy = two_datasets["adult_sample_copy"]
    parent_llm = FakeLLMClient(mean_age(copy["view_id"]))
    parent = AgentOrchestrator(session_factory, parent_llm, settings)
    original = parent.run(parent.start("Mean age?", dataset_ids=[copy["source_id"]]))
    (claim,) = original.claim_ids

    def confirm(messages: Messages) -> ModelResponse:
        brief = next(
            str(m["content"]) for m in messages if "The user challenges" in str(m["content"])
        )
        ev = next(w for w in brief.split() if w.startswith("ev_"))
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "Holds.",
                    "claims": [{"text": "Mean age stands.", "evidence_ids": [ev.strip(".,;:)")]}],
                    "verdict_kind": "confirms",
                    "verdict_rationale": "Same evidence.",
                },
            )
        )

    llm = FakeLLMClient([confirm])
    child = AgentOrchestrator(session_factory, llm, settings)
    pending = child.start_challenge(original.run_id, claim, "Outliers?")
    assert config_datasets(session_factory, pending.run_id) == [copy["source_id"]]
    child.run(pending)
    prompt = system_text(llm.requests[0])
    assert "adult_sample_copy:" in prompt and "- adult_sample:" not in prompt


def test_api_scopes_a_message_and_rejects_unknown_datasets(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    copy = two_datasets["adult_sample_copy"]
    with TestClient(create_app(settings, llm_factory=lambda: FakeLLMClient([]))) as client:
        conv = client.post(f"{API}/conversations").json()["id"]
        unknown = client.post(
            f"{API}/conversations/{conv}/messages",
            json={"content": "Mean age?", "dataset_id": "src_nope"},
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "UNKNOWN_SOURCE"
        accepted = client.post(
            f"{API}/conversations/{conv}/messages",
            json={"content": "Mean age?", "dataset_id": copy["source_id"]},
        )
        assert accepted.status_code == 202
        run_id = accepted.json()["run_id"]
    assert config_datasets(session_factory, run_id) == [copy["source_id"]]


def test_empty_scope_is_rejected(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> None:
    with pytest.raises(ValueError):
        AgentOrchestrator(session_factory, FakeLLMClient([]), settings).start("Q", dataset_ids=[])


def test_replay_rejects_a_recording_outside_the_scope(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    """A question recorded on adult_sample cannot replay in a run scoped to the copy:
    the recorded IDs would not map (review finding)."""
    from app.agent.replay import RecordedRun, ReplayLLMClient, UnknownDemoQuestionError, record_run

    adult = two_datasets["adult_sample"]
    orchestrator = AgentOrchestrator(
        session_factory, FakeLLMClient(mean_age(adult["view_id"])), settings
    )
    done = orchestrator.run(orchestrator.start("Mean age?", dataset_ids=[adult["source_id"]]))
    assert done.status == RunStatus.COMPLETED
    with session_factory() as db:
        recorded = RecordedRun(**record_run(db, done.run_id))
    replay = AgentOrchestrator(session_factory, ReplayLLMClient({"Mean age?": recorded}), settings)
    copy_id = two_datasets["adult_sample_copy"]["source_id"]
    with pytest.raises(UnknownDemoQuestionError, match="recorded on adult_sample"):
        replay.start("Mean age?", dataset_ids=[copy_id])
    assert replay.start("Mean age?", dataset_ids=[adult["source_id"]]).run_id


def test_challenge_is_refused_when_the_parent_dataset_is_gone(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    from app.agent.orchestrator import ChallengeNotAllowedError

    copy = two_datasets["adult_sample_copy"]
    parent = AgentOrchestrator(session_factory, FakeLLMClient(mean_age(copy["view_id"])), settings)
    original = parent.run(parent.start("Mean age?", dataset_ids=[copy["source_id"]]))
    with session_factory.begin() as db:
        run = db.get(AnalysisRun, original.run_id)
        assert run is not None
        run.config_json = {
            **run.config_json,
            "dataset_scope": ["src_gone"],
        }
    with pytest.raises(ChallengeNotAllowedError) as info:
        AgentOrchestrator(session_factory, FakeLLMClient([]), settings).start_challenge(
            original.run_id, original.claim_ids[0], "Outliers?"
        )
    assert info.value.code == "DATASET_UNAVAILABLE"


def test_a_conversation_keeps_one_scope(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    """Earlier turns name their scope's IDs, so a conversation cannot switch (review)."""
    from app.agent.orchestrator import DatasetScopeChangedError

    adult, copy = two_datasets["adult_sample"], two_datasets["adult_sample_copy"]
    first = AgentOrchestrator(session_factory, FakeLLMClient(mean_age(adult["view_id"])), settings)
    done = first.run(first.start("Mean age?", dataset_ids=[adult["source_id"]]))
    again = AgentOrchestrator(session_factory, FakeLLMClient([]), settings)
    for other in ([copy["source_id"]], None):
        with pytest.raises(DatasetScopeChangedError):
            again.start("And now?", done.conversation_id, dataset_ids=other)
    with pytest.raises(UnknownDatasetSourceError):  # 404 before 409 (review finding)
        again.start("And now?", done.conversation_id, dataset_ids=["src_nope"])
    assert again.start("And now?", done.conversation_id, dataset_ids=[adult["source_id"]])


def test_unscoped_runs_record_no_scope_and_branch_unscoped(
    session_factory: sessionmaker[Session],
    settings: Settings,
    two_datasets: dict[str, dict[str, str]],
) -> None:
    """Unscoped run configs are unchanged, and their challenges see every dataset,
    including one missing from the parent's list (review finding)."""
    adult = two_datasets["adult_sample"]
    parent = AgentOrchestrator(session_factory, FakeLLMClient(mean_age(adult["view_id"])), settings)
    original = parent.run(parent.start("Mean age?"))
    with session_factory.begin() as db:
        run = db.get(AnalysisRun, original.run_id)
        assert run is not None and "dataset_scope" not in run.config_json
        run.config_json = {**run.config_json, "datasets": run.config_json["datasets"][:1]}
    pending = AgentOrchestrator(session_factory, FakeLLMClient([]), settings).start_challenge(
        original.run_id, original.claim_ids[0], "Outliers?"
    )
    assert len(config_datasets(session_factory, pending.run_id)) == 2

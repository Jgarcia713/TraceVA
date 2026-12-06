"""Demo replay: recorded model responses, live re-execution, ID remapping, demo API."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.model_client import FakeLLMClient, ModelResponse, ScriptStep, tool_call
from app.agent.orchestrator import AgentOrchestrator, RunStatus
from app.agent.replay import (
    CATALOG_VERSION,
    RecordedRun,
    ReplayLLMClient,
    UnknownDemoQuestionError,
    record_run,
)
from app.config import Settings
from app.db.models import AnalysisRun, Claim, ClaimEvidence, Evidence, Operation
from app.main import create_app

API = "/api/v1"
QUESTION = "Hours for people over 40?"
Messages = Sequence[dict[str, Any]]


def calls(*tc: Any) -> ModelResponse:
    return ModelResponse(tool_calls=list(tc))


def payloads(messages: Messages) -> list[dict[str, Any]]:
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool"]


def original_script(view_id: str) -> list[ScriptStep]:
    """A 'real' run: a failed call, a view, a summary, and a cited answer."""

    def summarize(messages: Messages) -> ModelResponse:
        new_view = payloads(messages)[-1]["result"]["view_id"]
        return calls(
            tool_call(
                "summarize",
                {"view_id": new_view, "columns": ["hours_per_week"], "metrics": ["mean"]},
            )
        )

    def answer(messages: Messages) -> ModelResponse:
        ids = [p["evidence_id"] for p in payloads(messages) if "evidence_id" in p]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "x",
                    "claims": [{"text": "Over-40s average N hours.", "evidence_ids": ids}],
                },
            )
        )

    return [
        calls(
            tool_call(
                "create_view",
                {
                    "view_id": "view_invented",
                    "filters": [{"column": "age", "op": "gt", "value": 40}],
                },
            )
        ),
        calls(
            tool_call(
                "create_view",
                {"view_id": view_id, "filters": [{"column": "age", "op": "gt", "value": 40}]},
            )
        ),
        summarize,
        answer,
    ]


@pytest.fixture
def recorded(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> RecordedRun:
    result = AgentOrchestrator(
        session_factory, FakeLLMClient(original_script(sample_ids["view_id"])), settings
    ).ask(QUESTION)
    assert result.status == RunStatus.COMPLETED
    with session_factory() as db:
        return RecordedRun(**record_run(db, result.run_id))


def test_replay_reexecutes_live_and_remaps_ids(
    session_factory: sessionmaker[Session], settings: Settings, recorded: RecordedRun
) -> None:
    replay = ReplayLLMClient({QUESTION: recorded})
    result = AgentOrchestrator(session_factory, replay, settings).ask(QUESTION)
    assert result.status == RunStatus.COMPLETED

    with session_factory() as db:
        run = db.get(AnalysisRun, result.run_id)
        assert run is not None
        assert run.config_json["llm"]["provider"] == "replay"
        assert run.config_json["llm"]["replayed_run_id"] == recorded.source_run_id
        ops = db.scalars(
            select(Operation).where(Operation.run_id == run.id).order_by(Operation.sequence_no)
        ).all()
        # The original model's mistake is re-validated live, not skipped.
        assert [o.status for o in ops] == ["failed", "succeeded", "succeeded"]
        (claim,) = db.scalars(select(Claim).where(Claim.run_id == run.id)).all()
        cited = set(
            db.scalars(select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == claim.id))
        )
        live = set(
            db.scalars(select(Evidence.id).join(Operation).where(Operation.run_id == run.id))
        )
        original = {o["evidence_id"] for o in recorded.op_ids if o["evidence_id"]}
    assert cited == live and not (cited & original)  # cites the new evidence only


def test_dataset_ids_are_mapped_by_name(
    session_factory: sessionmaker[Session],
    settings: Settings,
    recorded: RecordedRun,
    sample_ids: dict[str, str],
) -> None:
    """A catalog recorded on another database uses other dataset IDs."""
    old_view = "view_" + "0" * 32
    steps = json.loads(json.dumps(recorded.steps).replace(sample_ids["view_id"], old_view))
    foreign = RecordedRun(
        **{
            **recorded.__dict__,
            "steps": steps,
            "datasets": [
                {"name": "adult_sample", "source_id": "src_" + "0" * 32, "root_view_id": old_view}
            ],
        }
    )
    result = AgentOrchestrator(session_factory, ReplayLLMClient({QUESTION: foreign}), settings).ask(
        QUESTION
    )
    assert result.status == RunStatus.COMPLETED


def test_unknown_question_is_rejected_up_front(
    session_factory: sessionmaker[Session], settings: Settings, recorded: RecordedRun
) -> None:
    with pytest.raises(UnknownDemoQuestionError):
        AgentOrchestrator(session_factory, ReplayLLMClient({QUESTION: recorded}), settings).start(
            "Something else?"
        )


def test_demo_api_end_to_end(
    session_factory: sessionmaker[Session],
    settings: Settings,
    recorded: RecordedRun,
    tmp_path: Path,
) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps({"version": CATALOG_VERSION, "runs": [recorded.__dict__]}), encoding="utf-8"
    )
    demo = settings.model_copy(
        update={"llm_provider": "replay", "demo_catalog_path": catalog, "demo_step_delay_s": 0.0}
    )
    with TestClient(create_app(demo)) as client:
        info = client.get(f"{API}/demo").json()
        assert info["enabled"] and info["notice"]
        assert [q["question"] for q in info["questions"]] == [QUESTION]
        assert [q["dataset"] for q in info["questions"]] == ["adult_sample"]

        conv = client.post(f"{API}/conversations").json()["id"]
        unknown = client.post(
            f"{API}/conversations/{conv}/messages", json={"content": "Not recorded?"}
        )
        assert unknown.status_code == 422
        assert unknown.json()["error"]["code"] == "DEMO_UNKNOWN_QUESTION"

        run_id = client.post(
            f"{API}/conversations/{conv}/messages", json={"content": QUESTION}
        ).json()["run_id"]
        deadline = time.monotonic() + 15
        while (run := client.get(f"{API}/runs/{run_id}").json())["status"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert run["status"] == "completed"

        claim = run["claims"][0]
        charts = client.get(f"{API}/claims/{claim['id']}/charts").json()["charts"]
        assert charts and charts[0]["chart_type"] == "bar"
        summary_ev = next(
            o["evidence_id"] for o in run["operations"] if o["tool_name"] == "summarize"
        )
        assert client.get(f"{API}/evidence/{summary_ev}/chart").status_code == 200
        view_ev = next(
            o["evidence_id"]
            for o in run["operations"]
            if o["tool_name"] == "create_view" and o["evidence_id"]
        )
        no_chart = client.get(f"{API}/evidence/{view_ev}/chart")
        assert no_chart.status_code == 404 and no_chart.json()["error"]["code"] == "NO_CHART"


def test_demo_disabled_by_default() -> None:
    from app.config import Settings as S
    from tests.reference import FIXTURES_DIR

    with TestClient(create_app(S(data_dir=FIXTURES_DIR, database_url="sqlite:///:memory:"))) as c:
        assert c.get(f"{API}/demo").json() == {
            "enabled": False,
            "notice": None,
            "questions": [],
            "challenges": [],
        }


def test_unknown_conversation_takes_precedence_over_demo_question(
    session_factory: sessionmaker[Session], settings: Settings, recorded: RecordedRun
) -> None:
    from app.agent.orchestrator import UnknownConversationError

    agent = AgentOrchestrator(session_factory, ReplayLLMClient({QUESTION: recorded}), settings)
    with pytest.raises(UnknownConversationError):
        agent.start("Not recorded?", conversation_id="conv_nope")


# --- recorded challenges ------------------------------------------------------------------

CHALLENGE = "Is that mean distorted by outliers?"


def challenge_brief(messages: Messages) -> str:
    return next(str(m["content"]) for m in messages if "The user challenges" in str(m["content"]))


def challenge_script(root_view: str) -> list[ScriptStep]:
    """A 'real' challenge: a new summary on the PARENT's view, then an answer that cites
    parent and new evidence and revises the parent's claim (all IDs from the brief)."""

    def median(messages: Messages) -> ModelResponse:
        view = next(
            w
            for w in challenge_brief(messages).split('"')
            if w.startswith("view_") and w not in ("view_id", root_view)
        )
        return calls(
            tool_call(
                "summarize", {"view_id": view, "columns": ["hours_per_week"], "metrics": ["median"]}
            )
        )

    def answer(messages: Messages) -> ModelResponse:
        text = challenge_brief(messages)
        words = text.replace("(", " ").replace(")", " ").replace(":", " ").split()
        parent_ev = next(w for w in words if w.startswith("ev_"))
        target = next(w for w in words if w.startswith("clm_"))
        new_ev = payloads(messages)[-1]["evidence_id"]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "The median is lower than the mean.",
                    "claims": [
                        {
                            "text": "The median is lower than the mean.",
                            "evidence_ids": [parent_ev, new_ev],
                            "revises_claim_id": target,
                            "revision_kind": "weakens",
                        }
                    ],
                    "verdict_kind": "weakens",
                    "verdict_rationale": "Median below mean.",
                },
            )
        )

    return [median, answer]


@pytest.fixture
def recorded_challenge(
    session_factory: sessionmaker[Session],
    settings: Settings,
    sample_ids: dict[str, str],
) -> tuple[RecordedRun, RecordedRun]:
    parent = AgentOrchestrator(
        session_factory, FakeLLMClient(original_script(sample_ids["view_id"])), settings
    ).ask(QUESTION)
    agent = AgentOrchestrator(
        session_factory, FakeLLMClient(challenge_script(sample_ids["view_id"])), settings
    )
    child = agent.run(agent.start_challenge(parent.run_id, parent.claim_ids[0], CHALLENGE))
    assert child.status == RunStatus.COMPLETED
    with session_factory() as db:
        return (
            RecordedRun(**record_run(db, parent.run_id)),
            RecordedRun(**record_run(db, child.run_id)),
        )


def replay_parent(
    session_factory: sessionmaker[Session],
    settings: Settings,
    recorded: tuple[RecordedRun, RecordedRun],
) -> Any:
    parent, challenge = recorded
    client = ReplayLLMClient({QUESTION: parent}, challenges=[challenge])
    result = AgentOrchestrator(session_factory, client, settings).ask(QUESTION)
    assert result.status == RunStatus.COMPLETED
    return result


def test_recorded_challenge_replays_with_parent_ids_mapped(
    session_factory: sessionmaker[Session],
    settings: Settings,
    recorded_challenge: tuple[RecordedRun, RecordedRun],
) -> None:
    from app.db.models import ClaimRevision

    parent_rec, challenge_rec = recorded_challenge
    assert challenge_rec.parent_source_run_id == parent_rec.source_run_id
    assert challenge_rec.target_claim_index == 0
    assert challenge_rec.target_claim_text == "Over-40s average N hours."

    live_parent = replay_parent(session_factory, settings, recorded_challenge)
    client = ReplayLLMClient({QUESTION: parent_rec}, challenges=[challenge_rec])
    agent = AgentOrchestrator(session_factory, client, settings)
    pending = agent.start_challenge(live_parent.run_id, live_parent.claim_ids[0], CHALLENGE)
    child = agent.run(pending)
    assert child.status == RunStatus.COMPLETED, child

    with session_factory() as db:
        run = db.get(AnalysisRun, child.run_id)
        assert run is not None
        assert run.config_json["llm"]["replayed_run_id"] == challenge_rec.source_run_id
        ops = db.scalars(select(Operation).where(Operation.run_id == child.run_id)).all()
        assert [o.status for o in ops] == ["succeeded"]  # the parent's view was mapped
        (claim,) = db.scalars(select(Claim).where(Claim.run_id == child.run_id)).all()
        cited = set(
            db.scalars(select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == claim.id))
        )
        live_parent_ev = set(
            db.scalars(
                select(Evidence.id).join(Operation).where(Operation.run_id == live_parent.run_id)
            )
        )
        (link,) = db.scalars(select(ClaimRevision).where(ClaimRevision.claim_id == claim.id)).all()
    recorded_parent_ev = {o["evidence_id"] for o in parent_rec.op_ids if o["evidence_id"]}
    assert cited & live_parent_ev and not (cited & recorded_parent_ev)
    assert link.revised_claim_id == live_parent.claim_ids[0]  # not the recorded claim


def test_unrecorded_challenges_are_rejected_up_front(
    session_factory: sessionmaker[Session],
    settings: Settings,
    recorded_challenge: tuple[RecordedRun, RecordedRun],
    sample_ids: dict[str, str],
) -> None:
    from app.agent.replay import UnknownDemoChallengeError

    parent_rec, challenge_rec = recorded_challenge
    live_parent = replay_parent(session_factory, settings, recorded_challenge)
    agent = AgentOrchestrator(
        session_factory,
        ReplayLLMClient({QUESTION: parent_rec}, challenges=[challenge_rec]),
        settings,
    )
    with pytest.raises(UnknownDemoChallengeError):  # other text
        agent.start_challenge(live_parent.run_id, live_parent.claim_ids[0], "Other doubt?")
    # A run that was not replayed from the recorded parent (here: a fake-model run).
    other = AgentOrchestrator(
        session_factory, FakeLLMClient(original_script(sample_ids["view_id"])), settings
    ).ask(QUESTION)
    with pytest.raises(UnknownDemoChallengeError):
        agent.start_challenge(other.run_id, other.claim_ids[0], CHALLENGE)


def test_demo_api_offers_and_replays_recorded_challenges(
    settings: Settings,
    recorded_challenge: tuple[RecordedRun, RecordedRun],
    tmp_path: Path,
) -> None:
    parent_rec, challenge_rec = recorded_challenge
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "version": CATALOG_VERSION,
                "runs": [parent_rec.__dict__],
                "challenges": [challenge_rec.__dict__],
            }
        ),
        encoding="utf-8",
    )
    demo = settings.model_copy(
        update={"llm_provider": "replay", "demo_catalog_path": catalog, "demo_step_delay_s": 0.0}
    )

    def wait(client: TestClient, run_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 15
        while (run := client.get(f"{API}/runs/{run_id}").json())["status"] == "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        return dict(run)

    with TestClient(create_app(demo)) as client:
        (offer,) = client.get(f"{API}/demo").json()["challenges"]
        assert offer == {
            "question": QUESTION,
            "claim_text": "Over-40s average N hours.",
            "claim_index": 0,
            "challenge": CHALLENGE,
            "original_model": "scripted",
            "dataset": "adult_sample",
        }
        conv = client.post(f"{API}/conversations").json()["id"]
        run_id = client.post(
            f"{API}/conversations/{conv}/messages", json={"content": QUESTION}
        ).json()["run_id"]
        claim = wait(client, run_id)["claims"][0]
        refused = client.post(
            f"{API}/runs/{run_id}/challenges",
            json={"target_claim_id": claim["id"], "content": "Not recorded?"},
        )
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "DEMO_UNKNOWN_CHALLENGE"
        child = client.post(
            f"{API}/runs/{run_id}/challenges",
            json={"target_claim_id": claim["id"], "content": CHALLENGE},
        ).json()["run_id"]
        assert wait(client, child)["status"] == "completed"

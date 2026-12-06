"""M4: challenge branches, ancestor citation scope, verdicts, revisions, compare, API."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.model_client import FakeLLMClient, ModelResponse, ScriptStep, tool_call
from app.agent.orchestrator import (
    AgentOrchestrator,
    ChallengeNotAllowedError,
    ConversationBusyError,
    RunResult,
    RunStatus,
    UnknownClaimError,
    UnknownRunError,
)
from app.agent.tool_registry import tool_schema_hash
from app.config import Settings
from app.db.models import (
    AnalysisRun,
    Assumption,
    Claim,
    ClaimEvidence,
    ClaimRevision,
    Evidence,
    Operation,
    Revision,
    RevisionVerdict,
    TimelineEvent,
)
from app.main import create_app
from app.provenance.compare import compare_runs
from app.provenance.graph import claim_assumptions, run_graph

Messages = Sequence[dict[str, Any]]
API = "/api/v1"


def calls(*tc: Any) -> ModelResponse:
    return ModelResponse(tool_calls=list(tc))


def payloads(messages: Messages) -> list[dict[str, Any]]:
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool"]


def agent(
    sessions: sessionmaker[Session], settings: Settings, script: list[ScriptStep]
) -> tuple[AgentOrchestrator, FakeLLMClient]:
    llm = FakeLLMClient(script)
    return AgentOrchestrator(sessions, llm, settings), llm


def original_script(view_id: str) -> list[ScriptStep]:
    """workclass != Private (excludes missing rows) -> mean hours -> one claim."""

    def summarize(messages: Messages) -> ModelResponse:
        view = payloads(messages)[-1]["result"]["view_id"]
        return calls(
            tool_call(
                "summarize", {"view_id": view, "columns": ["hours_per_week"], "metrics": ["mean"]}
            )
        )

    def answer(messages: Messages) -> ModelResponse:
        ev = payloads(messages)[-1]["evidence_id"]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "Non-private workers average N hours.",
                    "claims": [
                        {"text": "Non-private workers average N hours.", "evidence_ids": [ev]}
                    ],
                    "caveats": ["Association only."],
                },
            )
        )

    return [
        calls(
            tool_call(
                "create_view",
                {
                    "view_id": view_id,
                    "filters": [{"column": "workclass", "op": "ne", "value": "Private"}],
                },
            )
        ),
        summarize,
        answer,
    ]


def brief(messages: Messages) -> str:
    """The model-visible challenge brief (not necessarily the last message)."""
    return next(
        m["content"]
        for m in messages
        if m["role"] == "user" and "The user challenges" in m["content"]
    )


def parent_ev(messages: Messages) -> str:
    return next(w for w in brief(messages).split() if w.startswith("ev_"))


def confirm_citing_parent(kind: str = "confirms") -> ScriptStep:
    """Answer a challenge without new tools, citing the parent's listed evidence."""

    def step(messages: Messages) -> ModelResponse:
        ev = parent_ev(messages)
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "The original result holds.",
                    "claims": [{"text": "The mean stands.", "evidence_ids": [ev]}],
                    "verdict_kind": kind,
                    "verdict_rationale": "Same evidence, same mean.",
                },
            )
        )

    return step


def snapshot(db: Session, run_id: str) -> dict[str, Any]:
    """Everything a challenge must never change about an earlier run."""
    run = db.get(AnalysisRun, run_id)
    assert run is not None
    return {
        "run": (run.status, run.completed_at, run.error_json, run.parent_run_id),
        "claims": [
            (c.id, c.text, c.status)
            for c in db.scalars(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id))
        ],
        "ops": [
            (o.id, o.status, o.args_json, o.output_ids_json)
            for o in db.scalars(
                select(Operation).where(Operation.run_id == run_id).order_by(Operation.id)
            )
        ],
        "evidence": [
            (e.id, e.result_json)
            for e in db.scalars(
                select(Evidence)
                .join(Operation)
                .where(Operation.run_id == run_id)
                .order_by(Evidence.id)
            )
        ],
        "citations": sorted(
            db.execute(
                select(ClaimEvidence.claim_id, ClaimEvidence.evidence_id)
                .join(Claim, Claim.id == ClaimEvidence.claim_id)
                .where(Claim.run_id == run_id)
            ).all()
        ),
        "assumptions": [
            (a.id, a.text)
            for a in db.scalars(
                select(Assumption).where(Assumption.run_id == run_id).order_by(Assumption.id)
            )
        ],
        "events": [
            (e.sequence_no, e.event_type, e.entity_id)
            for e in db.scalars(
                select(TimelineEvent)
                .where(TimelineEvent.run_id == run_id)
                .order_by(TimelineEvent.sequence_no)
            )
        ],
    }


@pytest.fixture
def original(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> RunResult:
    result = agent(session_factory, settings, original_script(sample_ids["view_id"]))[0].ask("Q")
    assert result.status == RunStatus.COMPLETED
    return result


def challenge(
    sessions: sessionmaker[Session],
    settings: Settings,
    run: RunResult | str,
    claim_id: str,
    script: list[ScriptStep],
    text: str = "Is that mean distorted by outliers?",
) -> tuple[RunResult, FakeLLMClient]:
    orchestrator, llm = agent(sessions, settings, script)
    run_id = run if isinstance(run, str) else run.run_id
    return orchestrator.run(orchestrator.start_challenge(run_id, claim_id, text)), llm


# --- branch creation and immutability ---------------------------------------------------


def test_challenge_creates_branch_and_leaves_parent_unchanged(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    with session_factory() as db:
        before = snapshot(db, original.run_id)

    child, llm = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    assert child.status == RunStatus.COMPLETED

    with session_factory() as db:
        assert snapshot(db, original.run_id) == before  # brief §10D: old branches unchanged
        run = db.get(AnalysisRun, child.run_id)
        assert run is not None and run.parent_run_id == original.run_id
        assert run.conversation_id == original.conversation_id
        assert run.config_json["tool_schema_hash"] == tool_schema_hash(challenge=True)
        revision = db.scalar(select(Revision).where(Revision.child_run_id == child.run_id))
        assert revision is not None and revision.target_claim_id == target
        verdict = db.scalar(
            select(RevisionVerdict).where(RevisionVerdict.revision_id == revision.id)
        )
        assert verdict is not None and (verdict.kind, verdict.origin) == (
            "confirms",
            "agent_proposed",
        )
        types = db.scalars(
            select(TimelineEvent.event_type)
            .where(TimelineEvent.run_id == child.run_id)
            .order_by(TimelineEvent.sequence_no)
        ).all()
    assert types[:3] == ["CHALLENGE_SUBMITTED", "RUN_STARTED", "BRANCH_CREATED"]
    assert "VERDICT_RECORDED" in types and types[-1] == "RUN_COMPLETED"

    prompt = llm.requests[0][-1]["content"]
    assert "Non-private workers average N hours." in prompt
    assert "Challenge: Is that mean distorted by outliers?" in prompt
    assert "Confirming is a valid outcome" in prompt
    assert "rows with missing 'workclass'" in prompt  # derived caveat shown to the model


def test_confirm_citing_parent_evidence_is_in_the_graph(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    child, _ = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    with session_factory() as db:
        graph = run_graph(db, child.run_id)
        (claim_id,) = db.scalars(select(Claim.id).where(Claim.run_id == child.run_id)).all()
        bearing = claim_assumptions(db, claim_id)
    ids = {n.id for n in graph.nodes}
    edges = {(e.type, e.origin) for e in graph.edges}
    assert all(e.source in ids and e.target in ids for e in graph.edges)
    assert {
        ("BRANCHES_FROM", "backend_verified"),
        ("CHALLENGES", "backend_verified"),
        ("VERDICT_ON", "agent_proposed"),
        ("SUPPORTS", "agent_proposed"),
    } <= edges
    assert original.run_id in ids and target in ids
    # The child claim cites parent evidence; caveats are traced through the parent's lineage.
    assert {"missing_excluded", "mean_sensitivity"} <= {
        a["template_key"] for a in bearing["derived"]
    }


def test_weaken_with_new_evidence_and_revision_link(
    session_factory: sessionmaker[Session],
    settings: Settings,
    original: RunResult,
    sample_ids: dict[str, str],
) -> None:
    (target,) = original.claim_ids

    def median(messages: Messages) -> ModelResponse:
        view = next(
            w
            for w in brief(messages).split('"')
            if w.startswith("view_") and w not in ("view_id", sample_ids["view_id"])
        )
        return calls(
            tool_call(
                "summarize", {"view_id": view, "columns": ["hours_per_week"], "metrics": ["median"]}
            )
        )

    def answer(messages: Messages) -> ModelResponse:
        ev = payloads(messages)[-1]["evidence_id"]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "The median differs from the mean.",
                    "claims": [
                        {
                            "text": "The median is M hours.",
                            "evidence_ids": [ev],
                            "revises_claim_id": target,
                            "revision_kind": "weakens",
                        }
                    ],
                    "verdict_kind": "weakens",
                    "verdict_rationale": "Median and mean differ.",
                },
            )
        )

    child, _ = challenge(session_factory, settings, original, target, [median, answer])
    assert child.status == RunStatus.COMPLETED
    with session_factory() as db:
        (link,) = db.scalars(select(ClaimRevision)).all()
        graph = run_graph(db, child.run_id)
    assert (link.revised_claim_id, link.kind, link.origin) == (target, "weakens", "agent_proposed")
    assert ("REVISES", "agent_proposed") in {(e.type, e.origin) for e in graph.edges}


# --- validation ----------------------------------------------------------------------------


def test_verdict_is_required(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    no_verdict = calls(tool_call("submit_answer", {"explanation": "Fine."}))
    child, llm = challenge(
        session_factory, settings, original, target, [no_verdict, confirm_citing_parent()]
    )
    error = payloads(llm.requests[1])[-1]["error"]
    assert error["code"] == "INVALID_ARGUMENTS" and "verdict" in error["message"]
    assert child.status == RunStatus.COMPLETED


def test_sibling_branch_evidence_is_not_citable(
    session_factory: sessionmaker[Session],
    settings: Settings,
    original: RunResult,
    sample_ids: dict[str, str],
) -> None:
    (target,) = original.claim_ids

    def new_summary(messages: Messages) -> ModelResponse:
        return calls(
            tool_call(
                "summarize",
                {"view_id": sample_ids["view_id"], "columns": ["age"], "metrics": ["median"]},
            )
        )

    first, _ = challenge(
        session_factory,
        settings,
        original,
        target,
        [
            new_summary,
            lambda m: calls(
                tool_call(
                    "submit_answer",
                    {
                        "explanation": "x",
                        "claims": [{"text": "t", "evidence_ids": [payloads(m)[-1]["evidence_id"]]}],
                        "verdict_kind": "inconclusive",
                        "verdict_rationale": "r",
                    },
                )
            ),
        ],
    )
    with session_factory() as db:
        sibling_ev = db.scalar(
            select(Evidence.id).join(Operation).where(Operation.run_id == first.run_id)
        )
    steal = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [{"text": "t", "evidence_ids": [sibling_ev]}],
                "verdict_kind": "confirms",
                "verdict_rationale": "r",
            },
        )
    )
    second, llm = challenge(
        session_factory, settings, original, target, [steal, confirm_citing_parent()]
    )
    error = payloads(llm.requests[1])[-1]["error"]
    assert error["code"] == "INVALID_CITATIONS"
    assert error["details"]["unknown_evidence_ids"] == [sibling_ev]
    assert second.status == RunStatus.COMPLETED  # parent evidence remains citable


def test_chained_challenge_reaches_grandparent(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    child, _ = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    with session_factory() as db:
        (child_claim,) = db.scalars(select(Claim.id).where(Claim.run_id == child.run_id)).all()
        grand_ev = db.scalar(
            select(Evidence.id)
            .join(Operation)
            .where(Operation.run_id == original.run_id, Operation.tool_name == "summarize")
        )

    answer = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [
                    {
                        "text": "Restated.",
                        "evidence_ids": [grand_ev],
                        "revises_claim_id": target,
                        "revision_kind": "refines",
                    }
                ],
                "verdict_kind": "refines",
                "verdict_rationale": "r",
            },
        )
    )
    grandchild, _ = challenge(
        session_factory, settings, child.run_id, child_claim, [answer], "And again?"
    )
    assert grandchild.status == RunStatus.COMPLETED
    with session_factory() as db:
        run = db.get(AnalysisRun, grandchild.run_id)
        assert run is not None and run.parent_run_id == child.run_id


def test_revision_must_target_the_lineage(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    bad = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [
                    {
                        "text": "t",
                        "evidence_ids": [],
                        "revises_claim_id": "clm_nope",
                        "revision_kind": "weakens",
                    }
                ],
                "verdict_kind": "weakens",
                "verdict_rationale": "r",
            },
        )
    )
    unpaired = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [{"text": "t", "evidence_ids": ["ev_x"], "revises_claim_id": target}],
                "verdict_kind": "weakens",
                "verdict_rationale": "r",
            },
        )
    )
    child, llm = challenge(
        session_factory, settings, original, target, [bad, unpaired, confirm_citing_parent()]
    )
    errors = [p["error"]["code"] for p in payloads(llm.requests[2])]
    assert errors == ["INVALID_ARGUMENTS", "INVALID_ARGUMENTS"]  # empty evidence; unpaired
    bad_target = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [
                    {
                        "text": "t",
                        "evidence_ids": [parent_ev(llm.requests[0])],
                        "revises_claim_id": "clm_nope",
                        "revision_kind": "weakens",
                    }
                ],
                "verdict_kind": "weakens",
                "verdict_rationale": "r",
            },
        )
    )
    _, llm2 = challenge(
        session_factory, settings, original, target, [bad_target, confirm_citing_parent()]
    )
    assert payloads(llm2.requests[1])[-1]["error"]["code"] == "INVALID_REVISION"
    assert child.status == RunStatus.COMPLETED


def test_challenge_errors(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    orchestrator, _ = agent(session_factory, settings, [])
    with pytest.raises(UnknownRunError):
        orchestrator.start_challenge("run_nope", target, "x")
    with pytest.raises(UnknownClaimError):
        orchestrator.start_challenge(original.run_id, "clm_nope", "x")
    other = agent(
        session_factory,
        settings,
        [calls(tool_call("submit_answer", {"explanation": "e", "claims": []}))],
    )[0].ask("Other")
    with pytest.raises(ChallengeNotAllowedError) as not_in_run:
        orchestrator.start_challenge(other.run_id, target, "x")
    assert not_in_run.value.code == "CLAIM_NOT_IN_RUN"

    pending = orchestrator.start_challenge(original.run_id, target, "first")  # not executed
    with pytest.raises(ConversationBusyError):  # one running run per conversation
        agent(session_factory, settings, [])[0].start_challenge(original.run_id, target, "x")
    orchestrator.run(pending)  # empty script -> the run fails; the conversation is free again

    with session_factory.begin() as db:  # simulate a parent run that did not complete
        run = db.get(AnalysisRun, original.run_id)
        assert run is not None
        run.status = RunStatus.FAILED
    with pytest.raises(ChallengeNotAllowedError) as not_done:
        agent(session_factory, settings, [])[0].start_challenge(original.run_id, target, "x")
    assert not_done.value.code == "RUN_NOT_COMPLETED"


# --- compare ----------------------------------------------------------------------------------


def test_compare_parent_and_branch(
    session_factory: sessionmaker[Session],
    settings: Settings,
    original: RunResult,
    sample_ids: dict[str, str],
) -> None:
    (target,) = original.claim_ids

    def median(messages: Messages) -> ModelResponse:
        return calls(
            tool_call(
                "summarize",
                {
                    "view_id": sample_ids["view_id"],
                    "columns": ["hours_per_week"],
                    "metrics": ["median"],
                },
            )
        )

    def answer(messages: Messages) -> ModelResponse:
        ev = payloads(messages)[-1]["evidence_id"]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "x",
                    "claims": [
                        {
                            "text": "Overall median.",
                            "evidence_ids": [ev],
                            "revises_claim_id": target,
                            "revision_kind": "refines",
                            "caveats": ["Median used."],
                        }
                    ],
                    "verdict_kind": "refines",
                    "verdict_rationale": "Median is more robust.",
                },
            )
        )

    child, _ = challenge(session_factory, settings, original, target, [median, answer])
    with session_factory() as db:
        cmp = compare_runs(db, original.run_id, child.run_id)
        again = compare_runs(db, original.run_id, child.run_id)
    assert cmp == again  # deterministic
    assert cmp["relation"] == "a_is_ancestor"
    assert cmp["revision"]["verdict"]["kind"] == "refines"
    assert cmp["revision"]["target_claim_id"] == target
    assert [m["tool"] for m in cmp["methods"]["only_b"]] == ["summarize"]
    assert {m["tool"] for m in cmp["methods"]["only_a"]} == {"create_view", "summarize"}
    assert {(m["view"], m["metric"]) for m in cmp["measures"]["only_b"]} == {("all rows", "median")}
    assert cmp["claims"]["revises"][0]["revised_claim_id"] == target
    assert "Median used." in {a["text"] for a in cmp["assumptions"]["only_b"]}


# --- API ---------------------------------------------------------------------------------------


class Scripts:
    def __init__(self) -> None:
        self.queue: list[list[ScriptStep]] = []

    def __call__(self) -> FakeLLMClient:
        return FakeLLMClient(self.queue.pop(0) if self.queue else [])


@pytest.fixture
def api(settings: Settings, sample_ids: dict[str, str]) -> Iterator[tuple[TestClient, Scripts]]:
    scripts = Scripts()
    with TestClient(create_app(settings, llm_factory=scripts)) as client:
        yield client, scripts


def poll(client: TestClient, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        body = client.get(f"{API}/runs/{run_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("still running")


def test_challenge_over_http(api: tuple[TestClient, Scripts], sample_ids: dict[str, str]) -> None:
    client, scripts = api
    scripts.queue.append(original_script(sample_ids["view_id"]))
    conv = client.post(f"{API}/conversations").json()["id"]
    parent = poll(
        client,
        client.post(f"{API}/conversations/{conv}/messages", json={"content": "Q"}).json()["run_id"],
    )
    target = parent["claims"][0]["id"]

    scripts.queue.append([confirm_citing_parent("confirms")])
    accepted = client.post(
        f"{API}/runs/{parent['id']}/challenges",
        json={"target_claim_id": target, "content": "Outliers?"},
    )
    assert accepted.status_code == 202 and accepted.json()["revision_id"].startswith("rev_")
    child = poll(client, accepted.json()["run_id"])
    assert child["status"] == "completed"
    assert child["branch"]["parent_run_id"] == parent["id"]
    assert child["branch"]["verdict"]["kind"] == "confirms"
    assert child["answer"]["content"].startswith("Verdict on the challenged claim: confirms.")

    refreshed = client.get(f"{API}/runs/{parent['id']}").json()
    (branch,) = refreshed["children"]
    assert (branch["run_id"], branch["verdict"]["kind"]) == (child["id"], "confirms")

    comparison = client.get(f"{API}/runs/{parent['id']}/compare/{child['id']}").json()
    assert comparison["relation"] == "a_is_ancestor"

    messages = client.get(f"{API}/conversations/{conv}/messages").json()["items"]
    assert [m["content"] for m in messages if m["role"] == "user"] == ["Q", "Outliers?"]


@pytest.mark.parametrize(
    ("claim", "status", "code"),
    [("clm_nope", 404, "UNKNOWN_CLAIM"), ("other_run_claim", 422, "CLAIM_NOT_IN_RUN")],
)
def test_challenge_http_errors(
    api: tuple[TestClient, Scripts],
    sample_ids: dict[str, str],
    claim: str,
    status: int,
    code: str,
) -> None:
    client, scripts = api
    conv = client.post(f"{API}/conversations").json()["id"]
    scripts.queue.append(original_script(sample_ids["view_id"]))
    first = poll(
        client,
        client.post(f"{API}/conversations/{conv}/messages", json={"content": "Q1"}).json()[
            "run_id"
        ],
    )
    scripts.queue.append(original_script(sample_ids["view_id"]))
    second = poll(
        client,
        client.post(f"{API}/conversations/{conv}/messages", json={"content": "Q2"}).json()[
            "run_id"
        ],
    )
    target = second["claims"][0]["id"] if claim == "other_run_claim" else claim
    response = client.post(
        f"{API}/runs/{first['id']}/challenges", json={"target_claim_id": target, "content": "x"}
    )
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert (
        client.post(
            f"{API}/runs/run_nope/challenges", json={"target_claim_id": "c", "content": "x"}
        ).status_code
        == 404
    )


# --- review regressions -------------------------------------------------------------------


def test_compare_keeps_datasets_apart(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> None:
    """Every dataset's root view is 'all rows'; measures of different datasets must not
    be merged into one key (review finding)."""
    import dataclasses

    from app.analysis.registry import DATASETS, register_dataset, root_view_id
    from tests.reference import FIXTURES_DIR

    with session_factory.begin() as db:
        copy = dataclasses.replace(DATASETS["adult_sample"], name="adult_sample_copy")
        other = register_dataset(db, copy.name, FIXTURES_DIR, spec=copy)
        other_view = root_view_id(db, other.id)

    def mean_age(view_id: str) -> list[ScriptStep]:
        return [
            calls(
                tool_call(
                    "summarize", {"view_id": view_id, "columns": ["age"], "metrics": ["mean"]}
                )
            ),
            calls(tool_call("submit_answer", {"explanation": "x"})),
        ]

    a = agent(session_factory, settings, mean_age(sample_ids["view_id"]))[0].ask("A")
    b = agent(session_factory, settings, mean_age(other_view))[0].ask("B")
    with session_factory() as db:
        cmp = compare_runs(db, a.run_id, b.run_id)
    assert cmp["measures"]["unchanged_count"] == 0 and cmp["measures"]["changed"] == []
    assert [m["dataset"] for m in cmp["measures"]["only_a"]] == ["adult_sample"]
    assert [m["dataset"] for m in cmp["measures"]["only_b"]] == ["adult_sample_copy"]
    assert cmp["methods"]["shared"] == []


def test_any_orchestrator_can_execute_a_started_challenge(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    starter, _ = agent(session_factory, settings, [])
    pending = starter.start_challenge(original.run_id, target, "Outliers?")
    executor, llm = agent(session_factory, settings, [confirm_citing_parent()])
    result = executor.run(pending)
    assert result.status == RunStatus.COMPLETED
    assert "The user challenges" in brief(llm.requests[0])  # the challenge brief was used
    with session_factory() as db:
        assert db.scalars(select(RevisionVerdict)).one().kind == "confirms"


def test_revision_of_target_must_match_the_verdict(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids

    def answer(kind: str) -> ScriptStep:
        return lambda m: calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "x",
                    "claims": [
                        {
                            "text": "t",
                            "evidence_ids": [parent_ev(m)],
                            "revises_claim_id": target,
                            "revision_kind": kind,
                        }
                    ],
                    "verdict_kind": "confirms",
                    "verdict_rationale": "r",
                },
            )
        )

    child, llm = challenge(
        session_factory, settings, original, target, [answer("contradicts"), answer("confirms")]
    )
    error = payloads(llm.requests[1])[-1]["error"]
    assert error["code"] == "INVALID_REVISION" and error["details"]["revision_kinds"] == [
        "contradicts"
    ]
    assert child.status == RunStatus.COMPLETED


def test_revises_link_names_the_owning_run(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    from app.api.views import run_detail

    (target,) = original.claim_ids
    child, _ = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    with session_factory() as db:
        (child_claim,) = db.scalars(select(Claim.id).where(Claim.run_id == child.run_id)).all()
    answer = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [
                    {
                        "text": "Restated.",
                        "evidence_ids": [],
                        "revises_claim_id": target,
                        "revision_kind": "refines",
                    }
                ],
                "verdict_kind": "refines",
                "verdict_rationale": "r",
            },
        )
    )

    def fixed(m):
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "x",
                    "claims": [
                        {
                            "text": "Restated.",
                            "evidence_ids": [parent_ev(m)],
                            "revises_claim_id": target,
                            "revision_kind": "refines",
                        }
                    ],
                    "verdict_kind": "refines",
                    "verdict_rationale": "r",
                },
            )
        )

    grandchild, _ = challenge(
        session_factory, settings, child.run_id, child_claim, [answer, fixed], "Again?"
    )
    assert grandchild.status == RunStatus.COMPLETED
    with session_factory() as db:
        run = db.get(AnalysisRun, grandchild.run_id)
        assert run is not None
        (claim,) = run_detail(db, run).claims
    # The revised claim belongs to the grandparent run, not the direct parent.
    assert [(r.claim_id, r.run_id) for r in claim.revises] == [(target, original.run_id)]


# --- second review regressions ------------------------------------------------------------


def test_branch_claim_lists_ancestor_operations(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    from app.api.views import run_detail

    (target,) = original.claim_ids
    child, _ = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    with session_factory() as db:
        run = db.get(AnalysisRun, child.run_id)
        assert run is not None
        (claim,) = run_detail(db, run).claims
    (op,) = claim.cited_operations
    assert op.run_id == original.run_id and op.evidence_id == claim.evidence_ids[0]
    assert op.tool_name == "summarize"


def test_challenges_rejected_in_demo_mode(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    class ReplayLike(FakeLLMClient):
        def bind_question(self, question: str, datasets: object = None) -> None:  # replay hook
            pass

    (target,) = original.claim_ids
    orchestrator = AgentOrchestrator(session_factory, ReplayLike([]), settings)
    with pytest.raises(ChallengeNotAllowedError) as info:
        orchestrator.start_challenge(original.run_id, target, "x")
    assert info.value.code == "DEMO_CHALLENGES_UNAVAILABLE"


def test_snapshot_shows_branch_status_at_that_time(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    child, _ = challenge(session_factory, settings, original, target, [confirm_citing_parent()])
    with session_factory() as db:
        created = db.scalar(
            select(TimelineEvent.sequence_no).where(
                TimelineEvent.run_id == child.run_id,
                TimelineEvent.event_type == "BRANCH_CREATED",
            )
        )
        then = run_graph(db, original.run_id, at_sequence=created)
        now = run_graph(db, original.run_id)
    status = lambda g: next(n.data["status"] for n in g.nodes if n.id == child.run_id)  # noqa: E731
    assert (status(then), status(now)) == ("running", "completed")


def test_bad_citation_hint_is_bounded_and_useful(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    bad = calls(
        tool_call(
            "submit_answer",
            {
                "explanation": "x",
                "claims": [{"text": "t", "evidence_ids": ["ev_invented"]}],
                "verdict_kind": "confirms",
                "verdict_rationale": "r",
            },
        )
    )
    _, llm = challenge(session_factory, settings, original, target, [bad, confirm_citing_parent()])
    details = payloads(llm.requests[1])[-1]["error"]["details"]
    with session_factory() as db:
        target_ev = set(
            db.scalars(select(ClaimEvidence.evidence_id).where(ClaimEvidence.claim_id == target))
        )
    assert target_ev <= set(details["valid_evidence_ids"])  # what the brief listed
    assert len(details["valid_evidence_ids"]) <= 20
    assert details["valid_count"] >= len(details["valid_evidence_ids"])


def test_follow_up_history_describes_the_challenge(
    session_factory: sessionmaker[Session], settings: Settings, original: RunResult
) -> None:
    (target,) = original.claim_ids
    challenge(
        session_factory, settings, original, target, [confirm_citing_parent()], "Are you sure?"
    )
    follow_up, llm = agent(
        session_factory, settings, [calls(tool_call("submit_answer", {"explanation": "x"}))]
    )
    follow_up.ask("Next question", original.conversation_id)
    contents = [m["content"] for m in llm.requests[0]]
    assert any(
        c.startswith(
            'Challenge of the claim "Non-private workers average N hours.": '
            "Are you sure? (verdict: confirms)"
        )
        for c in contents
    )


def test_rationale_quoting_the_challenged_claim_is_not_flagged(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> None:
    from app.api.views import run_detail

    def answer(messages: Messages) -> ModelResponse:
        ev = payloads(messages)[-1]["evidence_id"]
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "x",
                    "claims": [{"text": "The mean age is 38.6 years.", "evidence_ids": [ev]}],
                },
            )
        )

    first = agent(
        session_factory,
        settings,
        [
            calls(
                tool_call(
                    "summarize",
                    {"view_id": sample_ids["view_id"], "columns": ["age"], "metrics": ["mean"]},
                )
            ),
            answer,
        ],
    )[0].ask("Mean age?")
    (target,) = first.claim_ids

    def confirm(m):
        return calls(
            tool_call(
                "submit_answer",
                {
                    "explanation": "The original 38.6 holds; 99 is new.",
                    "claims": [{"text": "Same mean.", "evidence_ids": [parent_ev(m)]}],
                    "verdict_kind": "confirms",
                    "verdict_rationale": "38.6 is right.",
                },
            )
        )

    child, _ = challenge(session_factory, settings, first, target, [confirm])
    with session_factory() as db:
        run = db.get(AnalysisRun, child.run_id)
        assert run is not None
        answer_out = run_detail(db, run).answer
    assert answer_out is not None and answer_out.unverified_numbers == ["99"]


def test_compare_identity_is_the_definition_not_the_label(
    session_factory: sessionmaker[Session], settings: Settings, sample_ids: dict[str, str]
) -> None:
    """Two different `in` filters can render alike ("w in [A, B]"); compare must still
    treat them as different views (review finding)."""
    from app.db.models import DatasetView as DV
    from app.provenance.compare import _view_info

    with session_factory.begin() as db:
        source_id = db.get(DV, sample_ids["view_id"]).source_id  # type: ignore[union-attr]
        one = DV(
            source_id=source_id,
            parent_view_id=sample_ids["view_id"],
            canonical_filters_json=[{"column": "w", "op": "in", "value": ["A, B"]}],
            columns_json=[],
            null_policy="x",
            row_count=0,
            definition_sha256="1" * 64,
        )
        two = DV(
            source_id=source_id,
            parent_view_id=sample_ids["view_id"],
            canonical_filters_json=[{"column": "w", "op": "in", "value": ["A", "B"]}],
            columns_json=[],
            null_policy="x",
            row_count=0,
            definition_sha256="2" * 64,
        )
        db.add_all([one, two])
        db.flush()
        id1, _, label1 = _view_info(db, one.id)
        id2, _, label2 = _view_info(db, two.id)
    assert label1 == label2  # the display strings collide...
    assert id1 != id2  # ...but the identities do not

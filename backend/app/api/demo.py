"""Demo mode metadata: which recorded questions and challenges can be replayed."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.agent.replay import RecordedRun

router = APIRouter(tags=["demo"])

NOTICE = (
    "Demo mode: model responses are replayed from recorded runs of real models (each "
    "recorded question names its original model). Tool execution, evidence, citation "
    "checks, assumptions, and the provenance graph are computed live on the real data."
)


class DemoQuestion(BaseModel):
    question: str
    dataset: str | None = None  # the registered dataset name the recording used
    original_model: str
    prompt_version: str
    recorded_wall_s: float | None = None
    recorded_model_calls: int | None = None
    recorded_failed_operations: int | None = None


class DemoChallenge(BaseModel):
    """A recorded challenge, offered on the claim with text `claim_text` in a run started
    by `question` (a question, or a challenge's text for a challenge run). Claim texts
    replay verbatim, so they identify the claim."""

    question: str
    claim_text: str
    claim_index: int  # position among the run's claims (what the backend matches on)
    challenge: str
    original_model: str
    dataset: str | None = None


class DemoInfo(BaseModel):
    enabled: bool
    notice: str | None
    questions: list[DemoQuestion]
    challenges: list[DemoChallenge] = []


def _dataset(run: RecordedRun) -> str | None:
    """Catalog entries each cover one dataset; None if a recording saw several."""
    names = {d["name"] for d in run.datasets}
    return names.pop() if len(names) == 1 else None


@router.get("/demo", response_model=DemoInfo)
def demo_info(request: Request) -> DemoInfo:
    catalog = request.app.state.demo_catalog
    challenges = request.app.state.demo_challenges
    # Recorded run -> the text that started it (a challenge's text, for challenge runs).
    questions = {r.source_run_id: r.question for r in [*catalog.values(), *challenges]}
    return DemoInfo(
        enabled=bool(catalog),
        notice=NOTICE if catalog else None,
        questions=[
            DemoQuestion(
                question=r.question,
                dataset=_dataset(r),
                original_model=r.model,
                prompt_version=r.prompt_version,
                recorded_wall_s=r.recorded.get("wall_s"),
                recorded_model_calls=r.recorded.get("model_calls"),
                recorded_failed_operations=r.recorded.get("failed_operations"),
            )
            for r in catalog.values()
        ],
        challenges=[
            DemoChallenge(
                question=questions[c.parent_source_run_id],
                claim_text=c.target_claim_text or "",
                claim_index=c.target_claim_index,
                challenge=c.question,
                original_model=c.model,
                dataset=_dataset(c),
            )
            for c in challenges
            if c.parent_source_run_id in questions and c.target_claim_index is not None
        ],
    )

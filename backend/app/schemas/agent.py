"""Contracts between the orchestrator and the model that are not analytical tools."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from app.schemas.tools import StrictInput


class ClaimDraft(StrictInput):
    text: str = Field(
        min_length=1,
        max_length=1000,
        description="One concise, checkable statement. Numbers must come from cited evidence.",
    )
    evidence_ids: list[str] = Field(
        min_length=1,
        max_length=10,
        description="evidence_id values (ev_...) returned by tool calls in this run.",
    )
    caveats: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="Optional limitations that apply to this claim specifically.",
    )


class SubmitAnswerInput(StrictInput):
    """Terminal call: ends the run. Not an analytical operation."""

    explanation: str = Field(
        min_length=1, max_length=4000, description="Short answer to the user's question."
    )
    claims: list[ClaimDraft] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "Grounded claims. Leave empty only if the question cannot be answered "
            "with the available tools, and say why in the explanation."
        ),
    )
    caveats: list[str] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "Limitations of the answer as a whole: missing data, association is not "
            "causation, scope, etc. Put claim-specific limitations on the claim instead."
        ),
    )


# ---------------------------------------------------------------------------
# Challenge runs (M4)
# ---------------------------------------------------------------------------


class RevisionKind(StrEnum):
    CONFIRMS = "confirms"
    REFINES = "refines"
    WEAKENS = "weakens"
    CONTRADICTS = "contradicts"
    INCONCLUSIVE = "inconclusive"


class ChallengeClaimDraft(ClaimDraft):
    evidence_ids: list[str] = Field(
        min_length=1,
        max_length=10,
        description=(
            "evidence_id values returned by tools in this run, or listed as evidence of "
            "the earlier analysis."
        ),
    )
    revises_claim_id: str | None = Field(
        default=None,
        description="Optional: the earlier claim (clm_...) this claim revises.",
    )
    revision_kind: RevisionKind | None = Field(
        default=None, description="Required with revises_claim_id: how this claim relates."
    )

    @model_validator(mode="after")
    def _paired(self) -> ChallengeClaimDraft:
        if (self.revises_claim_id is None) != (self.revision_kind is None):
            raise ValueError("revises_claim_id and revision_kind must be given together")
        return self


class SubmitChallengeAnswerInput(SubmitAnswerInput):
    """Terminal call of a challenge run. The verdict on the challenged claim is required;
    confirming the original claim is a valid outcome."""

    claims: list[ChallengeClaimDraft] = Field(  # type: ignore[assignment]
        default_factory=list,
        max_length=10,
        description="Grounded claims of this investigation (new or restated).",
    )
    # Flat fields rather than a nested object: a 4B model sent the nested verdict as a
    # JSON-encoded string (docs/implementation/m4-challenges.md).
    verdict_kind: RevisionKind = Field(
        description=(
            "Verdict on the challenged claim: confirms (still stands), refines (stands, "
            "made more precise), weakens, contradicts, or inconclusive."
        )
    )
    verdict_rationale: str = Field(
        min_length=1, max_length=1000, description="One or two sentences, citing what you found."
    )

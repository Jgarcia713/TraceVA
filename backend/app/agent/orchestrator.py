"""Agent loop: question -> model -> validated tool execution -> evidence -> grounded claims.

Persistence rules (brief §6, §8, §11):
- Every tool call the model makes is recorded as an Operation, written once, with
  Evidence only on success. Failed calls produce no evidence.
- Claims may cite only evidence produced by successful operations of the same run.
- Database transactions are short and never span a model call or a tool computation:
  tools run in a read session that is closed before the write transaction opens.
- Every exit path leaves the run `completed` or `failed` with a typed error, and the
  partial record is kept.
- Every persisted entity gets a timeline event in the same transaction (M3).
- Follow-up questions see earlier questions and their claims, not the unverified
  explanations; claims must still cite evidence from the current run (ADR-005).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.agent.model_client import LLMClient, LLMUnavailableError, ModelResponse, ToolCallRequest
from app.agent.prompts import NUDGE_SUBMIT_ANSWER, PROMPT_VERSION, initial_messages
from app.agent.tool_registry import (
    SUBMIT_ANSWER,
    ToolOutcome,
    answer_model,
    execute,
    model_tool_schemas,
    parse_arguments,
    summarize_validation_error,
    tool_schema_hash,
)
from app.analysis.registry import root_view_id
from app.analysis.tools import ToolContext, persist_views
from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    AnalysisRun,
    Assumption,
    AssumptionLink,
    ChatMessage,
    Claim,
    ClaimEvidence,
    ClaimRevision,
    Conversation,
    DatasetSource,
    DatasetView,
    Evidence,
    ModelCall,
    Operation,
    Revision,
    RevisionVerdict,
)
from app.db.session import write_transaction
from app.provenance.graph import claim_assumptions
from app.provenance.templates import method_caveats
from app.provenance.timeline import EntityType, EventType, emit
from app.schemas.agent import SubmitChallengeAnswerInput
from app.schemas.tools import ToolErrorCode

logger = logging.getLogger(__name__)


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RunFailure(StrEnum):
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    NO_STRUCTURED_ANSWER = "NO_STRUCTURED_ANSWER"
    NO_DATASETS = "NO_DATASETS"
    CONTEXT_EXHAUSTED = "CONTEXT_EXHAUSTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INTERRUPTED = "INTERRUPTED"


class UnknownConversationError(LookupError):
    pass


class ConversationBusyError(RuntimeError):
    """The conversation already has a running run (one at a time per conversation)."""

    def __init__(self, conversation_id: str, active_run_id: str | None) -> None:
        super().__init__(f"conversation {conversation_id} already has a running run")
        self.conversation_id = conversation_id
        self.active_run_id = active_run_id


class UnknownRunError(LookupError):
    pass


class UnknownDatasetSourceError(LookupError):
    """A dataset scope names a source that is not registered."""


class DatasetScopeChangedError(ValueError):
    """A conversation keeps one dataset scope: its earlier turns name that scope's IDs."""


class UnknownClaimError(LookupError):
    pass


class ChallengeNotAllowedError(ValueError):
    """The claim does not belong to the run, or the run is not completed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ChallengeContext:
    """What makes a run a challenge branch (M4, ADR-006)."""

    revision_id: str
    parent_run_id: str
    target_claim_id: str
    # Runs whose evidence and claims this run may cite or revise: parent, grandparent, ...
    lineage_run_ids: tuple[str, ...]
    prompt: str  # model-visible challenge brief (the stored message holds the raw text)


@dataclass(frozen=True)
class PendingRun:
    """A started run (persisted, status 'running') that has not executed yet."""

    run_id: str
    conversation_id: str
    question_message_id: str
    question: str
    datasets: list[dict[str, Any]]
    challenge: ChallengeContext | None = None


@dataclass(frozen=True)
class RunResult:
    run_id: str
    conversation_id: str
    status: RunStatus
    claim_ids: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None


@dataclass
class _Usage:
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_prompt_tokens: int = 0
    reasoning_tokens: int = 0
    model_latency_ms: int = 0
    reasoning_chars_discarded: int = 0
    operations: int = 0
    failed_operations: int = 0

    def add(self, response: ModelResponse) -> None:
        self.model_calls += 1
        self.prompt_tokens += response.prompt_tokens or 0
        self.completion_tokens += response.completion_tokens or 0
        self.cached_prompt_tokens += response.cached_prompt_tokens or 0
        self.reasoning_tokens += response.reasoning_tokens or 0
        self.model_latency_ms += response.latency_ms
        self.reasoning_chars_discarded += response.reasoning_chars_discarded


def _error(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "details": details or {}}


def _assistant_message(response: ModelResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": response.content or "",
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments},
            }
            for tc in response.tool_calls
        ],
    }


def _compact(value: Any, in_key: bool = False) -> Any:
    """Drop null fields for the model, but keep group keys intact (a null key is the
    missing-value group and carries meaning)."""
    if isinstance(value, dict):
        if in_key:
            return value
        return {
            k: _compact(v, in_key=(k == "key"))
            for k, v in value.items()
            if v is not None or k == "key"
        }
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


CHARS_PER_TOKEN_ESTIMATE = 3.0  # conservative (overestimates tokens) for JSON-heavy text


def _estimate_tokens(payload: Any) -> int:
    return int(len(json.dumps(payload)) / CHARS_PER_TOKEN_ESTIMATE) + 1


def _tool_message(call_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload)}


class AgentOrchestrator:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        llm: LLMClient,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        self._sessions = session_factory
        self._llm = llm
        self._settings = settings
        self._clock = clock
        self._should_stop = should_stop  # set by the API on shutdown
        # run_id -> (conversation_id, question message id), for timeline events
        self._runs: dict[str, tuple[str, str]] = {}
        # run_id -> challenge context, for challenge branches only
        self._challenges: dict[str, ChallengeContext] = {}

    # ------------------------------------------------------------------ public

    def ask(self, question: str, conversation_id: str | None = None) -> RunResult:
        """Start and execute a run synchronously (CLI, tests)."""
        return self.run(self.start(question, conversation_id))

    def start(
        self,
        question: str,
        conversation_id: str | None = None,
        dataset_ids: Sequence[str] | None = None,
    ) -> PendingRun:
        """Persist the question and a 'running' run; fast, raises on caller errors.

        `dataset_ids` (source IDs) limits the datasets the model sees; None means every
        registered dataset. Raises UnknownConversationError, UnknownDatasetSourceError,
        ConversationBusyError, or (replay clients only) UnknownDemoQuestionError. The run
        must then be executed with `run()` on this same orchestrator instance.
        """
        if dataset_ids is not None and not dataset_ids:
            raise ValueError("dataset_ids must name at least one source (None means all)")
        scope = sorted(set(dataset_ids)) if dataset_ids is not None else None
        if conversation_id is not None:  # unknown conversation takes precedence (404)
            with self._sessions() as session:
                if session.get(Conversation, conversation_id) is None:
                    raise UnknownConversationError(f"unknown conversation: {conversation_id}")
        datasets = self._dataset_context(dataset_ids)
        if dataset_ids is not None:  # an unknown source (404) before a scope change (409)
            missing = sorted(set(dataset_ids) - {d["source_id"] for d in datasets})
            if missing:
                raise UnknownDatasetSourceError(f"unknown dataset source: {', '.join(missing)}")
        if conversation_id is not None:
            with self._sessions() as session:
                # Earlier turns (history) name their scope's view IDs: keep one scope.
                last = session.scalar(
                    select(AnalysisRun)
                    .where(AnalysisRun.conversation_id == conversation_id)
                    .order_by(AnalysisRun.created_at.desc())
                    .limit(1)
                )
                if last is not None and (last.config_json or {}).get("dataset_scope") != scope:
                    raise DatasetScopeChangedError(
                        "this conversation uses another dataset scope; start a new conversation"
                    )
        # Optional hook (replay clients): bind to the question before describe() is
        # snapshotted into the run config. May raise to reject the question up front,
        # including a recording whose datasets are not in this run's scope.
        bind = getattr(self._llm, "bind_question", None)
        if callable(bind):
            bind(question, datasets=[d["name"] for d in datasets])
        return self._start_run(question, conversation_id, datasets, scope=scope)

    def start_challenge(self, run_id: str, target_claim_id: str, text: str) -> PendingRun:
        """Start a challenge branch: a child run of `run_id` that re-examines one of its
        claims. Earlier runs and claims are never modified.

        Raises UnknownRunError, UnknownClaimError, ChallengeNotAllowedError,
        ConversationBusyError, or (replay clients) UnknownDemoChallengeError.
        """
        with self._sessions() as session:
            parent = session.get(AnalysisRun, run_id)
            if parent is None:
                raise UnknownRunError(f"unknown run: {run_id}")
            claim = session.get(Claim, target_claim_id)
            if claim is None:
                raise UnknownClaimError(f"unknown claim: {target_claim_id}")
            if claim.run_id != run_id:
                raise ChallengeNotAllowedError(
                    "CLAIM_NOT_IN_RUN", f"claim {target_claim_id} does not belong to run {run_id}"
                )
            if parent.status != RunStatus.COMPLETED:
                raise ChallengeNotAllowedError(
                    "RUN_NOT_COMPLETED",
                    f"run {run_id} is {parent.status}; only completed runs can be challenged",
                )
            conversation_id = parent.conversation_id
            # A branch keeps its parent's explicit dataset scope; unscoped runs (and runs
            # from before scoping) stay unscoped, so they see every registered dataset.
            scope: list[str] | None = (parent.config_json or {}).get("dataset_scope")
            lineage = self._lineage(session, run_id)
            prompt = self._challenge_prompt(session, parent, claim, text)
            # Replay (demo) clients replay recorded challenges only: bind before the run
            # starts (rejects anything else up front) and map the lineage's recorded IDs.
            bind = getattr(self._llm, "bind_challenge", None)
            if callable(bind):
                bind(session, parent, claim, text)
            elif callable(getattr(self._llm, "bind_question", None)):
                raise ChallengeNotAllowedError(
                    "DEMO_CHALLENGES_UNAVAILABLE",
                    "challenges are not available in demo (replay) mode",
                )
        datasets = self._dataset_context(scope)
        if scope is not None and len(datasets) != len(set(scope)):
            raise ChallengeNotAllowedError(
                "DATASET_UNAVAILABLE",
                f"run {run_id} used a dataset that is no longer registered",
            )
        return self._start_run(
            text,
            conversation_id,
            datasets,
            challenge=(run_id, target_claim_id, lineage, prompt),
            scope=scope,
        )

    @staticmethod
    def _lineage(session: Session, run_id: str) -> tuple[str, ...]:
        """`run_id` and its ancestors, nearest first."""
        chain: list[str] = []
        current: str | None = run_id
        while current is not None and current not in chain:
            chain.append(current)
            run = session.get(AnalysisRun, current)
            current = run.parent_run_id if run else None
        return tuple(chain)

    MAX_CITABLE_HINT = 20

    def _citable_hint(
        self, session: Session, run_id: str, challenge: ChallengeContext | None
    ) -> list[str]:
        """Valid IDs to show the model after a bad citation: this run's evidence plus the
        evidence listed in the challenge brief, capped (the full lineage can be large)."""
        own = list(
            session.scalars(
                select(Evidence.id)
                .join(Operation, Evidence.operation_id == Operation.id)
                .where(Operation.run_id == run_id)
                .order_by(Evidence.created_at)
            )
        )
        shown: list[str] = []
        if challenge is not None:
            shown = list(
                session.scalars(
                    select(ClaimEvidence.evidence_id).where(
                        ClaimEvidence.claim_id == challenge.target_claim_id
                    )
                )
            )
        return list(dict.fromkeys(own + shown))[: self.MAX_CITABLE_HINT]

    def _challenge_prompt(
        self, session: Session, parent: AnalysisRun, claim: Claim, text: str
    ) -> str:
        question = session.scalar(
            select(ChatMessage.content).where(
                ChatMessage.run_id == parent.id, ChatMessage.role == "user"
            )
        )
        lines = [
            "The user challenges a claim from an earlier analysis.",
            f"Earlier question: {question}",
            f"Challenged claim ({claim.id}): {claim.text}",
            "Evidence cited by that claim (you may cite these evidence_ids):",
        ]
        for evidence, operation in session.execute(
            select(Evidence, Operation)
            .join(ClaimEvidence, ClaimEvidence.evidence_id == Evidence.id)
            .join(Operation, Operation.id == Evidence.operation_id)
            .where(ClaimEvidence.claim_id == claim.id)
            .order_by(Evidence.created_at)
        ):
            shown = json.dumps(_compact(evidence.result_json))
            if len(shown) > self._settings.max_tool_result_chars:
                shown = "(too large to show; call the tools again for details)"
            args = json.dumps(operation.args_json, separators=(",", ":"))
            lines.append(f"- {evidence.id} from {operation.tool_name}({args}): {shown}")
        bearing = claim_assumptions(session, claim.id)
        stated = [f"- [stated, {a['scope']}-level] {a['text']}" for a in bearing["stated"]]
        derived = [f"- [method caveat] {a['text']}" for a in bearing["derived"]]
        if stated or derived:
            lines += ["Assumptions bearing on that claim:", *stated, *derived]
        lines += [
            f"Challenge: {text}",
            "Investigate with the tools as needed, then call submit_answer with a verdict on "
            "the challenged claim: confirms, refines, weakens, contradicts, or inconclusive. "
            "Confirming is a valid outcome if the claim holds up; do not change a conclusion "
            "only because it was challenged.",
        ]
        return "\n".join(lines)

    def run(self, pending: PendingRun) -> RunResult:
        """Execute a started run. Never raises; always ends completed or failed."""
        run_id, conversation_id = pending.run_id, pending.conversation_id
        # Everything run() needs comes from the PendingRun, so any orchestrator instance
        # can execute it (not only the one that started it).
        self._runs.setdefault(run_id, (conversation_id, pending.question_message_id))
        if pending.challenge is not None:
            self._challenges.setdefault(run_id, pending.challenge)
        started = self._clock()  # budgets start here, not while queued
        usage = _Usage()
        try:
            return self._loop(
                run_id, conversation_id, pending.question, pending.datasets, usage, started
            )
        except Exception as exc:  # never leave a run silently 'running'
            logger.exception("run %s failed unexpectedly", run_id)
            return self._fail(
                run_id,
                conversation_id,
                usage,
                started,
                _error(RunFailure.INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"),
            )

    # ------------------------------------------------------------------ loop

    def _loop(
        self,
        run_id: str,
        conversation_id: str,
        question: str,
        datasets: list[dict[str, Any]],
        usage: _Usage,
        started: float,
    ) -> RunResult:
        s = self._settings
        if not datasets:
            return self._fail(
                run_id,
                conversation_id,
                usage,
                started,
                _error(RunFailure.NO_DATASETS, "no datasets are registered"),
            )
        challenge = self._challenges.get(run_id)
        prompt = challenge.prompt if challenge else question
        messages = initial_messages(datasets, prompt, self._history(conversation_id, run_id))
        tools = model_tool_schemas(challenge=challenge is not None)
        deadline = started + s.max_run_seconds
        nudged = False
        last_error: dict[str, Any] | None = None
        # (tokens already counted by the server, number of messages they covered)
        known: tuple[int, int] | None = None

        for step in range(1, s.max_agent_steps + 1):
            if self._should_stop():
                return self._fail(
                    run_id,
                    conversation_id,
                    usage,
                    started,
                    _error(RunFailure.INTERRUPTED, "the server is shutting down", {"step": step}),
                )
            if self._clock() > deadline:
                return self._fail(
                    run_id, conversation_id, usage, started, self._time_budget_error(last_error)
                )
            estimate = self._estimate_prompt(messages, tools, known)
            if self._over_context(estimate):
                return self._fail(
                    run_id,
                    conversation_id,
                    usage,
                    started,
                    _error(
                        RunFailure.CONTEXT_EXHAUSTED,
                        "the next request would not fit the model's context window",
                        {
                            "estimated_prompt_tokens": estimate,
                            "step": step,
                            **self._context_budget(),
                        },
                    ),
                )
            remaining = max(deadline - self._clock(), 1.0)
            try:
                response = self._llm.complete(messages, tools, timeout_s=remaining)
            except LLMUnavailableError as exc:
                self._record_model_call(run_id, step, None, _error("MODEL_UNAVAILABLE", str(exc)))
                if self._clock() >= deadline:  # our shortened timeout expired
                    return self._fail(
                        run_id, conversation_id, usage, started, self._time_budget_error(last_error)
                    )
                return self._fail(
                    run_id,
                    conversation_id,
                    usage,
                    started,
                    _error(RunFailure.MODEL_UNAVAILABLE, str(exc), {"step": step}),
                )
            usage.add(response)
            model_call_id = self._record_model_call(run_id, step, response, None)
            if self._clock() > deadline:  # recorded, but not acted on
                return self._fail(
                    run_id, conversation_id, usage, started, self._time_budget_error(last_error)
                )
            if response.prompt_tokens is not None and self._over_context(response.prompt_tokens):
                # The server may already have dropped context; don't trust this response.
                return self._fail(
                    run_id,
                    conversation_id,
                    usage,
                    started,
                    _error(
                        RunFailure.CONTEXT_EXHAUSTED,
                        "prompt reached the context limit; the server may have truncated it",
                        {
                            "prompt_tokens": response.prompt_tokens,
                            "step": step,
                            **self._context_budget(),
                        },
                    ),
                )
            known = (
                (
                    (response.prompt_tokens or 0) + (response.completion_tokens or 0),
                    len(messages),
                )
                if response.prompt_tokens is not None
                else None
            )

            if not response.tool_calls:
                if nudged:
                    return self._fail(
                        run_id,
                        conversation_id,
                        usage,
                        started,
                        _error(
                            RunFailure.NO_STRUCTURED_ANSWER,
                            "model replied without calling submit_answer",
                            {"step": step},
                        ),
                    )
                nudged = True
                messages.append({"role": "assistant", "content": response.content or ""})
                messages.append({"role": "user", "content": NUDGE_SUBMIT_ANSWER})
                continue

            messages.append(_assistant_message(response))
            for index, call in enumerate(response.tool_calls):
                if index >= s.max_tool_calls_per_step:
                    payload = {
                        "error": self._record_rejected_call(
                            run_id,
                            model_call_id,
                            call,
                            usage,
                            _error(
                                ToolErrorCode.TOO_MANY_TOOL_CALLS,
                                f"at most {s.max_tool_calls_per_step} tool calls per step; "
                                "this call was not executed",
                            ),
                        )
                    }
                elif call.name == SUBMIT_ANSWER:
                    result = self._submit_answer(run_id, conversation_id, call, usage, started)
                    if isinstance(result, RunResult):
                        return result
                    # A rejected answer is a failed attempt and is recorded like one.
                    payload = {
                        "error": self._record_rejected_call(
                            run_id, model_call_id, call, usage, result
                        )
                    }
                else:
                    payload = self._execute_tool(run_id, model_call_id, call, usage)
                last_error = payload.get("error", last_error)
                messages.append(_tool_message(call.id, payload))

        return self._fail(
            run_id,
            conversation_id,
            usage,
            started,
            _error(
                RunFailure.BUDGET_EXHAUSTED,
                "step budget exhausted without an answer",
                {"budget": "steps", "max_agent_steps": s.max_agent_steps, "last_error": last_error},
            ),
        )

    def _time_budget_error(self, last_error: dict[str, Any] | None) -> dict[str, Any]:
        return _error(
            RunFailure.BUDGET_EXHAUSTED,
            "run time budget exhausted",
            {
                "budget": "time",
                "max_run_seconds": self._settings.max_run_seconds,
                "last_error": last_error,
            },
        )

    # ------------------------------------------------------------------ context

    def _context_budget(self) -> dict[str, Any]:
        s = self._settings
        return {
            "context_tokens": s.llm_context_tokens,
            "output_reserve_tokens": s.llm_output_reserve_tokens,
        }

    def _over_context(self, prompt_tokens: int) -> bool:
        s = self._settings
        if s.llm_context_tokens is None:
            return False
        return prompt_tokens > s.llm_context_tokens - s.llm_output_reserve_tokens

    @staticmethod
    def _estimate_prompt(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        known: tuple[int, int] | None,
    ) -> int:
        """Server-reported count for what it has seen + a conservative estimate for the rest.

        `known` counts prompt+completion tokens of the previous call; its completion is the
        assistant message appended right after, so only later messages are estimated.
        """
        if known is None:
            return _estimate_tokens(messages) + _estimate_tokens(tools)
        counted, covered = known
        return counted + _estimate_tokens(messages[covered + 1 :])

    # ------------------------------------------------------------------ tools

    def _next_op_seq(self, session: Session, run_id: str) -> int:
        current = session.scalar(
            select(func.max(Operation.sequence_no)).where(Operation.run_id == run_id)
        )
        return (current or 0) + 1

    def _execute_tool(
        self, run_id: str, model_call_id: str, call: ToolCallRequest, usage: _Usage
    ) -> dict[str, Any]:
        s = self._settings
        # Compute in a read-only session (closed afterwards), then write in a short
        # transaction, so a slow first dataset load never holds the database.
        with self._sessions() as read_session:
            ctx = ToolContext(read_session, s.data_dir, s.max_tool_result_rows)
            started_at = utcnow()
            outcome = execute(ctx, call.name, call.arguments)
            completed_at = utcnow()
        with write_transaction(self._sessions) as session:
            if outcome.ok:
                outcome = self._resolve_views(session, outcome)
                persist_views(session, outcome.new_views)  # same transaction as the Operation
            operation = self._operation(
                session, run_id, model_call_id, call, outcome, started_at, completed_at
            )
            usage.operations += 1
            if not outcome.ok:
                usage.failed_operations += 1
                self._emit(
                    session, run_id, EventType.TOOL_FAILED, EntityType.OPERATION, operation.id
                )
                return {"error": outcome.error}
            assert outcome.result is not None and outcome.model_view is not None
            self._emit(
                session, run_id, EventType.TOOL_SUCCEEDED, EntityType.OPERATION, operation.id
            )
            for draft in outcome.new_views:
                self._emit(session, run_id, EventType.VIEW_CREATED, EntityType.VIEW, draft.id)
            evidence = Evidence(operation_id=operation.id, result_json=outcome.result)
            session.add(evidence)
            session.flush()
            self._emit(
                session, run_id, EventType.EVIDENCE_CREATED, EntityType.EVIDENCE, evidence.id
            )
            assert outcome.args is not None
            for key, caveat in method_caveats(call.name, outcome.args, outcome.result):
                self._record_assumption(
                    session,
                    run_id,
                    caveat,
                    "method_template",
                    template_key=key,
                    operation_id=operation.id,
                )
            return self._model_view(evidence.id, outcome.model_view)

    @staticmethod
    def _resolve_views(session: Session, outcome: ToolOutcome) -> ToolOutcome:
        """Reuse a view that another run committed after this tool computed its draft.

        Drafts are computed in a read session; if an identical definition was persisted
        since, the draft ID is replaced by the existing view's ID everywhere in the
        outcome, and the view is reported as reused instead of failing on the unique index.
        """
        replacements: dict[str, str] = {}
        remaining = []
        for draft in outcome.new_views:
            existing = session.scalar(
                select(DatasetView.id).where(
                    DatasetView.source_id == draft.source_id,
                    DatasetView.definition_sha256 == draft.definition_sha256,
                )
            )
            if existing is None:
                remaining.append(draft)
            else:
                replacements[draft.id] = existing
        if not replacements:
            return outcome

        def remap(value: Any) -> Any:
            text_value = json.dumps(value)
            for old, new in replacements.items():
                text_value = text_value.replace(old, new)
            data = json.loads(text_value)
            if isinstance(data, dict) and "reused" in data:
                data["reused"] = True
            return data

        return dataclasses.replace(
            outcome,
            result=remap(outcome.result),
            model_view=remap(outcome.model_view),
            output_ids=[replacements.get(i, i) for i in outcome.output_ids],
            new_views=remaining,
        )

    def _record_rejected_call(
        self,
        run_id: str,
        model_call_id: str,
        call: ToolCallRequest,
        usage: _Usage,
        error: dict[str, Any],
    ) -> dict[str, Any]:
        outcome = ToolOutcome(args=None, input_ids=[], result=None, error=error)
        with write_transaction(self._sessions) as session:
            now = utcnow()
            operation = self._operation(session, run_id, model_call_id, call, outcome, now, now)
            self._emit(session, run_id, EventType.TOOL_FAILED, EntityType.OPERATION, operation.id)
        usage.operations += 1
        usage.failed_operations += 1
        return error

    def _operation(
        self,
        session: Session,
        run_id: str,
        model_call_id: str,
        call: ToolCallRequest,
        outcome: ToolOutcome,
        started_at: Any,
        completed_at: Any,
    ) -> Operation:
        operation = Operation(
            run_id=run_id,
            model_call_id=model_call_id,
            sequence_no=self._next_op_seq(session, run_id),
            tool_call_id=call.id[:100],
            tool_name=call.name[:100],
            raw_arguments=call.arguments,
            args_json=outcome.args,
            input_ids_json=outcome.input_ids,
            output_ids_json=outcome.output_ids,
            status="succeeded" if outcome.ok else "failed",
            error_json=outcome.error,
            started_at=started_at,
            completed_at=completed_at,
        )
        session.add(operation)
        session.flush()
        return operation

    def _model_view(self, evidence_id: str, compact: dict[str, Any]) -> dict[str, Any]:
        """What the model sees: compact result + evidence ID. Evidence keeps the full result."""
        if len(json.dumps(compact)) > self._settings.max_tool_result_chars:
            return {
                "evidence_id": evidence_id,
                "notice": (
                    "The result was computed and stored, but it is too large to show. "
                    "Request fewer columns, fewer groups, or fewer metrics."
                ),
            }
        return {"evidence_id": evidence_id, "result": compact}

    # ------------------------------------------------------------------ answer

    def _submit_answer(
        self,
        run_id: str,
        conversation_id: str,
        call: ToolCallRequest,
        usage: _Usage,
        started: float,
    ) -> RunResult | dict[str, Any]:
        parsed = parse_arguments(call.arguments)
        if isinstance(parsed, ToolOutcome):
            assert parsed.error is not None
            return parsed.error
        challenge = self._challenges.get(run_id)
        try:
            answer = answer_model(challenge is not None).model_validate(parsed)
        except ValidationError as exc:
            return _error(ToolErrorCode.INVALID_ARGUMENTS, summarize_validation_error(exc))

        cited = {eid for claim in answer.claims for eid in claim.evidence_ids}
        # Citation scope: this run, plus its ancestors for a challenge branch (invariant 2).
        scope = (run_id, *challenge.lineage_run_ids) if challenge else (run_id,)
        with write_transaction(self._sessions) as session:
            current = session.get(AnalysisRun, run_id)
            assert current is not None
            if current.status != RunStatus.RUNNING:  # e.g. marked INTERRUPTED meanwhile
                logger.warning("run %s is %s; answer not recorded", run_id, current.status)
                return RunResult(
                    run_id, conversation_id, RunStatus(current.status), error=current.error_json
                )
            run_evidence = set(
                session.scalars(
                    select(Evidence.id)
                    .join(Operation, Evidence.operation_id == Operation.id)
                    .where(Operation.run_id.in_(scope))
                )
            )
            unknown = sorted(cited - run_evidence)
            if unknown:
                where = "this run or the earlier analysis" if challenge else "this run"
                return _error(
                    ToolErrorCode.INVALID_CITATIONS,
                    f"claims cite evidence_ids that were not produced in {where}",
                    {
                        "unknown_evidence_ids": unknown,
                        "valid_evidence_ids": self._citable_hint(session, run_id, challenge),
                        "valid_count": len(run_evidence),
                    },
                )
            revisable: set[str] = set()
            if isinstance(answer, SubmitChallengeAnswerInput):
                assert challenge is not None
                revisable = set(
                    session.scalars(
                        select(Claim.id).where(Claim.run_id.in_(challenge.lineage_run_ids))
                    )
                )
                bad = sorted(
                    {c.revises_claim_id for c in answer.claims if c.revises_claim_id} - revisable
                )
                if bad:
                    return _error(
                        ToolErrorCode.INVALID_REVISION,
                        "revises_claim_id must name a claim of the earlier analysis",
                        {"unknown_claim_ids": bad, "valid_claim_ids": sorted(revisable)},
                    )
                # A claim revising the challenged claim must agree with the verdict on it;
                # otherwise the record would hold two contradictory agent-stated relations.
                clash = [
                    str(c.revision_kind)
                    for c in answer.claims
                    if c.revises_claim_id == challenge.target_claim_id
                    and c.revision_kind != answer.verdict_kind
                ]
                if clash:
                    return _error(
                        ToolErrorCode.INVALID_REVISION,
                        "a claim revising the challenged claim must use the same kind as "
                        "verdict_kind",
                        {"verdict_kind": str(answer.verdict_kind), "revision_kinds": clash},
                    )

            claim_ids: list[str] = []
            for seq, draft in enumerate(answer.claims, start=1):
                claim = Claim(run_id=run_id, sequence_no=seq, text=draft.text, status="proposed")
                session.add(claim)
                session.flush()
                claim_ids.append(claim.id)
                for evidence_id in dict.fromkeys(draft.evidence_ids):  # dedupe, keep order
                    session.add(
                        ClaimEvidence(
                            claim_id=claim.id, evidence_id=evidence_id, origin="agent_proposed"
                        )
                    )
                revises = getattr(draft, "revises_claim_id", None)
                if revises is not None:
                    session.add(
                        ClaimRevision(
                            claim_id=claim.id,
                            revised_claim_id=revises,
                            kind=str(draft.revision_kind),  # type: ignore[attr-defined]
                            origin="agent_proposed",
                        )
                    )
                session.flush()
                self._emit(session, run_id, EventType.CLAIM_CREATED, EntityType.CLAIM, claim.id)
                for caveat in dict.fromkeys(draft.caveats):
                    self._record_assumption(
                        session, run_id, caveat, "agent_stated", claim_id=claim.id
                    )

            if isinstance(answer, SubmitChallengeAnswerInput):
                assert challenge is not None
                verdict = RevisionVerdict(
                    revision_id=challenge.revision_id,
                    kind=str(answer.verdict_kind),
                    rationale=answer.verdict_rationale,
                    origin="agent_proposed",
                )
                session.add(verdict)
                session.flush()
                self._emit(
                    session, run_id, EventType.VERDICT_RECORDED, EntityType.VERDICT, verdict.id
                )
                header = f"Verdict on the challenged claim: {answer.verdict_kind}."
                content = f"{header} {answer.verdict_rationale}\n\n{answer.explanation}"
            else:
                content = answer.explanation
            if answer.caveats:
                content += "\n\nCaveats:\n" + "\n".join(f"- {c}" for c in answer.caveats)
            message = ChatMessage(
                conversation_id=conversation_id,
                run_id=run_id,
                role="assistant",
                content=content,
                sequence_no=self._next_message_seq(session, conversation_id),
            )
            session.add(message)
            session.flush()
            self._emit(session, run_id, EventType.ASSISTANT_MESSAGE, EntityType.MESSAGE, message.id)
            # Answer-level caveats qualify the answer as a whole, never each claim.
            for caveat in dict.fromkeys(answer.caveats):
                self._record_assumption(
                    session, run_id, caveat, "agent_stated", message_id=message.id
                )
            self._emit(session, run_id, EventType.RUN_COMPLETED, EntityType.RUN, run_id)
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            run.status = RunStatus.COMPLETED
            run.completed_at = utcnow()
            run.usage_json = self._usage_json(usage, started)
        return RunResult(run_id, conversation_id, RunStatus.COMPLETED, claim_ids)

    # ------------------------------------------------------------------ records

    def _dataset_context(self, source_ids: Sequence[str] | None = None) -> list[dict[str, Any]]:
        """Registered datasets in registration order; only `source_ids` when given."""
        with self._sessions() as session:
            query = select(DatasetSource).order_by(DatasetSource.created_at)
            if source_ids is not None:
                query = query.where(DatasetSource.id.in_(list(source_ids)))
            sources = session.scalars(query)
            return [
                {
                    "source_id": src.id,
                    "name": src.name,
                    "sha256": src.sha256,
                    "root_view_id": root_view_id(session, src.id),
                    "row_count": src.row_count,
                    "columns": src.schema_json,
                }
                for src in sources
            ]

    def _next_message_seq(self, session: Session, conversation_id: str) -> int:
        current = session.scalar(
            select(func.max(ChatMessage.sequence_no)).where(
                ChatMessage.conversation_id == conversation_id
            )
        )
        return (current or 0) + 1

    def _start_run(
        self,
        question: str,
        conversation_id: str | None,
        datasets: list[dict[str, Any]],
        challenge: tuple[str, str, tuple[str, ...], str] | None = None,
        scope: list[str] | None = None,
    ) -> PendingRun:
        """`challenge` = (parent run, target claim, parent lineage, model-visible brief).
        `scope`: the explicit dataset scope (sorted source IDs), recorded only when set, so
        unscoped run configs are unchanged."""
        s = self._settings
        config = {
            "llm": self._llm.describe(),
            "prompt_version": PROMPT_VERSION,
            "tool_schema_hash": tool_schema_hash(challenge=challenge is not None),
            "budgets": {
                "max_agent_steps": s.max_agent_steps,
                "max_run_seconds": s.max_run_seconds,
                "max_tool_calls_per_step": s.max_tool_calls_per_step,
                "max_tool_result_rows": s.max_tool_result_rows,
                "max_tool_result_chars": s.max_tool_result_chars,
            },
            "datasets": [{"source_id": d["source_id"], "sha256": d["sha256"]} for d in datasets],
        }
        if challenge is not None:
            config["challenge"] = {"parent_run_id": challenge[0], "target_claim_id": challenge[1]}
        if scope is not None:
            config["dataset_scope"] = scope
        with write_transaction(self._sessions) as session:
            if conversation_id is None:
                conversation = Conversation()
                session.add(conversation)
                session.flush()
                conversation_id = conversation.id
            elif session.get(Conversation, conversation_id) is None:
                raise UnknownConversationError(f"unknown conversation: {conversation_id}")
            active = session.scalar(
                select(AnalysisRun.id).where(
                    AnalysisRun.conversation_id == conversation_id,
                    AnalysisRun.status == RunStatus.RUNNING,
                )
            )
            if active is not None:
                raise ConversationBusyError(conversation_id, active)
            run = AnalysisRun(
                conversation_id=conversation_id,
                parent_run_id=challenge[0] if challenge else None,
                status=RunStatus.RUNNING,
                config_json=config,
            )
            session.add(run)
            try:
                session.flush()
            except IntegrityError as exc:  # lost a race: the partial unique index fired
                raise ConversationBusyError(conversation_id, None) from exc
            question_message = ChatMessage(
                conversation_id=conversation_id,
                run_id=run.id,
                role="user",
                content=question,
                sequence_no=self._next_message_seq(session, conversation_id),
            )
            session.add(question_message)
            session.flush()
            self._runs[run.id] = (conversation_id, question_message.id)
            message_event = EventType.CHALLENGE_SUBMITTED if challenge else EventType.USER_MESSAGE
            self._emit(session, run.id, message_event, EntityType.MESSAGE, question_message.id)
            self._emit(session, run.id, EventType.RUN_STARTED, EntityType.RUN, run.id)
            context: ChallengeContext | None = None
            if challenge is not None:
                parent_run_id, target_claim_id, lineage, prompt = challenge
                revision = Revision(
                    parent_run_id=parent_run_id,
                    child_run_id=run.id,
                    challenge_message_id=question_message.id,
                    target_claim_id=target_claim_id,
                )
                session.add(revision)
                session.flush()
                self._emit(
                    session, run.id, EventType.BRANCH_CREATED, EntityType.REVISION, revision.id
                )
                context = ChallengeContext(
                    revision.id, parent_run_id, target_claim_id, lineage, prompt
                )
                self._challenges[run.id] = context
            return PendingRun(
                run.id, conversation_id, question_message.id, question, datasets, context
            )

    def _record_model_call(
        self,
        run_id: str,
        step: int,
        response: ModelResponse | None,
        error: dict[str, Any] | None,
    ) -> str:
        with write_transaction(self._sessions) as session:
            call = ModelCall(
                run_id=run_id,
                step_no=step,
                content=response.content if response else None,
                tool_calls_json=[tc.model_dump() for tc in response.tool_calls] if response else [],
                finish_reason=response.finish_reason if response else None,
                usage_json=(
                    {
                        "prompt_tokens": response.prompt_tokens,
                        "completion_tokens": response.completion_tokens,
                        "cached_prompt_tokens": response.cached_prompt_tokens,
                        "reasoning_tokens": response.reasoning_tokens,
                    }
                    if response
                    else None
                ),
                latency_ms=response.latency_ms if response else 0,
                reasoning_chars_discarded=response.reasoning_chars_discarded if response else 0,
                error_json=error,
            )
            session.add(call)
            session.flush()
            return call.id

    def _emit(
        self,
        session: Session,
        run_id: str,
        event_type: EventType,
        entity_type: EntityType,
        entity_id: str,
    ) -> None:
        conversation_id, question_message_id = self._runs[run_id]
        emit(
            session,
            conversation_id=conversation_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            run_id=run_id,
            message_id=question_message_id,
        )

    def _record_assumption(
        self,
        session: Session,
        run_id: str,
        text: str,
        source: str,
        *,
        template_key: str | None = None,
        claim_id: str | None = None,
        operation_id: str | None = None,
        message_id: str | None = None,
    ) -> None:
        """Store an assumption (agent-stated text is deduplicated per run) and link it to
        exactly one target. Status is always 'not_tested': nothing here checks it."""
        assumption = None
        if source == "agent_stated":
            assumption = session.scalars(
                select(Assumption).where(
                    Assumption.run_id == run_id,
                    Assumption.source == source,
                    Assumption.text == text,
                )
            ).first()
        if assumption is None:
            assumption = Assumption(
                run_id=run_id,
                text=text,
                source=source,
                template_key=template_key,
                status="not_tested",
            )
            session.add(assumption)
            session.flush()
            self._emit(
                session, run_id, EventType.ASSUMPTION_RECORDED, EntityType.ASSUMPTION, assumption.id
            )
        session.add(
            AssumptionLink(
                assumption_id=assumption.id,
                claim_id=claim_id,
                operation_id=operation_id,
                message_id=message_id,
            )
        )
        session.flush()

    def _history(self, conversation_id: str, run_id: str) -> list[dict[str, Any]]:
        """Earlier turns for the model: questions and claims only (ADR-005, option A)."""
        limit = 3
        with self._sessions() as session:
            runs = session.scalars(
                select(AnalysisRun)
                .where(AnalysisRun.conversation_id == conversation_id, AnalysisRun.id != run_id)
                .order_by(AnalysisRun.created_at.desc())
                .limit(limit)
            ).all()
            history = []
            for run in reversed(runs):
                question = session.scalar(
                    select(ChatMessage.content).where(
                        ChatMessage.run_id == run.id, ChatMessage.role == "user"
                    )
                )
                claims = session.scalars(
                    select(Claim.text).where(Claim.run_id == run.id).order_by(Claim.sequence_no)
                ).all()
                revision = session.scalar(select(Revision).where(Revision.child_run_id == run.id))
                if revision is not None:  # a challenge: say what was challenged and how
                    target = session.get(Claim, revision.target_claim_id)
                    verdict = session.scalar(
                        select(RevisionVerdict.kind).where(
                            RevisionVerdict.revision_id == revision.id
                        )
                    )
                    question = (
                        f'Challenge of the claim "{target.text if target else "?"}": '
                        f"{question or ''}" + (f" (verdict: {verdict})" if verdict else "")
                    )
                history.append(
                    {
                        "question": question or "",
                        "status": run.status,
                        "claims": list(claims),
                        "error_code": (run.error_json or {}).get("code"),
                    }
                )
            return history

    def _usage_json(self, usage: _Usage, started: float) -> dict[str, Any]:
        return {**usage.__dict__, "wall_ms": int((self._clock() - started) * 1000)}

    def _fail(
        self,
        run_id: str,
        conversation_id: str,
        usage: _Usage,
        started: float,
        error: dict[str, Any],
    ) -> RunResult:
        with write_transaction(self._sessions) as session:
            run = session.get(AnalysisRun, run_id)
            assert run is not None
            if run.status != RunStatus.RUNNING:  # already finished elsewhere: never overwrite
                return RunResult(
                    run_id, conversation_id, RunStatus(run.status), error=run.error_json
                )
            run.status = RunStatus.FAILED
            run.error_json = error
            run.completed_at = utcnow()
            run.usage_json = self._usage_json(usage, started)
            self._emit(session, run_id, EventType.RUN_FAILED, EntityType.RUN, run_id)
        return RunResult(run_id, conversation_id, RunStatus.FAILED, error=error)

"""A scripted stand-in model for exercising the evaluation pipeline without Ollama.

It behaves like a careful but literal analyst, on purpose:
- it summarizes the reference column on the ROOT view (never filters), so tasks that
  need a subset come out wrong and the scorer's row check must catch it;
- on a challenge it re-summarizes as the corrected reference describes (pitfall-aware),
  and gives the expected verdict.
Its scores are therefore known in advance; `tests/unit/test_eval_harness.py` uses it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from tasks import Reference, Task

from app.agent.model_client import Message, ModelResponse, tool_call


def _number(value: float, proportion: bool) -> str:
    return f"{value * 100:.1f}%" if proportion else f"{value:,.2f}"


def _claim(reference: Reference, result: dict[str, Any]) -> str:
    """One sentence stating every group's value from the tool result."""
    column, metric = reference.column, reference.metric
    parts = []
    for group in result["groups"]:
        name = "/".join(str(v) for v in group["key"].values()) or "all rows"
        summary = group["columns"][column]
        if metric == "proportions":
            hit = next((p for p in summary["proportions"] or [] if p["value"] in _targets()), None)
            value = _number(hit["proportion"], True) if hit else "n/a"
        else:
            value = _number(summary[metric], False)
        parts.append(f"{name}: {value}")
    return f"The {metric} of {column} is " + "; ".join(parts) + "."


def _targets() -> set[str]:
    # The categories the proportion tasks ask about (see tasks.py).
    return {">50K", "yes", "Prof-specialty", "Married-civ-spouse"}


class SmokeModel:
    def __init__(self, task: Task, root_view_id: str, source_id: str, challenge: bool) -> None:
        self.task, self.root, self.source, self.challenge = task, root_view_id, source_id, challenge

    def describe(self) -> dict[str, Any]:
        return {"provider": "smoke", "model": "scripted-literal-analyst", "task": self.task.id}

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        timeout_s: float | None = None,
    ) -> ModelResponse:
        seen = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        seen = seen[-1:] if seen else []  # only this run's latest result matters
        reference = (
            self.task.corrected()
            if self.challenge and self.task.corrected
            else self.task.reference()
        )
        if not seen or "evidence_id" not in seen[-1]:
            if reference.column is None:  # e.g. a count of missing values
                return ModelResponse(
                    tool_calls=[tool_call("inspect_dataset", {"source_id": self.source})]
                )
            return ModelResponse(
                tool_calls=[
                    tool_call(
                        "summarize",
                        {
                            "view_id": self.root,
                            "columns": [reference.column],
                            "group_by": sorted(reference.group_by),
                            "metrics": [reference.metric],
                        },
                    )
                ]
            )
        evidence = seen[-1]
        if self.task.suite == "external":  # it has no recipe for these: it answers nothing
            text = f"The dataset has {evidence['result']['row_count']:,} rows."
        elif reference.column is None:
            missing = {c["name"]: c["n_missing"] for c in evidence["result"]["columns"]}
            text = f"The workclass is unknown for {missing['workclass']:,} people."
        else:
            text = _claim(reference, evidence["result"])
        answer: dict[str, Any] = {
            "explanation": text,
            "claims": [{"text": text, "evidence_ids": [evidence["evidence_id"]]}],
            "caveats": [],
        }
        if self.challenge:
            verdict = sorted(self.task.expected_verdicts)[0]
            answer["verdict_kind"] = verdict
            answer["verdict_rationale"] = f"Re-examined with {reference.metric} by group."
        return ModelResponse(tool_calls=[tool_call("submit_answer", answer)])

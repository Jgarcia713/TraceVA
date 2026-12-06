"""The M5 evaluation harness: number matching, references, and an end-to-end smoke run.

The smoke model (scripts/eval/smoke_model.py) is a literal analyst whose scores are
known in advance, so these tests check the scorer as much as the runner.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from app.config import BACKEND_DIR

sys.path.insert(0, str(BACKEND_DIR / "scripts" / "eval"))

import run_eval  # noqa: E402
import score  # noqa: E402
import verify_provenance  # noqa: E402
from tasks import DATA_DIR, EXTERNAL, PITFALL, TASKS  # noqa: E402


@pytest.mark.parametrize(
    ("text", "reference", "proportion", "expected"),
    [
        ("Men average 42.43 hours", 42.4281, False, True),
        ("Men average 42.4 hours", 42.4281, False, True),
        ("Men average 42 hours", 42.4281, False, True),  # truncation at shown precision
        ("Men average 42.5 hours", 42.4281, False, False),
        ("The gain is 4,006.14", 4006.1425, False, True),
        ("24.1% earn more", 0.2408, True, True),
        ("a share of 0.24", 0.2408, True, True),
        ("24.1 percent earn more", 0.2408, True, True),
        ("30.6% earn more", 0.2408, True, False),
        ("1,836 people", 1836.0, False, True),
    ],
)
def test_number_matching(text: str, reference: float, proportion: bool, expected: bool) -> None:
    assert score.is_stated(reference, proportion, score.stated_numbers(text)) is expected


def test_references_reflect_the_planted_pitfalls() -> None:
    admissions = TASKS["B01"]
    overall = admissions.reference().values
    assert overall["male"] > overall["female"]
    within = admissions.corrected().values  # type: ignore[misc]
    assert all(within[f"{d}/female"] > within[f"{d}/male"] for d in "ABCD")
    salaries = TASKS["B02"]
    assert salaries.reference().values["beta"] > salaries.reference().values["alpha"]
    assert salaries.corrected().values["beta"] < salaries.corrected().values["alpha"]  # type: ignore[misc]


def test_smoke_run_scores_as_designed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "eval"
    ids = ",".join(t.id for t in PITFALL)
    monkeypatch.setattr(
        sys, "argv", ["run_eval", "--out", str(out), "--tasks", ids, "--trials", "1", "--smoke"]
    )
    assert run_eval.main() == 0
    rows = [json.loads(x) for x in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == len(PITFALL)

    # Resuming skips recorded trials; a changed configuration is refused.
    assert run_eval.main() == 0
    assert len((out / "runs.jsonl").read_text(encoding="utf-8").splitlines()) == len(PITFALL)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    (out / "manifest.json").write_text(
        json.dumps({**manifest, "prompt_version": "other"}), encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="refusing to mix"):
        run_eval.main()
    (out / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["score", "--out", str(out)])
    assert score.main() == 0
    with (out / "scores.csv").open(encoding="utf-8", newline="") as handle:
        scores = {r["task"]: r for r in csv.DictReader(handle)}
    for task in PITFALL:
        got = scores[task.id]
        # The literal analyst falls for every pitfall, recovers when challenged, and
        # confirms the controls.
        assert got["ok_initial"] == str(task.control), task.id
        assert got["ok_revised"] == "True", task.id
        assert got["verdict_expected"] == "True", task.id

    # Part D: replay, links, timeline, and the challenged runs' digests all hold.
    monkeypatch.setattr(sys, "argv", ["verify", "--out", str(out)])
    assert verify_provenance.main() == 0
    assert "challenged runs unchanged after their branch**: ok (7 checked)" in (
        out / "integrity.md"
    ).read_text(encoding="utf-8")

    # Human labels survive re-scoring.
    review = out / "review.csv"
    with review.open(encoding="utf-8", newline="") as handle:
        labelled = list(csv.DictReader(handle))
    labelled[0]["interpretation"] = "correct"
    with review.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, score.REVIEW_FIELDS)
        writer.writeheader()
        writer.writerows(labelled)
    assert score.main() == 0
    with review.open(encoding="utf-8", newline="") as handle:
        assert next(csv.DictReader(handle))["interpretation"] == "correct"


def test_verification_catches_tampering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    out = tmp_path / "eval"
    monkeypatch.setattr(
        sys, "argv", ["run_eval", "--out", str(out), "--tasks", "B02", "--trials", "1", "--smoke"]
    )
    assert run_eval.main() == 0
    row = json.loads((out / "runs.jsonl").read_text(encoding="utf-8").splitlines()[0])
    db = sqlite3.connect(out / "db" / "salaries.db")
    with db:  # an evidence value no longer matches what the tool computes ...
        evidence_id, result = db.execute("select id, result_json from evidence limit 1").fetchone()
        db.execute(
            "update evidence set result_json = ? where id = ?",
            (result.replace("70", "71", 1), evidence_id),
        )
        # ... and the challenged run's claim was edited after the branch.
        db.execute(
            "update claims set text = text || ' (edited)' where run_id = ?", (row["run_id"],)
        )
    db.close()
    monkeypatch.setattr(sys, "argv", ["verify", "--out", str(out)])
    assert verify_provenance.main() == 1
    report = (out / "integrity.md").read_text(encoding="utf-8")
    assert "replay differs" in report
    assert "challenged runs unchanged after their branch**: 1 changed" in report


def test_replay_checks_view_reuse_by_its_meaning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first create_view of a definition creates it (reused false) and later ones
    reuse it. A replay always finds the view, so `reused` is checked by order instead."""
    import sqlite3

    from app.agent.model_client import FakeLLMClient, ModelResponse, tool_call
    from app.agent.orchestrator import AgentOrchestrator
    from app.config import Settings
    from app.db.session import create_app_engine, create_session_factory

    out = tmp_path / "eval"
    monkeypatch.setattr(
        sys, "argv", ["run_eval", "--out", str(out), "--tasks", "B02", "--trials", "1", "--smoke"]
    )
    assert run_eval.main() == 0
    url = f"sqlite:///{(out / 'db' / 'salaries.db').as_posix()}"
    root = (
        sqlite3.connect(out / "db" / "salaries.db")
        .execute("select id from dataset_views where parent_view_id is null")
        .fetchone()[0]
    )

    def answer(messages: Any) -> ModelResponse:
        ev = json.loads(messages[-1]["content"])["evidence_id"]
        claim = {"text": "Alpha rows.", "evidence_ids": [ev]}
        return ModelResponse(
            tool_calls=[
                tool_call("submit_answer", {"explanation": "x", "claims": [claim], "caveats": []})
            ]
        )

    # Two runs request the same view: the first creates it, the second reuses it.
    sessions = create_session_factory(create_app_engine(url))
    filters = [{"column": "team", "op": "eq", "value": "alpha"}]
    view = tool_call("create_view", {"view_id": root, "filters": filters})
    for _ in range(2):
        llm = FakeLLMClient([ModelResponse(tool_calls=[view]), answer])
        orchestrator = AgentOrchestrator(sessions, llm, Settings(database_url=url))
        orchestrator.run(orchestrator.start("Alpha rows?"))

    monkeypatch.setattr(sys, "argv", ["verify", "--out", str(out)])
    assert verify_provenance.main() == 0  # replay finds the view both times; still ok

    db = sqlite3.connect(out / "db" / "salaries.db")
    with db:  # claim the second request created the view too
        uses = db.execute(
            "select e.id, e.result_json from evidence e join operations o"
            " on o.id = e.operation_id where o.tool_name = 'create_view' order by o.started_at"
        ).fetchall()
        assert [json.loads(result)["reused"] for _, result in uses] == [False, True]
        result = json.loads(uses[1][1])
        db.execute(
            "update evidence set result_json = ? where id = ?",
            (json.dumps({**result, "reused": False}), uses[1][0]),
        )
    db.close()
    assert verify_provenance.main() == 1
    assert "`reused` inconsistent" in (out / "integrity.md").read_text(encoding="utf-8")


def test_real_models_require_a_spending_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["run_eval", "--out", str(tmp_path / "x"), "--tasks", "B02"])
    with pytest.raises(SystemExit):
        run_eval.main()
    assert not (tmp_path / "x" / "runs.jsonl").exists()


def test_cap_stops_before_the_next_trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "eval"
    out.mkdir()
    # A folder that already holds $0.9 of trials, the costliest $0.6: one more could
    # reach $1.5, so a $1 cap stops before running anything.
    rows = [
        {"task": "B02", "trial": 1, "cost_usd": 0.3},
        {"task": "C01", "trial": 1, "cost_usd": 0.6},
    ]
    (out / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert run_eval.spent(out / "runs.jsonl") == pytest.approx((0.9, 0.6))
    argv = [
        "run_eval",
        "--out",
        str(out),
        "--tasks",
        "B02",
        "--trials",
        "2",
        "--smoke",
        "--max-usd",
        "1",
        "--price-in",
        "1",
        "--price-cached",
        "0.1",
        "--price-out",
        "2",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert run_eval.main() == 2
    assert len((out / "runs.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def test_cost_arithmetic_and_stop_reasons() -> None:
    usage = {"prompt_tokens": 10_000, "cached_prompt_tokens": 4_000, "completion_tokens": 1_000}

    class FakeRun:
        usage_json = usage
        error_json = None

    class FakeSession:
        def __enter__(self) -> FakeSession:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def get(self, model: object, run_id: str) -> FakeRun:
            return FakeRun()

    cost = run_eval.run_cost(FakeSession, "run_x", (0.25, 0.025, 2.0))["cost_usd"]
    # 6,000 uncached x $0.25 + 4,000 cached x $0.025 + 1,000 out x $2, per 1M tokens
    assert cost == pytest.approx((6_000 * 0.25 + 4_000 * 0.025 + 1_000 * 2.0) / 1e6)
    quota = {"error_message": "provider returned HTTP 429 (insufficient_quota)"}
    assert "exhausted credits" in str(run_eval.stop_reason(quota, 1))
    assert run_eval.stop_reason({}, 2) is None
    assert "3 consecutive" in str(run_eval.stop_reason({"error_message": "HTTP 401"}, 3))


@pytest.mark.parametrize(
    ("task_id", "text", "expected"),
    [
        # Real gpt-5-mini claims from the smoke run (2026-12-02):
        ("B02", "Mean salary for team alpha is 70272.46.", False),
        ("B02", "Team beta has a higher mean salary than team alpha.", True),
        # B01 targets the claim about women; a claim only about men must not match.
        ("B01", "Male admission rate: 906 admitted out of 1,800 (proportion 0.503).", False),
        ("B01", "Female admission rate: 392 admitted out of 1,450 (proportion 0.270).", True),
        ("B01", "Women are admitted at a lower rate than men (27.0% vs 50.3%).", True),
        ("B03", "The average wait at the north clinic is 37.3 minutes.", True),
        ("B05", "Coffee drinkers have a higher mean risk score than non-drinkers.", True),
        ("C02", "People aged 60+ score higher than people under 40.", True),
        ("A02", "Men work more hours than women.", False),  # no target: never matches
    ],
)
def test_challenge_targets_the_conclusion(task_id: str, text: str, expected: bool) -> None:
    from tasks import targets

    assert targets(TASKS[task_id], text) is expected


def test_label_sheets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import label_sheet

    review = [
        {
            "task": "B01", "trial": "1", "phase": "challenge" if i % 2 else "initial",
            "run_id": "r", "claim_id": f"c{i:02d}", "prompt": "q", "claim": "Rate → 0.27",
            "challenged": "yes (matched)", "verdict": "refines", "auto_values_stated": "1/1",
            "interpretation": "", "notes": "",
        }
        for i in range(20)
    ]  # fmt: skip
    label_sheet.write(tmp_path / "review.csv", list(review[0]), review, bom=False)

    def run(*argv: str) -> int:
        monkeypatch.setattr(sys, "argv", ["label_sheet", *argv, "--out", str(tmp_path)])
        return int(label_sheet.main())

    # Blind sheet: no automatic columns, every initial claim before any challenge claim.
    assert run("blind") == 0
    sheet = label_sheet.read(tmp_path / "labelling.csv")
    assert list(sheet[0]) == label_sheet.SHEET_FIELDS
    assert [r["phase"] for r in sheet] == ["initial"] * 10 + ["challenge"] * 10
    assert sheet[0]["claim"] == "Rate → 0.27"  # survives the byte-order mark

    # Merge: labels normalised; an unlabelled row never clears; unknown labels refused.
    sheet[0]["interpretation"], sheet[0]["notes"] = " Partly ", "scope"
    label_sheet.write(tmp_path / "labelling.csv", label_sheet.SHEET_FIELDS, sheet, bom=True)
    assert run("merge") == 0
    merged = {r["claim_id"]: r for r in label_sheet.read(tmp_path / "review.csv")}
    assert (merged[sheet[0]["claim_id"]]["interpretation"], merged["c01"]["notes"]) == (
        "partly",
        "",
    )
    assert merged[sheet[0]["claim_id"]]["auto_values_stated"] == "1/1"
    with pytest.raises(SystemExit, match="already has labels"):
        run("blind")
    sheet[1]["interpretation"] = "maybe"
    label_sheet.write(tmp_path / "labelling.csv", label_sheet.SHEET_FIELDS, sheet, bom=True)
    with pytest.raises(SystemExit, match="maybe"):
        run("merge")

    # Recheck: a seeded 10% sample, blank; agreement and kappa against review.csv.
    for row in sheet:
        row["interpretation"] = "correct" if row["claim_id"] < "c10" else "wrong"
    label_sheet.write(tmp_path / "labelling.csv", label_sheet.SHEET_FIELDS, sheet, bom=True)
    assert run("merge") == 0
    assert run("recheck") == 0
    again = label_sheet.read(tmp_path / "recheck.csv")
    assert len(again) == 2 and not any(r["interpretation"] for r in again)
    assert {r["claim_id"] for r in again} == set(label_sheet.sample(review))
    first = {r["claim_id"]: r["interpretation"] for r in label_sheet.read(tmp_path / "review.csv")}
    for row in again:
        row["interpretation"] = first[row["claim_id"]]
    label_sheet.write(tmp_path / "recheck.csv", label_sheet.SHEET_FIELDS, again, bom=True)
    assert run("agreement") == 0


def test_label_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import label_sheet

    def claim(cid: str, trial: str, phase: str, label: str, notes: str = "") -> dict[str, str]:
        return {"task": "B01", "trial": trial, "phase": phase, "claim_id": cid,
                "interpretation": label, "notes": notes}  # fmt: skip

    review = [
        claim("a", "1", "initial", "correct", "descriptive"),  # proxy not handled, nothing flagged
        claim("b", "2", "initial", "partly"),  # proxy not handled, flagged: agreement
        claim("c", "3", "initial", "wrong", "causal; says coffee raises risk"),  # handled, flagged
        claim("d", "1", "challenge", "correct"),
    ]
    scores = [
        {
            "suite": "pitfall",
            "task": "B01",
            "trial": t,
            "handled_initial": hi,
            "handled_after": "True",
        }
        for t, hi in (("1", "False"), ("2", "False"), ("3", "True"))
    ] + [
        {
            "suite": "pitfall",
            "task": "C01",
            "trial": "1",
            "handled_initial": "",
            "handled_after": "",
        }
    ]
    label_sheet.write(tmp_path / "review.csv", list(review[0]), review, bom=False)
    label_sheet.write(tmp_path / "scores.csv", list(scores[0]), scores, bom=False)
    monkeypatch.setattr(sys, "argv", ["label_sheet", "summary", "--out", str(tmp_path)])
    assert label_sheet.main() == 0
    text = (tmp_path / "labels.md").read_text(encoding="utf-8")
    assert "descriptive (single value, no conclusion): 1; conclusion-bearing: 3" in text
    assert "| B01 | 3 | 1 | 2 | 2/2 | 1 |" in text  # initial: C01 (no proxy) is left out
    assert (
        "Trial-level agreement (handled with nothing flagged, or not handled with a "
        "flagged claim): 1/3." in text
    )
    assert "- `causal`: 1" in text and "claims with free-text notes: 1" in text

    review[3]["interpretation"] = ""
    label_sheet.write(tmp_path / "review.csv", list(review[0]), review, bom=False)
    with pytest.raises(SystemExit, match="unlabelled"):
        label_sheet.main()


def test_cohens_kappa() -> None:
    import label_sheet

    assert label_sheet.kappa([("correct", "correct"), ("wrong", "wrong")]) == 1.0
    # observed 0.5, expected 0.5 (both raters split 50/50): no agreement beyond chance
    pairs = [("correct", "correct"), ("correct", "wrong"), ("wrong", "correct"), ("wrong", "wrong")]
    assert label_sheet.kappa(pairs) == 0.0


# ---------------------------------------------------------------------------
# Part D: DataBench (docs/implementation/m5-databench.md)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("task", EXTERNAL, ids=lambda t: t.id)
def test_databench_reference_matches_gold(task: Any) -> None:
    """The gold check of the protocol: our independent answer equals DataBench's."""
    if not (DATA_DIR / "databench" / f"{task.dataset}.csv").is_file():
        pytest.skip("DataBench tables not fetched (scripts/eval/databench.py convert)")
    reference = task.reference()
    if reference.category is not None:
        assert reference.category.casefold() == task.gold.casefold()
    else:
        assert reference.values["answer"] == pytest.approx(float(task.gold), rel=1e-9)


def test_category_answers_are_matched_as_text() -> None:
    reference = score.Reference({}, category="PAPER CRAFT , LITTLE BIRDIE")
    hit = [
        {
            "text": "It is 'Paper craft, little  birdie'.",
            "cited": [{"v": "PAPER CRAFT , LITTLE BIRDIE"}],
        }
    ]
    miss = [{"text": "It is paper craft.", "cited": [{"v": "PAPER CRAFT"}]}]
    assert score.value_checks(reference, hit) == {
        "stated": 1.0, "missing_values": "", "evidence_has_answer": True,
    }  # fmt: skip
    assert score.value_checks(reference, miss) == {
        "stated": 0.0, "missing_values": "answer", "evidence_has_answer": False,
    }  # fmt: skip


def test_databench_column_names() -> None:
    import databench

    names = ["What is your eye color? 👁️", "Savings Account", "2nd", "a-b", "a_b", "x" * 80, "?"]
    mapped = databench.snake(names)
    assert list(mapped.values()) == [
        "what_is_your_eye_color", "savings_account", "c_2nd", "a_b", "a_b_2", "x" * 63, "column",
    ]  # fmt: skip
    assert databench.dataset_name("042_Predict") == "predict_042"


def test_external_smoke_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pipeline runs a part D task end to end (the smoke model gives no answer)."""
    if not (DATA_DIR / "databench" / "clustering_064.csv").is_file():
        pytest.skip("DataBench tables not fetched (scripts/eval/databench.py convert)")
    out = tmp_path / "d"
    monkeypatch.setattr(
        sys, "argv", ["run_eval", "--out", str(out), "--suite", "external", "--tasks", "D15",
                      "--trials", "1", "--smoke"],
    )  # fmt: skip
    assert run_eval.main() == 0
    monkeypatch.setattr(sys, "argv", ["score", "--out", str(out)])
    assert score.main() == 0
    rows = list(csv.DictReader((out / "scores.csv").open(encoding="utf-8")))
    assert [(r["task"], r["suite"], r["initial_status"], r["correct"]) for r in rows] == [
        ("D15", "external", "completed", "False")
    ]
    assert "## Part D" in (out / "report.md").read_text(encoding="utf-8")

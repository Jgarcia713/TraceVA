"""The M5 evaluation harness: number matching, references, and an end-to-end smoke run.

The smoke model (scripts/eval/smoke_model.py) is a literal analyst whose scores are
known in advance, so these tests check the scorer as much as the runner.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

from app.config import BACKEND_DIR

sys.path.insert(0, str(BACKEND_DIR / "scripts" / "eval"))

import run_eval  # noqa: E402
import score  # noqa: E402
import verify_provenance  # noqa: E402
from tasks import PITFALL, TASKS  # noqa: E402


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

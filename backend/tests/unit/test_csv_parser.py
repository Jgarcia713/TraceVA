"""Parser 'csv-v1' (evaluation datasets) and the committed synthetic files."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.analysis.datasets import DatasetIntegrityError, parse_csv_v1, sha256_file
from app.analysis.registry import DATASETS
from app.config import REPO_DIR


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "data.csv"
    path.write_bytes(text.encode("utf-8"))
    return path


def test_types_and_missing(tmp_path: Path) -> None:
    frame = parse_csv_v1(
        write(tmp_path, "group,count,score,note\na,1,2.5,NA\nb,,3,\nc,3,1e2,null\n")
    )
    assert [str(t) for t in frame.dtypes] == ["category", "Int64", "Float64", "category"]
    assert frame["count"].isna().tolist() == [False, True, False]
    assert frame["score"].tolist() == [2.5, 3.0, 100.0]
    # Only an empty field is missing: "NA" and "null" are ordinary text.
    assert frame["note"].isna().tolist() == [False, True, False]
    assert set(frame["note"].dropna()) == {"NA", "null"}


@pytest.mark.parametrize("token", ["nan", "inf", "1_000", "0x1A", " 5"])
def test_number_lookalikes_stay_text(tmp_path: Path, token: str) -> None:
    frame = parse_csv_v1(write(tmp_path, f"x\n1\n{token}\n"))
    assert str(frame["x"].dtype) == "category"


@pytest.mark.parametrize(
    "text",
    [
        "a,b\n1,2,3\n",  # too many fields
        "a,a\n1,2\n",  # duplicate header (pandas would rename to a.1)
        "Bad Name\n1\n",  # not snake_case
        "a\n",  # header only
        "",  # empty file
    ],
)
def test_malformed_files_are_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(DatasetIntegrityError):
        parse_csv_v1(write(tmp_path, text))


EVAL_SETS = sorted(name for name, spec in DATASETS.items() if spec.evaluation)


@pytest.mark.parametrize("name", EVAL_SETS)
def test_committed_synthetic_files_match_their_pins(name: str) -> None:
    """The CSVs are committed with a -text rule, so a checkout reproduces the hash."""
    spec = DATASETS[name]
    path = REPO_DIR / "datasets" / spec.relative_path
    assert sha256_file(path) == spec.sha256
    frame = spec.parser(path)
    assert len(frame) > 0


def test_short_rows_are_not_padded(tmp_path: Path) -> None:
    with pytest.raises(DatasetIntegrityError, match="field count"):
        parse_csv_v1(write(tmp_path, "a,b\n1,2\n3\n"))

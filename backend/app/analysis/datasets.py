"""Dataset parsing, integrity checks, and the in-process dataframe cache.

Parsing rules are part of the reproducibility contract (ADR-001): any change to how a
file is parsed must bump the parser version so that derived results remain attributable.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from threading import Lock

import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

Parser = Callable[[Path], pd.DataFrame]


def column_kind(series: pd.Series) -> str:
    """Numeric (excluding booleans) vs categorical; determines applicable metrics."""
    return "numeric" if is_numeric_dtype(series) and not is_bool_dtype(series) else "categorical"


class DatasetIntegrityError(RuntimeError):
    """File missing, hash mismatch, path escape, or content not matching the parser."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_data_path(data_dir: Path, relative_path: str) -> Path:
    """Resolve a registry path under DATA_DIR, rejecting anything that escapes it."""
    base = data_dir.resolve()
    candidate = (base / relative_path).resolve()
    if not candidate.is_relative_to(base):
        raise DatasetIntegrityError(f"path escapes DATA_DIR: {relative_path!r}")
    return candidate


# ---------------------------------------------------------------------------
# UCI Adult, parser "adult-v1"
# ---------------------------------------------------------------------------

ADULT_PARSER_VERSION = "adult-v1"

ADULT_NUMERIC = [
    "age",
    "fnlwgt",
    "education_num",
    "capital_gain",
    "capital_loss",
    "hours_per_week",
]
ADULT_COLUMNS = [
    "age",
    "workclass",
    "fnlwgt",
    "education",
    "education_num",
    "marital_status",
    "occupation",
    "relationship",
    "race",
    "sex",
    "capital_gain",
    "capital_loss",
    "hours_per_week",
    "native_country",
    "income",
]
ADULT_INCOME_LABELS = {"<=50K", ">50K"}


def parse_adult(path: Path) -> pd.DataFrame:
    """Parse the UCI `adult.data` format.

    - no header; fields separated by ", " (comma + space)
    - "?" means missing; no other token is treated as missing
    - blank lines (e.g. the trailing one) are skipped
    - numeric columns -> nullable Int64; others -> categorical
    - income labels must be exactly "<=50K" or ">50K" (the adult.test variant with a
      trailing period is rejected, not silently normalized)
    """
    dtypes: dict[str, str] = {
        col: ("Int64" if col in ADULT_NUMERIC else "category") for col in ADULT_COLUMNS
    }
    try:
        frame = pd.read_csv(
            path,
            header=None,
            names=ADULT_COLUMNS,
            sep=",",
            skipinitialspace=True,
            na_values=["?"],
            keep_default_na=False,
            skip_blank_lines=True,
            dtype=dtypes,  # type: ignore[arg-type]
            on_bad_lines="error",
        )
    except (pd.errors.ParserError, ValueError) as exc:
        raise DatasetIntegrityError(f"malformed adult file {path.name}: {exc}") from exc
    # With keep_default_na=False, pandas pads short rows and empty fields with "" rather
    # than failing, which would silently create a "" category. Only "?" means missing.
    empty_fields = {
        col: frame.index[frame[col] == ""].tolist()[:5]
        for col in ADULT_COLUMNS
        if col not in ADULT_NUMERIC and (frame[col] == "").any()
    }
    if empty_fields:
        raise DatasetIntegrityError(f"empty fields (short or malformed rows): {empty_fields}")
    if frame["income"].isna().any():
        raise DatasetIntegrityError("income label is never missing in Adult ('?' found)")
    labels = set(frame["income"].unique())
    unexpected = labels - ADULT_INCOME_LABELS
    if unexpected:
        raise DatasetIntegrityError(f"unexpected income labels: {sorted(unexpected)}")
    return frame


# ---------------------------------------------------------------------------
# Generic CSV, parser "csv-v1" (evaluation datasets)
# ---------------------------------------------------------------------------

CSV_PARSER_VERSION = "csv-v1"
_CSV_COLUMN = re.compile(r"[a-z][a-z0-9_]{0,62}")
_CSV_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def parse_csv_v1(path: Path) -> pd.DataFrame:
    """Parse a plain CSV with a header row.

    - UTF-8, comma-separated, one header row of snake_case names (unique)
    - an empty field means missing; no other token does ("NA", "null" stay text)
    - a column is numeric if every non-missing value is a plain decimal number: Int64 if all
      are whole numbers written without a decimal point, otherwise Float64
    - every other column is categorical
    - a row with the wrong number of fields is an error, never padded
    """
    # pandas pads short rows with missing values and turns a surplus leading field into
    # an index, both silently, so field counts are checked independently first.
    with path.open(newline="", encoding="utf-8") as handle:
        rows = [row for row in csv.reader(handle) if row]
    if rows:
        width = len(rows[0])
        uneven = [i + 1 for i, row in enumerate(rows) if len(row) != width][:5]
        if uneven:
            raise DatasetIntegrityError(f"{path.name}: wrong field count on lines {uneven}")
    try:
        raw = pd.read_csv(
            path,
            dtype=str,
            index_col=False,
            keep_default_na=False,
            na_values=[""],
            skip_blank_lines=True,
            on_bad_lines="error",
            encoding="utf-8",
        )
    except (pd.errors.ParserError, pd.errors.EmptyDataError, ValueError) as exc:
        raise DatasetIntegrityError(f"malformed csv {path.name}: {exc}") from exc
    names = [str(c) for c in raw.columns]
    bad = [n for n in names if not _CSV_COLUMN.fullmatch(n)]
    if bad:  # also catches pandas' "x.1" renaming of duplicate headers
        raise DatasetIntegrityError(f"column names must be unique snake_case: {bad}")
    if raw.empty:
        raise DatasetIntegrityError(f"{path.name} has a header but no rows")
    columns: dict[str, pd.Series] = {}
    for name in names:
        text = raw[name]
        present = text.dropna()
        # A literal pattern, not to_numeric: "nan", "inf", "1_000" stay text.
        if len(present) and present.str.fullmatch(_CSV_NUMBER).all():
            whole = present.str.fullmatch(r"[+-]?\d+").all()
            columns[name] = pd.to_numeric(text).astype("Int64" if whole else "Float64")
        else:
            columns[name] = text.astype("category")
    return pd.DataFrame(columns)


# ---------------------------------------------------------------------------
# Cache: keyed by content identity, verified once per process
# ---------------------------------------------------------------------------

_cache: dict[tuple[str, str, str], pd.DataFrame] = {}
_cache_lock = Lock()


def load_frame(
    path: Path, expected_sha256: str, parser_version: str, parser: Parser
) -> pd.DataFrame:
    """Return the parsed frame, verifying the file hash on first load in this process."""
    key = (str(path), expected_sha256, parser_version)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    if not path.is_file():
        raise DatasetIntegrityError(f"dataset file not found: {path}")
    actual = sha256_file(path)
    if actual != expected_sha256:
        raise DatasetIntegrityError(
            f"hash mismatch for {path.name}: expected {expected_sha256}, got {actual}"
        )
    frame = parser(path)
    with _cache_lock:
        _cache[key] = frame
    return frame


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()

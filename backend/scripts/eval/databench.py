"""DataBench questions for M5 part D (docs/implementation/m5-databench.md).

    pool     downloads the question files of datasets 001-065 at the pinned revision,
             applies the mechanical eligibility rule, and writes the seeded walk order to
             eval/databench/selection.csv with empty decision and reason columns
    walk     applies the walk (one question per dataset, stop at 20 accepted) to the
             screen verdicts in eval/databench/screen.csv and fills decision and reason
    convert  downloads the table of every accepted question, converts it to a csv-v1 CSV
             with snake_case names under DATA_DIR/databench/, and records the column
             mapping, rows, bytes, and SHA-256 in eval/databench/tables.json

Usage (from backend/; needs the optional extra: pip install -e ".[databench]"):
    python scripts/eval/databench.py pool
    python scripts/eval/databench.py convert

Downloaded files are data, never code: they are read only with pandas/pyarrow.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
import sys
import urllib.request
from pathlib import Path

import pandas as pd

from app.analysis.datasets import parse_csv_v1

REPO = "cardiffnlp/databench"
REVISION = "e75d53add267d2f9cfa32efd65ad77f0807adfad"
ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = ROOT / "datasets" / "databench"
LOG_DIR = ROOT / "eval" / "databench"
SELECTION = LOG_DIR / "selection.csv"
SCREEN = LOG_DIR / "screen.csv"  # order, verdict (ok or a rejection reason), note
WANTED = 20
TABLES = LOG_DIR / "tables.json"
SEED = 596
FIRST, LAST = 1, 65
TYPES = ("number", "category")
COLUMN_TYPES = ("number", "category", "boolean")
MAX_BYTES = 100 * 1024 * 1024
FIELDS = [
    "order", "folder", "qa_row", "question", "answer", "type", "columns_used",
    "column_types", "decision", "reason",
]  # fmt: skip


def url(path: str) -> str:
    return f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/{path}"


def download(path: str, target: Path) -> Path:
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url(path), headers={"User-Agent": "traceva-eval"})
        with urllib.request.urlopen(request, timeout=120) as response:
            target.write_bytes(response.read())
    return target


def folders() -> list[str]:
    api = f"https://huggingface.co/api/datasets/{REPO}/tree/{REVISION}/data"
    request = urllib.request.Request(api, headers={"User-Agent": "traceva-eval"})
    with urllib.request.urlopen(request, timeout=60) as response:
        entries = json.load(response)
    names = [e["path"].split("/")[-1] for e in entries if e["type"] == "directory"]
    return sorted(n for n in names if n[:3].isdigit() and FIRST <= int(n[:3]) <= LAST)


def quoted(text: object) -> list[str]:
    # The metadata is a Python-list string, sometimes malformed ("['number[UInt8]'']").
    return re.findall(r"'([^']+)'", text) if isinstance(text, str) else []


def eligible(row: pd.Series) -> bool:
    types = quoted(row["column_types"])
    return (
        isinstance(row["answer"], str)
        and row["answer"] != ""
        and row["type"] in TYPES
        and bool(types)
        and all(t.split("[")[0] in COLUMN_TYPES for t in types)
    )


def pool() -> int:
    if SELECTION.exists() and any(r["decision"] for r in read_selection()):
        sys.exit(f"{SELECTION} already has screening decisions; not overwriting it")
    rows = []
    for folder in folders():
        qa = pd.read_parquet(
            download(f"data/{folder}/qa.parquet", DATA_DIR / "qa" / f"{folder}.parquet")
        )
        for i, (_, question) in enumerate(qa.iterrows()):
            if eligible(question):
                rows.append(
                    {"folder": folder, "qa_row": i, **{k: question[k] for k in FIELDS[3:8]}}
                )
    rows.sort(key=lambda r: (r["folder"], r["qa_row"]))
    random.Random(SEED).shuffle(rows)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with SELECTION.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        for order, entry in enumerate(rows, 1):
            writer.writerow({**entry, "order": order, "decision": "", "reason": ""})
    print(
        f"wrote {SELECTION}: {len(rows)} eligible questions "
        f"from {len({r['folder'] for r in rows})} datasets"
    )
    return 0


def read_selection() -> list[dict[str, str]]:
    with SELECTION.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def walk() -> int:
    rows = read_selection()
    with SCREEN.open(encoding="utf-8", newline="") as handle:
        screen = {r["order"]: r for r in csv.DictReader(handle)}
    taken: set[str] = set()
    for row in rows:
        row["decision"] = row["reason"] = ""
        if len(taken) == WANTED:
            continue
        if row["folder"] in taken:
            row["decision"], row["reason"] = "skip", "dataset already has an accepted question"
            continue
        verdict = screen.get(row["order"])
        if verdict is None:
            sys.exit(f"order {row['order']} is not screened yet: extend {SCREEN.name}")
        if verdict["verdict"] == "ok":
            row["decision"], row["reason"] = "accept", verdict["note"]
            taken.add(row["folder"])
        else:
            row["decision"], row["reason"] = "reject", f"{verdict['verdict']}: {verdict['note']}"
    with SELECTION.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    last = max(int(r["order"]) for r in rows if r["decision"])
    print(f"accepted {len(taken)} questions; walked orders 1-{last}")
    return 0


def snake(names: list[str]) -> dict[str, str]:
    """Original column name -> unique csv-v1 name (rule in the protocol doc)."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for name in names:
        base = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or "column"
        if base[0].isdigit():
            base = f"c_{base}"
        base = base[:63]
        new, k = base, 2
        while new in used:
            suffix = f"_{k}"
            new, k = base[: 63 - len(suffix)] + suffix, k + 1
        used.add(new)
        out[str(name)] = new
    return out


def dataset_name(folder: str) -> str:
    number, _, label = folder.partition("_")
    return f"{re.sub(r'[^a-z0-9]+', '_', label.lower()).strip('_')}_{number}"


def cell(value: object) -> object:
    """Lists and arrays become their text; everything else is written as is."""
    if isinstance(value, list | tuple | dict) or hasattr(value, "tolist"):
        return json.dumps(value.tolist() if hasattr(value, "tolist") else value, default=str)
    return value


def convert() -> int:
    accepted = sorted({r["folder"] for r in read_selection() if r["decision"] == "accept"})
    if not accepted:
        sys.exit("no accepted questions in selection.csv")
    tables: dict[str, dict[str, object]] = {}
    for folder in accepted:
        frame = pd.read_parquet(
            download(f"data/{folder}/all.parquet", DATA_DIR / "raw" / f"{folder}.parquet")
        )
        mapping = snake(list(frame.columns))
        frame = frame.rename(columns=mapping)
        for column in frame.columns:
            if frame[column].dtype == object:
                frame[column] = frame[column].map(cell)
        name = dataset_name(folder)
        target = DATA_DIR / f"{name}.csv"
        # Missing is the empty field (csv-v1); "\n" line ends so the hash is platform-free.
        # Every text field is quoted: pandas leaves a bare "\r" unquoted, which the csv
        # module then reads as a line break.
        frame.to_csv(
            target, index=False, na_rep="", lineterminator="\n", encoding="utf-8",
            quoting=csv.QUOTE_NONNUMERIC,
        )  # fmt: skip
        # csv-v1 reads an empty field as missing, so an empty string counts as missing here.
        expected = frame.replace("", pd.NA).isna().sum()
        parsed = parse_csv_v1(target)
        if len(parsed) != len(frame) or not parsed.isna().sum().equals(expected):
            sys.exit(f"{folder}: the converted CSV lost rows or changed missing values")
        data = target.read_bytes()
        tables[folder] = {
            "dataset": name,
            "file": f"databench/{name}.csv",
            "rows": len(frame),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "too_large": len(data) > MAX_BYTES,
            "columns": mapping,
        }
        print(f"{folder} -> {target.name}: {len(frame)} rows, {len(data):,} bytes")
    TABLES.write_text(json.dumps(tables, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {TABLES}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["pool", "walk", "convert"])
    args = parser.parse_args()
    return {"pool": pool, "walk": walk, "convert": convert}[args.command]()


if __name__ == "__main__":
    sys.exit(main())

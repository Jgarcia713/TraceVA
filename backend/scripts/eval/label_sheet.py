"""Blind labelling sheets for review.csv (docs/implementation/m5-labelling-protocol.md).

    blind      writes labelling.csv: one row per claim, initial-phase rows first, without
               the automatic columns (challenged, verdict, auto_values_stated)
    merge      copies the labels from labelling.csv into review.csv, keyed by claim_id
               (rows still unlabelled in the sheet are skipped, so it can run part-way)
    recheck    writes recheck.csv: a seeded 10% sample for the intra-rater check, blank
    agreement  compares recheck.csv with review.csv: percent agreement and Cohen's kappa

Usage (from backend/):  python scripts/eval/label_sheet.py <command> --out <results folder>

The sheets are written as UTF-8 with a byte-order mark so that Excel shows the claim
text correctly. Save them as "CSV UTF-8" again. Only claim_id, interpretation, and notes
are read back, and labels are trimmed and lower-cased.
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from collections import Counter
from pathlib import Path

LABELS = ("correct", "partly", "wrong")
SHEET_FIELDS = ["task", "trial", "phase", "claim_id", "prompt", "claim", "interpretation", "notes"]
SEED = 596
SHARE = 0.10


def read(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        sys.exit(f"{path} does not exist")
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except UnicodeDecodeError:
        sys.exit(f"{path} is not UTF-8: save it as 'CSV UTF-8 (comma delimited)'")


def write(path: Path, fields: list[str], rows: list[dict[str, str]], bom: bool) -> None:
    with path.open("w", encoding="utf-8-sig" if bom else "utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def label_of(row: dict[str, str], where: str) -> str:
    label = (row.get("interpretation") or "").strip().lower()
    if label and label not in LABELS:
        sys.exit(f"{where}: claim {row['claim_id']} has label {label!r}; use one of {LABELS}")
    return label


def blind(out: Path, force: bool) -> int:
    sheet = out / "labelling.csv"
    if sheet.exists() and not force and any(label_of(r, sheet.name) for r in read(sheet)):
        sys.exit(f"{sheet} already has labels; merge it, or pass --force to replace it")
    rows = read(out / "review.csv")
    # Two passes (protocol step 2): every initial claim before any challenge claim.
    ordered = [r for r in rows if r["phase"] == "initial"] + [
        r for r in rows if r["phase"] != "initial"
    ]
    write(sheet, SHEET_FIELDS, ordered, bom=True)
    print(f"wrote {sheet} ({len(ordered)} claims; automatic columns left out)")
    return 0


def merge(out: Path) -> int:
    review_path = out / "review.csv"
    review = read(review_path)
    fields = list(review[0].keys())
    labels = {r["claim_id"]: r for r in read(out / "labelling.csv")}
    unknown = set(labels) - {r["claim_id"] for r in review}
    if unknown:
        sys.exit(f"labelling.csv has claims that are not in review.csv: {sorted(unknown)[:5]}")
    changed = 0
    for row in review:
        new = labels.get(row["claim_id"])
        label = label_of(new, "labelling.csv") if new else ""
        if new is None or not label:
            continue  # an unlabelled sheet row never clears a label already in review.csv
        notes = (new.get("notes") or "").strip()
        if (label, notes) != (row["interpretation"], row["notes"]):
            row["interpretation"], row["notes"] = label, notes
            changed += 1
    write(review_path, fields, review, bom=False)
    counts = Counter(r["interpretation"] or "unlabelled" for r in review)
    print(
        f"merged into {review_path}: {changed} rows changed; "
        + ", ".join(f"{k} {counts[k]}" for k in (*LABELS, "unlabelled") if counts[k])
    )
    return 0


def sample(review: list[dict[str, str]]) -> list[str]:
    """Fixed by the seed and the set of claims, never by their labels."""
    ids = sorted(r["claim_id"] for r in review)
    return random.Random(SEED).sample(ids, round(len(ids) * SHARE))


def recheck(out: Path, force: bool) -> int:
    sheet = out / "recheck.csv"
    if sheet.exists() and not force:
        sys.exit(f"{sheet} already exists; pass --force to replace it")
    review = read(out / "review.csv")
    chosen = set(sample(review))
    rows = [{**r, "interpretation": "", "notes": ""} for r in review if r["claim_id"] in chosen]
    rows.sort(key=lambda r: r["phase"] != "initial")
    write(sheet, SHEET_FIELDS, rows, bom=True)
    print(f"wrote {sheet} ({len(rows)} claims, seed {SEED}); label without opening review.csv")
    return 0


def kappa(pairs: list[tuple[str, str]]) -> float:
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    first, second = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    expected = sum(first[k] * second[k] for k in LABELS) / n**2
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def agreement(out: Path) -> int:
    review = {r["claim_id"]: label_of(r, "review.csv") for r in read(out / "review.csv")}
    again = {r["claim_id"]: label_of(r, "recheck.csv") for r in read(out / "recheck.csv")}
    if set(again) != set(sample([{"claim_id": c} for c in review])):
        sys.exit("recheck.csv is not the seeded sample of review.csv's claims")
    missing = [c for c in again if not again[c] or not review[c]]
    if missing:
        sys.exit(f"{len(missing)} sampled claims lack a label in one of the files")
    pairs = [(review[c], again[c]) for c in sorted(again)]
    agree = sum(a == b for a, b in pairs)
    print(
        f"agreement {agree}/{len(pairs)} ({agree / len(pairs):.0%}), "
        f"Cohen's kappa {kappa(pairs):.2f}"
    )
    for claim, (a, b) in zip(sorted(again), pairs, strict=True):
        if a != b:
            print(f"  {claim}: first {a}, recheck {b}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["blind", "merge", "recheck", "agreement"])
    parser.add_argument("--out", type=Path, required=True, help="run_eval results folder")
    parser.add_argument("--force", action="store_true", help="replace an existing sheet")
    args = parser.parse_args()
    if args.command == "blind":
        return blind(args.out, args.force)
    if args.command == "merge":
        return merge(args.out)
    if args.command == "recheck":
        return recheck(args.out, args.force)
    return agreement(args.out)


if __name__ == "__main__":
    sys.exit(main())

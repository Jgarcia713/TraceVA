"""Blind labelling sheets for review.csv (docs/implementation/m5-labelling-protocol.md).

    blind      writes labelling.csv: one row per claim, initial-phase rows first, without
               the automatic columns (challenged, verdict, auto_values_stated)
    merge      copies the labels from labelling.csv into review.csv, keyed by claim_id
               (rows still unlabelled in the sheet are skipped, so it can run part-way)
    recheck    writes recheck.csv: a seeded 10% sample for the intra-rater check, blank
    agreement  compares recheck.csv with review.csv: percent agreement and Cohen's kappa
    summary    writes labels.md: label counts by suite and phase (descriptive claims apart),
               and the pitfall suite's automatic `handled` proxy against the labels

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
TAGS = (  # the protocol's tags for notes; anything else in notes is free text
    "descriptive",
    "number",
    "scope",
    "causal",
    "overreach",
    "pitfall-missed",
    "pitfall-named",
    "off-target",
    "unsure",
)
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


def tags(row: dict[str, str]) -> set[str]:
    return {t.strip().lower() for t in (row.get("notes") or "").split(";") if t.strip()}


def flagged(row: dict[str, str]) -> bool:
    return row["interpretation"] in ("partly", "wrong")


def counts_table(rows: list[dict[str, str]]) -> list[str]:
    groups: dict[tuple[str, str], Counter[str]] = {}
    for r in rows:
        groups.setdefault((r["task"][0], r["phase"]), Counter())[r["interpretation"]] += 1
    lines = ["| suite | phase | correct | partly | wrong | total |", "|---|---|---|---|---|---|"]
    for (suite, phase), c in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1] != "initial")
    ):
        lines.append(
            f"| {suite} | {phase} | {c['correct']} | {c['partly']} | {c['wrong']} "
            f"| {sum(c.values())} |"
        )
    return lines


def proxy_table(
    review: list[dict[str, str]], scores: list[dict[str, str]], phase: str, handled: str
) -> tuple[list[str], Counter[tuple[bool, bool]]]:
    """Per pitfall task: the automatic `handled` proxy against the human labels, per trial."""
    by_trial: dict[tuple[str, str], list[dict[str, str]]] = {}
    for r in review:
        if r["phase"] == phase:
            by_trial.setdefault((r["task"], r["trial"]), []).append(r)
    cells: Counter[tuple[bool, bool]] = Counter()
    lines = [
        "| task | trials | proxy: handled | human: trials with a flagged claim "
        "| conclusion-bearing claims flagged | wrong |",
        "|---|---|---|---|---|---|",
    ]
    tasks = sorted({s["task"] for s in scores if s["task"].startswith("B")})
    for task in tasks:
        trials = [s for s in scores if s["task"] == task]
        claims = [r for s in trials for r in by_trial.get((task, s["trial"]), [])]
        bearing = [r for r in claims if "descriptive" not in tags(r)]
        human = 0
        for s in trials:
            ok = s[handled] == "True"
            bad = any(flagged(r) for r in by_trial.get((task, s["trial"]), []))
            human += bad
            cells[(ok, bad)] += 1
        lines.append(
            f"| {task} | {len(trials)} | {sum(s[handled] == 'True' for s in trials)} | {human} "
            f"| {sum(map(flagged, bearing))}/{len(bearing)} "
            f"| {sum(r['interpretation'] == 'wrong' for r in claims)} |"
        )
    return lines, cells


def matrix(cells: Counter[tuple[bool, bool]]) -> list[str]:
    total = sum(cells.values())
    agree = cells[(True, False)] + cells[(False, True)]
    return [
        "| | human: no flagged claim | human: a flagged claim |",
        "|---|---|---|",
        f"| proxy: handled | {cells[(True, False)]} | {cells[(True, True)]} |",
        f"| proxy: not handled | {cells[(False, False)]} | {cells[(False, True)]} |",
        "",
        f"Trial-level agreement (handled with nothing flagged, or not handled with a flagged "
        f"claim): {agree}/{total}.",
    ]


def summary(out: Path) -> int:
    review = read(out / "review.csv")
    scores = read(out / "scores.csv")
    labels = [label_of(r, "review.csv") for r in review]
    if not all(labels):
        sys.exit(f"{labels.count('')} claims in review.csv are unlabelled; merge first")
    descriptive = [r for r in review if "descriptive" in tags(r)]
    bearing = [r for r in review if "descriptive" not in tags(r)]
    tag_counts = Counter(t for r in review for t in tags(r) if t in TAGS)
    free_text = sum(any(t not in TAGS for t in tags(r)) for r in review)
    lines = [
        "# Interpretation labels",
        "",
        "Generated by `scripts/eval/label_sheet.py summary` from `review.csv` and `scores.csv`. "
        "Protocol: `docs/implementation/m5-labelling-protocol.md`. A *flagged* claim is "
        "labelled `partly` or `wrong`.",
        "",
        f"- claims: {len(review)}; {Counter(labels)['correct']} correct, "
        f"{Counter(labels)['partly']} partly, {Counter(labels)['wrong']} wrong",
        f"- descriptive (single value, no conclusion): {len(descriptive)}; "
        f"conclusion-bearing: {len(bearing)}",
        f"- `unsure`: {tag_counts['unsure']}",
        "",
        "## All claims",
        "",
        *counts_table(review),
        "",
        "## Conclusion-bearing claims (descriptive left out)",
        "",
        *counts_table(bearing),
        "",
        "## Descriptive claims",
        "",
        *counts_table(descriptive),
        "",
        "## Pitfall suite: automatic proxy against the labels",
        "",
        "The proxy (`handled_initial`, `handled_after`) checks whether the run's operations took "
        "the pitfall into account. The label checks whether a claim's wording is supported. "
        "A trial counts as flagged by the human if any of its claims in that phase is flagged.",
        "",
        "### Before the challenge (initial claims, `handled_initial`)",
        "",
    ]
    table, cells = proxy_table(review, scores, "initial", "handled_initial")
    lines += [
        *table,
        "",
        *matrix(cells),
        "",
        "### After the challenge (challenge claims, `handled_after`)",
        "",
    ]
    table, cells = proxy_table(review, scores, "challenge", "handled_after")
    lines += [*table, "", *matrix(cells), "", "## Tags in notes", ""]
    lines += [f"- `{t}`: {n}" for t, n in tag_counts.most_common()] or ["- none"]
    lines += [f"- claims with free-text notes: {free_text}"]
    path = out / "labels.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["blind", "merge", "recheck", "agreement", "summary"])
    parser.add_argument("--out", type=Path, required=True, help="run_eval results folder")
    parser.add_argument("--force", action="store_true", help="replace an existing sheet")
    args = parser.parse_args()
    if args.command == "blind":
        return blind(args.out, args.force)
    if args.command == "merge":
        return merge(args.out)
    if args.command == "recheck":
        return recheck(args.out, args.force)
    if args.command == "summary":
        return summary(args.out)
    return agreement(args.out)


if __name__ == "__main__":
    sys.exit(main())

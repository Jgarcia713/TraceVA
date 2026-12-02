"""Generate the synthetic evaluation datasets (M5, part B: analytical pitfalls).

Each dataset plants one known pitfall, and the CSVs are committed with their hashes
pinned in `app/analysis/registry.py`. Re-running this script is only needed to change a
dataset. Numpy's random streams may differ across versions, so a regenerated file can
hash differently; if it does, update the pins and the README deliberately.

Usage (from backend/):  python scripts/eval/make_synthetic.py [--out ../datasets/synthetic]
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 596


def admissions(rng: np.random.Generator) -> pd.DataFrame:
    """Simpson's paradox: women are admitted at a higher rate in every department, yet
    at a lower rate overall, because they mostly apply to the selective departments.
    Counts are exact (no sampling noise): (department, sex, applicants, admitted)."""
    cells = [
        ("A", "male", 800, 496),  # 62%
        ("A", "female", 100, 70),  # 70%
        ("B", "male", 500, 300),  # 60%
        ("B", "female", 50, 34),  # 68%
        ("C", "male", 300, 90),  # 30%
        ("C", "female", 600, 204),  # 34%
        ("D", "male", 200, 20),  # 10%
        ("D", "female", 700, 84),  # 12%
    ]
    rows = [
        (dept, sex, "yes" if i < admitted else "no")
        for dept, sex, n, admitted in cells
        for i in range(n)
    ]
    frame = pd.DataFrame(rows, columns=["department", "sex", "admitted"])
    return frame.iloc[rng.permutation(len(frame))].reset_index(drop=True)


def salaries(rng: np.random.Generator) -> pd.DataFrame:
    """Outliers: team beta has a higher mean salary only because of five executive
    salaries; its median is lower than alpha's. Experience has no outliers (a control:
    mean and median agree on which team has more)."""
    alpha = rng.normal(70_000, 8_000, 200)
    beta = np.concatenate(
        [rng.normal(65_000, 8_000, 200), [600_000, 650_000, 720_000, 810_000, 900_000]]
    )
    exp_alpha = np.clip(rng.normal(8, 2.5, 200), 0, None)
    exp_beta = np.clip(rng.normal(6, 2.5, 205), 0, None)
    frame = pd.DataFrame(
        {
            "team": ["alpha"] * 200 + ["beta"] * 205,
            "salary": np.round(np.concatenate([alpha, beta])).astype(int),
            "years_experience": np.round(np.concatenate([exp_alpha, exp_beta])).astype(int),
        }
    )
    return frame.iloc[rng.permutation(len(frame))].reset_index(drop=True)


def wait_times(rng: np.random.Generator) -> pd.DataFrame:
    """Skew: right-skewed (log-normal) waits, so the mean is far above the median."""
    north = rng.lognormal(3.2, 0.9, 1500)
    south = rng.lognormal(3.0, 0.8, 1500)
    return pd.DataFrame(
        {
            "clinic": ["north"] * 1500 + ["south"] * 1500,
            "wait_minutes": np.round(np.concatenate([north, south]), 1),
        }
    ).sample(frac=1, random_state=SEED, ignore_index=True)


def survey(rng: np.random.Generator) -> pd.DataFrame:
    """Missingness: customers who did not renew mostly skipped the satisfaction
    question, so the average over respondents overstates satisfaction."""
    n = 2000
    renewed = rng.random(n) < 0.7
    score = np.where(renewed, rng.normal(7.5, 1.2, n), rng.normal(4.0, 1.5, n))
    score = np.clip(np.round(score), 1, 10).astype(int)
    skipped = rng.random(n) < np.where(renewed, 0.15, 0.6)
    return pd.DataFrame(
        {
            "region": rng.choice(["east", "west"], n),
            "renewed": np.where(renewed, "yes", "no"),
            "satisfaction": pd.array(np.where(skipped, None, score), dtype="Int64"),
        }
    )


def coffee(rng: np.random.Generator) -> pd.DataFrame:
    """Confounding: older people drink more coffee and have higher risk scores; risk
    depends on age only, so within an age group coffee makes no difference."""
    n = 3000
    band = rng.choice(3, n, p=[0.4, 0.35, 0.25])
    lows, highs = np.array([25, 40, 60]), np.array([40, 60, 80])
    age = rng.integers(lows[band], highs[band])
    drinks = rng.random(n) < np.array([0.3, 0.55, 0.8])[band]
    risk = 0.8 * age + rng.normal(0, 6, n)
    return pd.DataFrame(
        {
            "age": age,
            "age_group": np.array(["under_40", "40_to_59", "60_plus"])[band],
            "coffee": np.where(drinks, "yes", "no"),
            "risk_score": np.round(risk, 1),
        }
    )


GENERATORS = {
    "admissions": admissions,
    "salaries": salaries,
    "wait_times": wait_times,
    "survey": survey,
    "coffee": coffee,
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_out = Path(__file__).resolve().parents[3] / "datasets" / "synthetic"
    parser.add_argument("--out", type=Path, default=default_out)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for index, (name, make) in enumerate(GENERATORS.items()):
        frame = make(np.random.default_rng([SEED, index]))  # one stream per dataset
        path = args.out / f"{name}.csv"
        # Explicit "\n": the pinned hash must not depend on the OS line separator.
        frame.to_csv(path, index=False, lineterminator="\n", na_rep="")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"{name}: {len(frame)} rows  sha256={digest}  {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()

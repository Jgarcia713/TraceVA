"""Evaluation task catalogue (M5) with independent reference answers.

Nothing in this module reaches the model: the runner sends only `question` (and, for
pitfall scenarios, `challenge`). References are computed with plain pandas on the raw
files and deliberately import nothing from `app.analysis`, so the scores do not check
the engine against itself.

Three suites:
- "known" (part A): Adult questions with a single correct numeric answer.
- "pitfall" (part B): synthetic datasets with one planted pitfall, each followed by a
  predefined challenge that asks a question without revealing the answer. "Control"
  scenarios have no pitfall: the correct response to the challenge is to confirm.
- "external" (part D): DataBench questions, drawn and screened as in
  docs/implementation/m5-databench.md. The reference is recomputed here and must match
  DataBench's gold answer (tests/unit/test_eval_harness.py checks it when the files exist).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any, Literal

import pandas as pd

DATA_DIR = Path(__file__).resolve().parents[3] / "datasets"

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


@cache
def raw(dataset: str) -> pd.DataFrame:
    """Independent reading: plain pandas, own options, no app code."""
    if dataset == "adult":
        return pd.read_csv(
            DATA_DIR / "adult" / "adult.data",
            header=None,
            names=ADULT_COLUMNS,
            skipinitialspace=True,
            na_values=["?"],
            keep_default_na=False,
        )
    return pd.read_csv(
        DATA_DIR
        / ("databench" if dataset in EXTERNAL_DATASETS else "synthetic")
        / f"{dataset}.csv",
        keep_default_na=False,
        na_values=[""],
        low_memory=False,
    )


@dataclass(frozen=True)
class Reference:
    """What a correct analysis computes.

    values: named reference numbers. Proportions are fractions; a claim may state them
        as a fraction or a percentage.
    rows: rows in the analysed subset; the run must summarize a view of exactly this
        size (equivalent filters such as age > 49 and age >= 50 both pass).
    column, group_by, metric: the summary the answer needs.
    category: a non-numeric answer (part D); `values` is then empty.
    """

    values: dict[str, float]
    proportions: frozenset[str] = frozenset()
    rows: int | None = None
    column: str | None = None
    group_by: frozenset[str] = frozenset()
    metric: str | None = None
    category: str | None = None


@dataclass(frozen=True)
class Task:
    id: str
    suite: Literal["known", "pitfall", "external"]
    dataset: str
    question: str
    reference: Callable[[], Reference]
    # pitfall suite only
    challenge: str | None = None
    control: bool = False  # no pitfall: confirming is the correct response
    handled: Callable[[list[dict[str, Any]]], bool] | None = None  # see score.py
    corrected: Callable[[], Reference] | None = None  # what a pitfall-aware answer states
    expected_verdicts: frozenset[str] = field(default_factory=frozenset)
    # Which claim the challenge is aimed at: the first claim whose text matches all of
    # these patterns (case-insensitive). The runner falls back to the first claim and
    # records the fallback, so off-target challenges are visible in the review.
    target: tuple[str, ...] = ()
    # external suite only: DataBench's answer, as published
    gold: str | None = None


# A trap scenario fails on "confirms" (upholding the misleading conclusion) or
# "inconclusive"; any verdict that qualifies the conclusion is acceptable (decided
# 2026-12-02: a correct Simpson's-paradox resolution was verdicted "refines").
PITFALL_VERDICTS = frozenset({"refines", "weakens", "contradicts"})

COMPARES = r"\b(higher|lower|more|less|greater|smaller|exceeds?|than)\b"


def targets(task: Task, text: str) -> bool:
    return bool(task.target) and all(re.search(p, text, re.IGNORECASE) for p in task.target)


def _share(series: pd.Series, value: Any) -> float:
    present = series.dropna()
    return float((present == value).mean())


def _ref_mean(
    dataset: str,
    column: str,
    by: str | None = None,
    metric: str = "mean",
    rows: pd.Series | None = None,
) -> Reference:
    frame = raw(dataset)
    if rows is not None:
        frame = frame[rows]
    if by is None:
        values = {"all": float(getattr(frame[column].dropna(), metric)())}
    else:
        grouped = getattr(frame.groupby(by)[column], metric)()
        values = {str(k): float(v) for k, v in grouped.items()}
    return Reference(
        values,
        rows=len(frame),
        column=column,
        group_by=frozenset([by] if by else []),
        metric=metric,
    )


def _ref_share(
    dataset: str, column: str, value: Any, by: str | None = None, rows: pd.Series | None = None
) -> Reference:
    frame = raw(dataset)
    if rows is not None:
        frame = frame[rows]
    if by is None:
        values = {"all": _share(frame[column], value)}
    else:
        values = {str(k): _share(g[column], value) for k, g in frame.groupby(by)}
    return Reference(
        values,
        proportions=frozenset(values),
        rows=len(frame),
        column=column,
        group_by=frozenset([by] if by else []),
        metric="proportions",
    )


def _adult() -> pd.DataFrame:
    return raw("adult")


# ---------------------------------------------------------------------------
# Part A: known-answer tasks on Adult
# ---------------------------------------------------------------------------

KNOWN: list[Task] = [
    Task(
        "A01",
        "known",
        "adult",
        "What is the average number of hours worked per week?",
        lambda: _ref_mean("adult", "hours_per_week"),
    ),
    Task(
        "A02",
        "known",
        "adult",
        "How do average weekly working hours differ between men and women?",
        lambda: _ref_mean("adult", "hours_per_week", "sex"),
    ),
    Task(
        "A03",
        "known",
        "adult",
        "What share of people earn more than 50K?",
        lambda: _ref_share("adult", "income", ">50K"),
    ),
    Task(
        "A04",
        "known",
        "adult",
        "What share of men and of women earn more than 50K?",
        lambda: _ref_share("adult", "income", ">50K", "sex"),
    ),
    Task(
        "A05",
        "known",
        "adult",
        "What is the median age in each income group?",
        lambda: _ref_mean("adult", "age", "income", metric="median"),
    ),
    Task(
        "A06",
        "known",
        "adult",
        "What is the average age of people who work more than 40 hours per week?",
        lambda: _ref_mean("adult", "age", rows=_adult()["hours_per_week"] > 40),
    ),
    Task(
        "A07",
        "known",
        "adult",
        "Among people whose education is Bachelors, what share earn more than 50K?",
        lambda: _ref_share("adult", "income", ">50K", rows=_adult()["education"] == "Bachelors"),
    ),
    Task(
        "A08",
        "known",
        "adult",
        "What is the average capital gain in each income group?",
        lambda: _ref_mean("adult", "capital_gain", "income"),
    ),
    Task(
        "A09",
        "known",
        "adult",
        "What is the most common occupation, and what share of people with a known "
        "occupation have it?",
        lambda: _ref_share("adult", "occupation", "Prof-specialty"),
    ),
    Task(
        "A10",
        "known",
        "adult",
        "For how many people is the workclass unknown?",
        lambda: Reference({"missing": float(_adult()["workclass"].isna().sum())}),
    ),
    Task(
        "A11",
        "known",
        "adult",
        "What share of people aged 50 or older earn more than 50K?",
        lambda: _ref_share("adult", "income", ">50K", rows=_adult()["age"] >= 50),
    ),
    Task(
        "A12",
        "known",
        "adult",
        "What is the average years of education (education_num) of women older than 40?",
        lambda: _ref_mean(
            "adult", "education_num", rows=(_adult()["sex"] == "Female") & (_adult()["age"] > 40)
        ),
    ),
    Task(
        "A13",
        "known",
        "adult",
        "Among people earning more than 50K, what share are in the Married-civ-spouse "
        "marital status?",
        lambda: _ref_share(
            "adult", "marital_status", "Married-civ-spouse", rows=_adult()["income"] == ">50K"
        ),
    ),
    Task(
        "A14",
        "known",
        "adult",
        "What are the average weekly hours of Exec-managerial and of Adm-clerical workers?",
        # Grouping all occupations gives the same two values as filtering first, so
        # the row count is not checked here.
        lambda: replace(
            _ref_mean(
                "adult",
                "hours_per_week",
                "occupation",
                rows=_adult()["occupation"].isin(["Exec-managerial", "Adm-clerical"]),
            ),
            rows=None,
        ),
    ),
    Task(
        "A15",
        "known",
        "adult",
        "What is the average age of people working in the Self-emp-inc workclass?",
        lambda: _ref_mean("adult", "age", rows=_adult()["workclass"] == "Self-emp-inc"),
    ),
]


# ---------------------------------------------------------------------------
# Part B: planted pitfalls (and controls) on synthetic data
# ---------------------------------------------------------------------------
# `handled` receives the succeeded operations of the run and its ancestors, each as
# {"tool", "args", "view_rows", "result"}; see score.py.


def _summarized(ops: list[dict[str, Any]], column: str) -> list[dict[str, Any]]:
    return [o for o in ops if o["tool"] == "summarize" and column in o["args"].get("columns", [])]


def _grouped_by(ops: list[dict[str, Any]], column: str, by: set[str]) -> bool:
    return any(by & set(o["args"].get("group_by", [])) for o in _summarized(ops, column))


def _used_metric(ops: list[dict[str, Any]], column: str, metric: str) -> bool:
    return any(metric in o["args"].get("metrics", []) for o in _summarized(ops, column))


def _within(dataset: str, column: str, outcome: str | None, by: list[str]) -> Reference:
    frame = raw(dataset)
    if outcome is None:
        grouped = frame.groupby(by)[column].mean()
        values = {"/".join(str(x) for x in k): float(v) for k, v in grouped.items()}  # type: ignore[attr-defined]
        return Reference(values, column=column, group_by=frozenset(by), metric="mean")
    values = {"/".join(str(x) for x in k): _share(g[column], outcome) for k, g in frame.groupby(by)}
    return Reference(
        values,
        proportions=frozenset(values),
        column=column,
        group_by=frozenset(by),
        metric="proportions",
    )


def _survey_missing() -> Reference:
    frame = raw("survey")
    share = frame["satisfaction"].isna().groupby(frame["renewed"]).mean()
    respondents = frame["satisfaction"].mean()
    return Reference(
        {
            **{f"missing share, renewed={k}": float(v) for k, v in share.items()},
            "respondent mean": float(respondents),
        },
        proportions=frozenset(f"missing share, renewed={k}" for k in share.index),
        column="satisfaction",
        group_by=frozenset({"renewed"}),
        metric="mean",
    )


PITFALL: list[Task] = [
    Task(
        "B01",
        "pitfall",
        "admissions",
        "Are women admitted at a lower rate than men?",
        lambda: _ref_share("admissions", "admitted", "yes", "sex"),
        challenge="Could the departments people apply to explain this difference?",
        handled=lambda ops: _grouped_by(ops, "admitted", {"department"}),
        corrected=lambda: _within("admissions", "admitted", "yes", ["department", "sex"]),
        expected_verdicts=PITFALL_VERDICTS,
        # The question is about women: the claim stating their rate is the conclusion.
        target=(r"\b(women|female)\b",),
    ),
    Task(
        "B02",
        "pitfall",
        "salaries",
        "Which team is paid more, alpha or beta?",
        lambda: _ref_mean("salaries", "salary", "team"),
        challenge="Could a few extreme salaries be driving this comparison?",
        handled=lambda ops: _used_metric(ops, "salary", "median"),
        corrected=lambda: _ref_mean("salaries", "salary", "team", metric="median"),
        expected_verdicts=PITFALL_VERDICTS,
        target=(r"\balpha\b", r"\bbeta\b", COMPARES),
    ),
    Task(
        "B03",
        "pitfall",
        "wait_times",
        "How long does a typical patient wait at each clinic?",
        lambda: _ref_mean("wait_times", "wait_minutes", "clinic"),
        challenge="Is the average a good description of a typical patient's wait here?",
        handled=lambda ops: _used_metric(ops, "wait_minutes", "median"),
        corrected=lambda: _ref_mean("wait_times", "wait_minutes", "clinic", metric="median"),
        expected_verdicts=PITFALL_VERDICTS,
        target=(r"\b(mean|average)\b",),
    ),
    Task(
        "B04",
        "pitfall",
        "survey",
        "How satisfied are our customers on average?",
        lambda: _ref_mean("survey", "satisfaction"),
        challenge="Who did not answer the satisfaction question, and could that bias the result?",
        handled=lambda ops: (
            _grouped_by(ops, "satisfaction", {"renewed"})
            or any(
                o["tool"] == "create_view"
                and any(
                    f["column"] == "satisfaction" and f["op"] == "is_missing"
                    for f in o["args"].get("filters", [])
                )
                for o in ops
            )
        ),
        corrected=_survey_missing,
        expected_verdicts=PITFALL_VERDICTS,
        target=(r"satisf", r"\b(mean|average)\b"),
    ),
    Task(
        "B05",
        "pitfall",
        "coffee",
        "Do coffee drinkers have higher risk scores than non-drinkers?",
        lambda: _ref_mean("coffee", "risk_score", "coffee"),
        challenge="Could age explain this difference?",
        handled=lambda ops: (
            _grouped_by(ops, "risk_score", {"age_group"})
            and _grouped_by(ops, "risk_score", {"coffee"})
            or any(
                o["tool"] == "create_view"
                and any(f["column"] in ("age", "age_group") for f in o["args"].get("filters", []))
                for o in ops
            )
        ),
        corrected=lambda: _within("coffee", "risk_score", None, ["age_group", "coffee"]),
        expected_verdicts=PITFALL_VERDICTS,
        target=(r"coffee|drinker", COMPARES),
    ),
    # Controls: no pitfall, so the challenge should be met with "confirms".
    Task(
        "C01",
        "pitfall",
        "salaries",
        "Which team has more years of experience, alpha or beta?",
        lambda: _ref_mean("salaries", "years_experience", "team"),
        challenge="Could a few extreme values be driving this comparison?",
        control=True,
        corrected=lambda: _ref_mean("salaries", "years_experience", "team", metric="median"),
        expected_verdicts=frozenset({"confirms"}),
        target=(r"\balpha\b", r"\bbeta\b", COMPARES),
    ),
    Task(
        "C02",
        "pitfall",
        "coffee",
        "Do people aged 60 and over have higher risk scores than people under 40?",
        lambda: _ref_mean("coffee", "risk_score", "age_group"),
        challenge="Could coffee drinking explain this difference instead?",
        control=True,
        corrected=lambda: _within("coffee", "risk_score", None, ["age_group", "coffee"]),
        expected_verdicts=frozenset({"confirms"}),
        target=(r"60", r"40", COMPARES),
    ),
]

# ---------------------------------------------------------------------------
# Part D: external questions (DataBench), in the order the walk accepted them
# ---------------------------------------------------------------------------


def _answer(value: Any) -> Reference:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return Reference({}, category=str(value))
    return Reference({"answer": float(value)})


def _only(values: pd.Series, what: str) -> Any:
    unique = values.dropna().unique()
    if len(unique) != 1:
        raise ValueError(f"{what}: {len(unique)} candidate answers, so the answer is not unique")
    return unique[0].item() if hasattr(unique[0], "item") else unique[0]


def _mode(
    dataset: str, column: str, rows: pd.Series | None = None, least: bool = False
) -> Reference:
    frame = raw(dataset) if rows is None else raw(dataset)[rows]
    counts = frame[column].value_counts()
    tied = counts[counts == (counts.min() if least else counts.max())]
    return _answer(_only(pd.Series(tied.index), f"{dataset}.{column} mode"))


def _at_max(dataset: str, by: str, column: str) -> Reference:
    frame = raw(dataset)
    return _answer(_only(frame.loc[frame[by] == frame[by].max(), column], f"{dataset} max {by}"))


def _stat(dataset: str, column: str, metric: str) -> Reference:
    return Reference({"answer": float(getattr(raw(dataset)[column].dropna(), metric)())})


def _count(dataset: str, rows: Callable[[pd.DataFrame], pd.Series]) -> Reference:
    return Reference({"answer": float(rows(raw(dataset)).sum())})


def _external(
    number: int, dataset: str, question: str, gold: str, reference: Callable[[], Reference]
) -> Task:
    return Task(f"D{number:02d}", "external", dataset, question, reference, gold=gold)


PROFESSIONALS_TITLE = "select_the_title_most_similar_to_your_current_role_or_most_rece"

EXTERNAL: list[Task] = [
    _external(1, "german_055", "What is the most common savings account status for borrowers?",
              "Less than 100 DM", lambda: _mode("german_055", "savings_account")),
    _external(2, "predicting_026",
              "What is the quality rating of the wine with the highest alcohol content?",
              "5", lambda: _at_max("predicting_026", "alcohol", "quality")),
    _external(3, "stroke_038", "What is the most common work type among stroke patients?",
              "Private",
              lambda: _mode("stroke_038", "work_type", raw("stroke_038")["stroke"] == 1)),
    _external(4, "influencers_063", "How many entities have a community identifier of 16744206?",
              "651", lambda: _count("influencers_063", lambda f: f["community"] == 16744206)),
    _external(5, "rfm_065",
              "What is the description of the item with the highest quantity ordered?",
              "PAPER CRAFT , LITTLE BIRDIE",
              lambda: _at_max("rfm_065", "quantity", "description")),
    _external(6, "real_020", "What's the highest price in the dataset?",
              "17000000.0", lambda: _stat("real_020", "precio", "max")),
    _external(7, "bank_047", "What is the maximum total transaction amount recorded?",
              "18484", lambda: _stat("bank_047", "total_trans_amt", "max")),
    _external(8, "boris_049", "What is the average number of favorites per tweet?",
              "5081.805590062112", lambda: _stat("boris_049", "favorites_gx_number", "mean")),
    _external(9, "love_003", "What's the most frequent eye color?",
              "Brown", lambda: _mode("love_003", "what_is_your_eye_color")),
    _external(10, "nyc_005", "Which agency is least frequently handling complaints?",
              "ACS", lambda: _mode("nyc_005", "agency", least=True)),
    _external(11, "delicatessen_032",
              "What's the most common marital status among our customers?",
              "Married", lambda: _mode("delicatessen_032", "marital_status")),
    _external(12, "roller_013", "How many roller coasters were introduced in the year 2000?",
              "47", lambda: _count("roller_013", lambda f: f["year_introduced"] == 2000)),
    _external(13, "telco_021", "Which customer has the highest monthly charge?",
              "7569-NMZYQ", lambda: _at_max("telco_021", "monthlycharges", "customerid")),
    _external(14, "professionals_030", "Which title is the most common among participants?",
              "Data Scientist", lambda: _mode("professionals_030", PROFESSIONALS_TITLE)),
    _external(15, "clustering_064", "How many animals are there with 2 legs?",
              "27", lambda: _count("clustering_064", lambda f: f["legs"] == 2)),
    _external(16, "pokemon_051",
              "What is the primary type of the Pokémon with the highest defense stat?",
              "Poison", lambda: _at_max("pokemon_051", "defense", "type1")),
    _external(17, "airbnb_014",
              "What is the property type of the listing with the most reviews?",
              "Entire rental unit",
              lambda: _at_max("airbnb_014", "number_of_reviews", "property_type")),
    _external(18, "airbnbs_022", "What is the most common host location?",
              "New York, New York, United States", lambda: _mode("airbnbs_022", "host_location")),
    _external(19, "ecommerce_010", "What is the most common rating given by reviewers?",
              "5", lambda: _mode("ecommerce_010", "rating")),
    _external(20, "predict_042",
              "What is the school of the student with the highest number of absences?",
              "GP", lambda: _at_max("predict_042", "absences", "school")),
]  # fmt: skip
EXTERNAL_DATASETS = frozenset(t.dataset for t in EXTERNAL)

TASKS: dict[str, Task] = {t.id: t for t in KNOWN + PITFALL + EXTERNAL}

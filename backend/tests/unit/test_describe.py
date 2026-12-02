"""Node descriptions: concrete, record-derived subtitles (Phase 2 graph rework)."""

from __future__ import annotations

from app.provenance.describe import operation_summary, result_summary


def test_operation_summaries() -> None:
    assert (
        operation_summary(
            "summarize", {"columns": ["hours_per_week"], "metrics": ["mean"], "group_by": ["sex"]}
        )
        == "hours_per_week · mean · by sex"
    )
    assert (
        operation_summary("create_view", {"filters": [{"column": "age", "op": "gt", "value": 40}]})
        == "age > 40"
    )


def _group(key: dict, column: str, **summary: object) -> dict:
    return {"key": key, "n_rows": 10, "columns": {column: {"n": 10, "n_missing": 0, **summary}}}


def test_summarize_results() -> None:
    grouped = {
        "groups": [
            _group({"sex": "Male"}, "h", mean=42.428),
            _group({"sex": "Female"}, "h", mean=36.41),
        ]
    }
    assert result_summary("summarize", grouped) == "mean h: Male 42.43, Female 36.41"
    single = {
        "groups": [
            {
                "key": {},
                "n_rows": 13443,
                "columns": {"h": {"n": 13443, "n_missing": 0, "mean": 41.29}},
            }
        ]
    }
    assert result_summary("summarize", single) == "mean h = 41.29 (n = 13,443)"
    many = {"groups": [_group({"g": i}, "h", mean=float(i)) for i in range(5)]}
    assert result_summary("summarize", many).endswith("(+2 more)")
    shares = {
        "groups": [
            _group(
                {"sex": "Male"},
                "income",
                proportions=[{"value": "<=50K", "count": 7, "proportion": 0.7}],
            ),
            _group(
                {"sex": None},
                "income",
                proportions=[{"value": ">50K", "count": 1, "proportion": 1.0}],
            ),
        ]
    }
    assert result_summary("summarize", shares) == "share income = <=50K: Male 70.0%, missing 0%"


def test_view_and_inspect_results() -> None:
    view = {"row_count": 13443, "base_row_count": 32561, "applied": [{"rows_excluded_missing": 0}]}
    assert result_summary("create_view", view) == "13,443 of 32,561 rows"
    excluded = {**view, "applied": [{"rows_excluded_missing": 583}]}
    assert result_summary("create_view", excluded).endswith("583 excluded as missing")
    inspect = {"row_count": 50, "columns": [{"n_missing": 0}, {"n_missing": 9}]}
    assert (
        result_summary("inspect_dataset", inspect) == "50 rows · 2 columns · 1 with missing values"
    )


def test_review_regressions() -> None:
    from app.analysis.charts import describe_filters
    from app.provenance.describe import _num

    # A share cut by the size cap (other_count > 0) or of an empty group is unknown, not 0%.
    capped = {
        "total_groups": 2,
        "groups": [
            _group(
                {"sex": "Male"}, "c", proportions=[{"value": "a", "count": 7, "proportion": 0.7}]
            ),
            _group(
                {"sex": "Female"},
                "c",
                other_count=3,
                proportions=[{"value": "b", "count": 7, "proportion": 0.7}],
            ),
        ],
    }
    assert result_summary("summarize", capped) == "share c = a: Male 70.0%, Female n/a"
    # "+N more" counts groups cut by the summarize cap too.
    truncated = {"total_groups": 40, "groups": [_group({"g": i}, "h", mean=1.0) for i in range(5)]}
    assert result_summary("summarize", truncated).endswith("(+37 more)")
    assert (_num(0.004), _num(-0.003), _num(0.0), _num(42.4281)) == (
        "0.004",
        "-0.003",
        "0",
        "42.43",
    )
    assert describe_filters([{"column": "w", "op": "in", "value": ["A", "B"]}]) == "w in [A, B]"


def test_measure_is_chosen_across_groups() -> None:
    """The first group may be empty (n = 0); missing values show as n/a, never None."""
    empty = {"key": {"sex": "Male"}, "n_rows": 0, "columns": {"h": {"n": 0, "n_missing": 0}}}
    full = _group({"sex": "Female"}, "h", mean=36.41)
    assert (
        result_summary("summarize", {"groups": [empty, full]}) == "mean h: Male n/a, Female 36.41"
    )
    no_props = {
        "key": {"g": "a"},
        "n_rows": 0,
        "columns": {"c": {"n": 0, "n_missing": 0, "proportions": []}},
    }
    props = _group({"g": "b"}, "c", proportions=[{"value": "x", "count": 3, "proportion": 1.0}])
    assert (
        result_summary("summarize", {"groups": [no_props, props]}) == "share c = x: a n/a, b 100.0%"
    )

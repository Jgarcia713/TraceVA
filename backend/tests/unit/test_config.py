from __future__ import annotations

import pytest

from app.analysis.registry import DATASETS, registrable_datasets
from app.config import Settings
from tests.reference import FIXTURES_DIR


def test_context_guard_can_be_disabled_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_CONTEXT_TOKENS", "none")
    monkeypatch.setenv("LLM_SEED", "none")
    settings = Settings(data_dir=FIXTURES_DIR)
    assert settings.llm_context_tokens is None and settings.llm_seed is None


def test_secret_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-should-not-leak")
    assert "sk-should-not-leak" not in repr(Settings(data_dir=FIXTURES_DIR))


def test_registration_script_excludes_test_fixtures() -> None:
    names = registrable_datasets()
    assert "adult_sample" not in names
    # Adult, the synthetic evaluation sets, and the 20 DataBench tables (part D); the
    # evaluation sets are registered one per eval database.
    databench = [n for n in names if DATASETS[n].relative_path.startswith("databench/")]
    assert len(databench) == 20
    assert sorted(set(names) - set(databench)) == sorted(
        ["adult", "admissions", "coffee", "salaries", "survey", "wait_times"]
    )

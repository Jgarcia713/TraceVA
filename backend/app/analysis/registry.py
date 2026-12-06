"""Code-defined registry of known datasets, and their registration into the database.

The model (and API callers) can only refer to datasets by registered ID; file paths
come exclusively from this module, never from user or model input.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analysis.datasets import (
    ADULT_PARSER_VERSION,
    CSV_PARSER_VERSION,
    Parser,
    column_kind,
    load_frame,
    parse_adult,
    parse_csv_v1,
    resolve_data_path,
)
from app.db.models import DatasetSource, DatasetView

ROOT_NULL_POLICY = "keep"  # root views keep all rows; tools report missingness explicitly


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    relative_path: str  # relative to DATA_DIR
    sha256: str
    parser_version: str
    parser: Parser
    description: str
    test_fixture: bool = False  # lives in tests/fixtures, not DATA_DIR
    evaluation: bool = False  # synthetic evaluation set (M5); registered per eval database


DATASETS: dict[str, DatasetSpec] = {
    spec.name: spec
    for spec in [
        DatasetSpec(
            name="adult",
            relative_path="adult/adult.data",
            sha256="5b00264637dbfec36bdeaab5676b0b309ff9eb788d63554ca0a249491c86603d",
            parser_version=ADULT_PARSER_VERSION,
            parser=parse_adult,
            description="UCI Adult Income, training split (adult.data), 32,561 rows.",
        ),
        DatasetSpec(
            name="adult_sample",
            relative_path="adult_sample.data",
            sha256="7e87fe36d36dd1e4df2d7cca00dd4a9716ee32d3c05d6bc2356fc717fc8a779e",
            parser_version=ADULT_PARSER_VERSION,
            parser=parse_adult,
            description="50-row test fixture from adult.data (lives in tests/fixtures).",
            test_fixture=True,
        ),
        # Synthetic evaluation sets (scripts/eval/make_synthetic.py). Names and columns
        # reach the model, so neither names the planted pitfall. Register each one in its
        # own database: every registered dataset is listed in the model's context.
        DatasetSpec(
            name="admissions",
            relative_path="synthetic/admissions.csv",
            sha256="95a87fdb00632b2b577362f7c7f25008f5065f5a7890205a456ea17c028483ab",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="University applications by department and sex, 3,250 rows (synthetic).",
            evaluation=True,
        ),
        DatasetSpec(
            name="salaries",
            relative_path="synthetic/salaries.csv",
            sha256="102de483c78da3c7c2fe10d160e872669f6cfe97aeeeaaf496f847ad2e4b882b",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="Salaries and experience for two teams, 405 rows (synthetic).",
            evaluation=True,
        ),
        DatasetSpec(
            name="wait_times",
            relative_path="synthetic/wait_times.csv",
            sha256="4bd459cb4a56e787e76be6c8c28df6e7494a86fc2d709142d378a874e054d5d0",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="Clinic wait times in minutes, 3,000 rows (synthetic).",
            evaluation=True,
        ),
        DatasetSpec(
            name="survey",
            relative_path="synthetic/survey.csv",
            sha256="f694c183fe5d5fb53e4daa5b38ecb5cde4cd198e6e3b7bc93b8365b6ca4137ec",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="Customer renewals and satisfaction scores, 2,000 rows (synthetic).",
            evaluation=True,
        ),
        DatasetSpec(
            name="coffee",
            relative_path="synthetic/coffee.csv",
            sha256="4f0d0f55129d2b767de2575e573b3f3050f33e1ce00df91157f8f67e556a8a9b",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="Age, coffee drinking, and a health risk score, 3,000 rows (synthetic).",
            evaluation=True,
        ),
        # DataBench tables (scripts/eval/databench.py; docs/implementation/m5-databench.md).
        # Not committed: the converted files are pinned by hash and fetched by the script.
        DatasetSpec(
            name="german_055",
            relative_path="databench/german_055.csv",
            sha256="d2e9a16733c8e30a5aa50c5b8c666ab55f10814e00bed9cb5f4886fcb323a3c4",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 055_German, 1,000 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="predicting_026",
            relative_path="databench/predicting_026.csv",
            sha256="9dcb14070750f434d61b55b755c9c043ed7839a7ca97e2e1d73c6593d4ee68cc",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 026_Predicting, 1,599 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="stroke_038",
            relative_path="databench/stroke_038.csv",
            sha256="755e47cae60f34fe160f9b2d319ee88fd9cea85a6555e32cced2bc19424394f6",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 038_Stroke, 5,110 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="influencers_063",
            relative_path="databench/influencers_063.csv",
            sha256="dbbb1026e879ab16e0c9694281bfbd7e920dd90b457dc339d48a2582efcad1e8",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 063_Influencers, 1,039 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="rfm_065",
            relative_path="databench/rfm_065.csv",
            sha256="14722c53ef6fd3102f03006109adab7844f89394b9dc33bed2a1a853d7667b00",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 065_RFM, 541,909 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="real_020",
            relative_path="databench/real_020.csv",
            sha256="15b7f39291f2211059462bb61fca04c5a835818966d1e09396f3b0c224650325",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 020_Real, 26,026 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="bank_047",
            relative_path="databench/bank_047.csv",
            sha256="42e1977931fa1716a15616690a6d62ca7b93766d15b002787d043bce1ba11c98",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 047_Bank, 7,088 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="boris_049",
            relative_path="databench/boris_049.csv",
            sha256="ca8b140a091136ca7c8d396aef874f138e0d03b78d12b94099d6d27f4603c440",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 049_Boris, 3,220 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="love_003",
            relative_path="databench/love_003.csv",
            sha256="c40295cad7bbea595b85fdd6fcec1a3801d4b130e652bc0a9163320e7ab5a5b7",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 003_Love, 373 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="nyc_005",
            relative_path="databench/nyc_005.csv",
            sha256="f2a9e95d107ecbc4b13a883eea9fd245017a4121acdb600a2fecfe9e080de1f3",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 005_NYC, 100,000 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="delicatessen_032",
            relative_path="databench/delicatessen_032.csv",
            sha256="788e09dc608c79b73fa9f4a256ea9b9ab01c2a139eed6a18b33fbe0f943c192c",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 032_Delicatessen, 2,240 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="roller_013",
            relative_path="databench/roller_013.csv",
            sha256="b52642e8c719da11134757c763ce0c33ba3363e8fb5aee059cb24e34423af984",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 013_Roller, 1,087 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="telco_021",
            relative_path="databench/telco_021.csv",
            sha256="14945743b48a8aab819283c8cb811207f7699c24646f23c74475ff8a39ae7358",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 021_Telco, 7,043 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="professionals_030",
            relative_path="databench/professionals_030.csv",
            sha256="1851cf3b565b5807228114d3c3942b2ac93486167430d1f232e814cdf331f4f0",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 030_Professionals, 19,169 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="clustering_064",
            relative_path="databench/clustering_064.csv",
            sha256="e31d1d1d5cc295c1389ffb73b02bfe6f538ff0569bbb0e13d9d6dcab43b903f8",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 064_Clustering, 101 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="pokemon_051",
            relative_path="databench/pokemon_051.csv",
            sha256="61e18e84e1de64f189436223e92c2bec3813046420caced33fcf0fec0731b232",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 051_Pokemon, 1,072 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="airbnb_014",
            relative_path="databench/airbnb_014.csv",
            sha256="002792d998c2cc9cf8af0fd084397c564539f4cb68516a5350e0823c0241442d",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 014_Airbnb, 20,776 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="airbnbs_022",
            relative_path="databench/airbnbs_022.csv",
            sha256="e176916d888fb2add6c91a1f363434b0757d856eaa8dfe89aa6467440562f736",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 022_Airbnbs, 37,012 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="ecommerce_010",
            relative_path="databench/ecommerce_010.csv",
            sha256="aa7da81480e15fea7dd251d6ccf20026cb8e0b218681f657520c04fa19655b5c",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 010_ECommerce, 23,486 rows (M5 part D, external).",
            evaluation=True,
        ),
        DatasetSpec(
            name="predict_042",
            relative_path="databench/predict_042.csv",
            sha256="782f2674e4d93f58029de8c789b5b859779cd280a2db34c4c9f5e2d57f80a2b9",
            parser_version=CSV_PARSER_VERSION,
            parser=parse_csv_v1,
            description="DataBench 042_Predict, 395 rows (M5 part D, external).",
            evaluation=True,
        ),
    ]
}


def registrable_datasets() -> list[str]:
    """Datasets expected under DATA_DIR (excludes test fixtures)."""
    return sorted(name for name, spec in DATASETS.items() if not spec.test_fixture)


PARSERS: dict[str, Parser] = {ADULT_PARSER_VERSION: parse_adult, CSV_PARSER_VERSION: parse_csv_v1}


class UnknownDatasetError(KeyError):
    pass


def frame_schema(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return [
        {"name": str(col), "kind": column_kind(frame[col]), "dtype": str(frame[col].dtype)}
        for col in frame.columns
    ]


def register_dataset(
    session: Session, name: str, data_dir: Path, *, spec: DatasetSpec | None = None
) -> DatasetSource:
    """Register a known dataset (idempotent) and create its root view.

    Returns the existing source if (name, sha256, parser_version) is already registered.
    Raises DatasetIntegrityError if the file is missing, escapes DATA_DIR, or its hash
    does not match the pinned value. `spec` overrides the registry lookup (tests only).
    """
    if spec is None:
        if name not in DATASETS:
            raise UnknownDatasetError(name)
        spec = DATASETS[name]

    path = resolve_data_path(data_dir, spec.relative_path)
    existing = session.scalars(
        select(DatasetSource).where(
            DatasetSource.name == spec.name,
            DatasetSource.sha256 == spec.sha256,
            DatasetSource.parser_version == spec.parser_version,
        )
    ).one_or_none()

    frame = load_frame(path, spec.sha256, spec.parser_version, spec.parser)
    if existing is not None:
        return existing

    source = DatasetSource(
        name=spec.name,
        file_path=spec.relative_path,
        sha256=spec.sha256,
        parser_version=spec.parser_version,
        schema_json=frame_schema(frame),
        row_count=len(frame),
    )
    session.add(source)
    session.flush()
    session.add(
        DatasetView(
            source_id=source.id,
            parent_view_id=None,
            canonical_filters_json=[],
            columns_json=[str(c) for c in frame.columns],
            null_policy=ROOT_NULL_POLICY,
            row_count=len(frame),
        )
    )
    session.flush()
    return source


def root_view_id(session: Session, source_id: str) -> str:
    view_id = session.scalars(
        select(DatasetView.id).where(
            DatasetView.source_id == source_id, DatasetView.parent_view_id.is_(None)
        )
    ).one_or_none()
    if view_id is None:
        raise LookupError(f"source {source_id} has no root view")
    return view_id


def load_source_frame(source: DatasetSource, data_dir: Path) -> pd.DataFrame:
    """Load a registered source's frame, re-verifying the stored hash on first load."""
    parser = PARSERS[source.parser_version]
    path = resolve_data_path(data_dir, source.file_path)
    return load_frame(path, source.sha256, source.parser_version, parser)

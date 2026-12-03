# TraceVA backend

FastAPI + SQLite backend for TraceVA. The design brief is `../docs/TRACEVA_BACKEND_CONTEXT.md`; decisions are in `../docs/decisions/`.

## Setup (Windows PowerShell; POSIX equivalents in comments)

```powershell
cd backend
py -3.12 -m venv .venv                 # python3 -m venv .venv
.venv\Scripts\activate                 # source .venv/bin/activate
python -m pip install -e ".[dev]"
# optional: backend/.env with overrides (not tracked); settings and defaults are in app/config.py
alembic upgrade head                   # creates backend/traceva.db
```

## Run

```powershell
uvicorn app.main:create_app --factory --reload
curl http://127.0.0.1:8000/api/v1/health
```

`/health` reports `"status": "degraded"` if the database is unreachable or not migrated to the latest Alembic revision.

## Checks

```powershell
pytest                 # no dataset download or model access required
ruff check .
ruff format --check .
mypy app
```

## Schema changes

Every model change needs a reviewed migration (ADR-002):

```powershell
alembic revision --autogenerate -m "describe change"   # then review/edit the draft
alembic upgrade head
alembic check                                           # fails if models and migrations drift
```

Migrations run with foreign keys off inside one transaction and are rolled back if `PRAGMA foreign_key_check` finds violations. Never backfill provenance values (e.g. `origin`) that were not actually observed.

## Datasets and tools (Milestone 1)

```powershell
python scripts/register_datasets.py adult   # verifies SHA-256, creates source + root view
curl http://127.0.0.1:8000/api/v1/datasets
```

Raw files must be placed under `../datasets/` first (see `../datasets/README.md`). Analytical tools are plain Python functions (`app/analysis/tools.py`) and are not yet exposed over HTTP:

```python
from app.analysis.tools import ToolContext, summarize
from app.schemas.tools import SummarizeInput

out = summarize(
    ctx,
    SummarizeInput(
        view_id=..., columns=["hours_per_week"], group_by=["sex"], metrics=["mean", "median"]
    ),
)
```

## Local model smoke test (requires Ollama)

```powershell
ollama pull qwen3.5:4b-q4_K_M
python scripts/model_smoke.py --model qwen3.5:4b-q4_K_M --mode openai
```

Reports tool-call validity, reasoning leakage, and latency. See `../docs/implementation/pre-m2-model-smoke-test.md` for results and limitations.

## Agent (Milestone 2)

```powershell
ollama create traceva-qwen3.5-4b-8k -f ollama/traceva-qwen3.5-4b-8k.Modelfile   # once
python scripts/ask.py "How do average weekly working hours differ between men and women?"
python scripts/ask.py --show-evidence "Is age related to income?"
```

Each run records its operations, evidence, claims, and model calls in SQLite. Expect 1.5–7 minutes per question on a laptop CPU. Tests use a scripted fake model and need no Ollama.

## HTTP API (Milestone 3)

```powershell
uvicorn app.main:create_app --factory          # single process only (see docs/architecture.md)
curl -X POST http://127.0.0.1:8000/api/v1/conversations
curl -X POST http://127.0.0.1:8000/api/v1/conversations/<conv_id>/messages `
     -H "Content-Type: application/json" -d '{"content": "Mean hours for people over 40?"}'
# -> 202 {"run_id": ..., "links": {"run": ..., "graph": ..., "timeline": ...}}
curl http://127.0.0.1:8000/api/v1/runs/<run_id>          # poll until status != running
curl http://127.0.0.1:8000/api/v1/runs/<run_id>/graph
```

Interactive docs: http://127.0.0.1:8000/docs

## Demo mode and reports

```powershell
..\scripts\start-demo.ps1                      # replay backend + frontend, separate demo.db
python scripts/export_demo.py run_... run_...  # rebuild demo/catalog.json from real runs
python scripts/export_demo.py run_... --db sqlite:///../eval/results/<label>/db/<dataset>.db --append
                                               # add runs or challenges (with their parents)
python scripts/report_runs.py --csv runs.csv   # per-run metrics from the provenance DB
```

`LLM_PROVIDER=replay` replays recorded model responses; tools, evidence, and provenance are computed live. Questions and challenges outside the catalog are rejected (422). Details: `../docs/implementation/demo-prototype.md`.

## Evaluation (Milestone 5)

```powershell
python scripts/eval/run_eval.py --out ../eval/results/<label> --smoke     # scripted model, no API
python scripts/eval/run_eval.py --out ../eval/results/<label> --trials 5 `
    --max-usd 3 --price-in 0.25 --price-cached 0.025 --price-out 2.0  # real model: cap required
python scripts/eval/score.py --out ../eval/results/<label>
python scripts/eval/verify_provenance.py --out ../eval/results/<label>
python scripts/eval/label_sheet.py blind --out ../eval/results/<label>   # manual labels
```

Method and results: `../docs/implementation/m5-evaluation.md`. The hosted-model API key belongs only in `backend/.env` (untracked); it is held as a secret and never logged.

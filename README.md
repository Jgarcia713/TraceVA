# TraceVA

**Explainable agentic visual analytics through interactive analytical provenance.**

TraceVA is a visual analytics system for inspecting, challenging and refining the conclusions of an LLM data-analysis agent. Ask a question about a tabular dataset in natural language. An agent answers by calling a small set of deterministic analysis tools. TraceVA records every tool call, every result and every claim that cites a result, then shows how the answer was produced:

- **Claims cite evidence.** Each claim cites the evidence records it rests on. The backend rejects answers that cite evidence that does not exist or comes from another run. The free-text explanation is shown but marked *not verified*.
- **Charts come from recorded results.** The backend draws each chart from the cited evidence; the model never writes plotting or analysis code.
- **A provenance graph traces every claim back to the data.** Edge styles show who stands behind each link:
  - **solid:** recorded by the backend;
  - **dashed:** proposed by the agent;
  - **dotted:** a caveat, which is never tested.
- **A timeline replays the analysis**, showing the graph as it existed after any event.
- **Any claim can be challenged.** A challenge starts a branch run that must end with an explicit verdict: *confirms*, *refines*, *weakens*, *contradicts* or *inconclusive*. The original run is never modified, and the two runs can be compared side by side.

The agent can only inspect a dataset, create filtered views, and compute descriptive statistics: count, mean, median, standard deviation, min, max and proportions, with up to two group-by columns. This restriction makes every operation replayable and the graph readable, at the cost of analytical coverage.

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI + SQLite backend: agent orchestrator, analysis tools, provenance model, HTTP API, evaluation scripts ([details](backend/README.md)) |
| `frontend/` | React + TypeScript interface: chat, claim inspector, charts, provenance graph ([details](frontend/README.md)) |
| `datasets/` | Synthetic evaluation datasets (committed) and instructions for the Adult and DataBench data, which are not committed ([details](datasets/README.md)) |
| `eval/` | Evaluation results and the DataBench question selection |
| `scripts/start-demo.ps1` | One-command demo with recorded model responses (Windows PowerShell) |
| `docs/` | Architecture, decision records, implementation notes ([map below](#documentation)) |

## Requirements

- Python 3.11 or newer (developed on 3.12)
- Node.js `^20.19.0` or `>=22.12.0`
- For live analysis, one of:
  - [Ollama](https://ollama.com) running a local model;
  - an API key for an OpenAI-compatible hosted model.

  The demo needs no model.

## Quick start: the demo (no model needed)

Demo mode replays **recorded model responses**. Tools, citation checks, evidence, the graph and the charts all run live. It covers 11 recorded questions and 3 recorded challenges, offered as buttons in the interface.

**1. Install the backend:**

```powershell
cd backend
py -3.12 -m venv .venv                 # POSIX: python3 -m venv .venv
.venv\Scripts\activate                 # POSIX: source .venv/bin/activate
python -m pip install -e ".[dev]"
cd ..
```

**2. Install the frontend:**

```powershell
cd frontend
npm install
cd ..
```

**3. Add the Adult dataset.** Download it from the [UCI repository](https://archive.ics.uci.edu/dataset/2/adult) (CC BY 4.0) and place `adult.data` at `datasets/adult/adult.data`. Registration checks its SHA-256 hash; see [`datasets/README.md`](datasets/README.md).

**4. Start the demo** on Windows:

```powershell
.\scripts\start-demo.ps1
```

The script:
1. migrates a separate `backend/demo.db`;
2. registers the Adult, admissions and salaries datasets;
3. starts the backend on port 8000 and the frontend on port 5173;
4. opens http://localhost:5173.

On macOS or Linux, run the same steps by hand in two terminals:

```bash
# terminal 1
cd backend && source .venv/bin/activate
export DATABASE_URL=sqlite:///./demo.db LLM_PROVIDER=replay
alembic upgrade head
python scripts/register_datasets.py adult admissions salaries
uvicorn app.main:create_app --factory --port 8000

# terminal 2
cd frontend && npx vite --port 5173
```

## Using the interface

| Task | How |
|---|---|
| **Ask** | Pick a dataset and type a question; in demo mode, click one of the recorded questions. Progress shows each tool call as it is recorded, including failed calls the agent then repairs. |
| **Read the answer** | The explanation is marked *not verified*. Claims appear as cards. Numbers in the explanation that appear in no evidence are flagged. |
| **Inspect a claim** | Select a claim to see the evidence it cites, the operation and arguments that produced it, a chart with its data table, and its caveats (always *not tested*). |
| **Trace it in the graph** | Selecting a claim or node highlights its lineage back to the dataset. Switch **Compact** off to see every view and evidence node. The **Steps** tab lists the run's tool calls in order. |
| **Go back in time** | Drag the timeline slider to see the graph after any event. |
| **Challenge** | Use **Challenge this claim** (in demo mode, the recorded challenge button) to start a branch run. The branch banner shows the challenge and the agent's verdict; **Compare with original** lists changed methods and results. |
| **Change the layout** | The presets *Overview*, *Results focus* and *Graph focus* fold panels so the graph or the results can use the full width. |

The recorded admissions question and its challenge ("Could the departments people apply to explain this difference?") show a Simpson's-paradox analysis from start to finish.

## Running with a live model

The backend reads its settings from environment variables or from `backend/.env`, which is not tracked by git. All settings and their defaults are in [`backend/app/config.py`](backend/app/config.py).

**Local model with Ollama** (the default settings):

```powershell
cd backend
ollama pull qwen3.5:4b-q4_K_M
ollama create traceva-qwen3.5-4b-8k -f ollama/traceva-qwen3.5-4b-8k.Modelfile
```

Expect 1.5–7 minutes per question on a laptop CPU.

**Hosted OpenAI-compatible model.** These are the settings used in the evaluation; put them in `backend/.env`:

```
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-5-mini
LLM_API_KEY=<your key>
LLM_REASONING_EFFORT=low
LLM_TEMPERATURE=none
LLM_CONTEXT_TOKENS=none
```

The API key is held as a secret and never logged or stored in the database. Prompts sent to the provider include dataset schemas, aggregated tool results (at most 30 rows), and your questions.

**Start the system:**

```powershell
cd backend
alembic upgrade head                              # creates backend/traceva.db
python scripts/register_datasets.py adult         # also: admissions salaries wait_times survey coffee
uvicorn app.main:create_app --factory --port 8000 # single process only
# in another terminal:
cd frontend; npx vite
```

The HTTP API is documented at http://127.0.0.1:8000/docs. `backend/scripts/ask.py` asks a question from the command line.

## Reproducing the evaluation

The evaluation results are committed in `eval/results/`:
- `gpt-5-mini-low/`: Suite A (known answers on Adult) and Suites B and C (planted pitfalls and controls);
- `gpt-5-mini-low-databench/`: a screened 20-question DataBench subset.

Each folder contains:
- the per-trial databases;
- `scores.csv` and `report.md`;
- the integrity report;
- the human labels.

The method is in [`docs/implementation/m5-evaluation.md`](docs/implementation/m5-evaluation.md) and [`m5-databench.md`](docs/implementation/m5-databench.md).

**Re-score and re-verify the committed results.** This needs no model or API key, only the Adult data from step 3 above. The integrity check re-executes every recorded operation on the hash-verified data:

```powershell
cd backend
python scripts/eval/score.py --out ../eval/results/gpt-5-mini-low
python scripts/eval/verify_provenance.py --out ../eval/results/gpt-5-mini-low
```

**Re-run the evaluation** with a hosted model configured as above. A spending cap is required:

```powershell
cd backend
python scripts/eval/run_eval.py --out ../eval/results/<label> --smoke     # scripted model; checks the harness, free
python scripts/eval/run_eval.py --out ../eval/results/<label> --trials 5 --suite known `
    --max-usd 3 --price-in 0.25 --price-cached 0.025 --price-out 2.0
#   repeat with --suite pitfall into the same folder; prices are USD per 1M tokens
python scripts/eval/score.py --out ../eval/results/<label>
python scripts/eval/verify_provenance.py --out ../eval/results/<label>
python scripts/eval/label_sheet.py blind --out ../eval/results/<label>   # sheet for human labelling
```

**External (DataBench) suite.** First fetch and convert the 20 tables, which are not committed, then run with `--suite external` into a separate folder:

```powershell
cd backend
pip install -e ".[databench]"
python scripts/eval/databench.py convert
```

Each results folder pins the model, prompt version, tool schemas and dataset hashes in `manifest.json`. A folder created with a different configuration is refused. Model outputs vary between runs, so a re-run reproduces the method, not the exact numbers. The scoring and integrity checks on the committed results reproduce exactly.

## Tests and checks

```powershell
cd backend
pytest                    # 329 tests; no model or download needed
ruff check . ; mypy app
cd ../frontend
npm run typecheck ; npm run build
```

On a fresh clone, 20 tests fail until the DataBench tables are fetched (see above). A hash-pin test expects those tables. All other tests pass without them.

## Documentation

| Document | Contents |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | Architecture as built: data model, provenance graph, API, limitations |
| [`docs/decisions/`](docs/decisions/) | Architecture decision records: dataset source, migrations, Python environment, agent loop, provenance model, challenge branches |
| [`docs/implementation/`](docs/implementation/) | Notes for each milestone: agent, HTTP API, challenges, graph rework, frontend layout, evaluation |
| [`docs/TRACEVA_BACKEND_CONTEXT.md`](docs/TRACEVA_BACKEND_CONTEXT.md) | Original design brief and research question |

## Data and licenses

- **UCI Adult** (Becker and Kohavi, 1996): CC BY 4.0, not redistributed here.
- **Synthetic datasets** in `datasets/synthetic/`: generated for this project (seed 596).
- **DataBench** tables (`cardiffnlp/databench`): fetched on demand. The dataset card is MIT; the individual tables carry their original licenses.

## Limitations

- **Single-process backend:** runs execute in background threads of one process.
- **Unverified citations:** citation checks establish that cited evidence exists and is in scope, not that it supports the claim.
- **No frontend tests:** the frontend has no automated tests.
- **Small graphs only:** the graph was designed for analyses of roughly 15–30 nodes.

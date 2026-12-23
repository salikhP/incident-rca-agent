# RCA Bench: an AI agent for incident root cause analysis

This project measures whether an AI agent with tools can find the **root cause of a failure in a microservice system** (which service failed and how) more accurately than simple methods, and what that costs.

A small system of 4 services is broken with controlled faults, its logs and metrics are recorded, and several diagnosis methods try to work out what happened. The correct answer is known in advance, so quality can be measured objectively.

## How it works

```
 1. Testbed (Docker)          4 Go services + PostgreSQL
        │  load + fault injector
        ▼
 2. Collector (Go)            logs and metrics -> JSONL
        │
        ▼
 3. Converter                 JSONL -> Parquet + DuckDB
        │                     (ground truth is stored separately, hidden from methods)
        ▼
 4. Diagnosis methods         Random · Rules · LLM without tools · BARO · AI agent
        │  all answer in one JSON format
        ▼
 5. Evaluation                comparison with ground truth -> tables and charts
```

### The system under test

| Service | Port | Calls | Own DB |
|---|---|---|---|
| gateway | 8080 | orders, inventory | no |
| orders | 8081 | inventory, payments | yes |
| inventory | 8082 | — | yes |
| payments | 8083 | — | yes |

A fault in a downstream service (for example, inventory) also causes errors in its callers (orders, gateway). The main difficulty is to avoid blaming a "victim" instead of the actual culprit.

### Fault types

| Fault | Effect |
|---|---|
| `high_latency` | the service responds slowly |
| `error_rate` | the service returns 500/503 on part of the requests |
| `db_slow` | slow database queries |
| `db_pool_exhaustion` | all database connections are busy |
| `cpu_hog` | the service loads the CPU |
| `memory_leak` | the service memory grows |
| `crash` | the process is killed (`docker kill`) |

### Experiment plan

170 experiments: 30 for tuning, 100 single faults and 40 cascades. Each takes 105 s: 30 s of normal operation, 60 s of fault and 15 s of recovery. The pilot with 14 experiments passed (`experiments/scenarios/pilot.yaml`).

## Components

| Component | Folder | Owner | Details |
|---|---|---|---|
| Testbed: services, PostgreSQL, logs, Fault API | `testbed/` | Alizhan | [testbed/README.md](testbed/README.md) |
| Experiment runner: load, fault injector, 170 scenarios, ground truth | `experiments/` | Salikh | [experiments/README.md](experiments/README.md), [MULTISTAND.md](experiments/MULTISTAND.md) |
| Collector, telemetry format, Parquet/DuckDB, dataset | `telemetry/` | Daulet | [telemetry/README.md](telemetry/README.md), [SCHEMA.md](telemetry/SCHEMA.md) |
| AI agent | `agent/` | Fazil | this file, section "AI agent" |
| Baselines, evaluation runner, metrics, charts | `part5_eval/` | Madi | [part5_eval/README_Part5.md](part5_eval/README_Part5.md) |

## Quick start (no Docker, mock data)

The mock data is 7 synthetic incidents, one per fault type. It only verifies that the pipeline works; its numbers **do not go on slides**.

Python 3.10+ is required (tested on 3.12).

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux/macOS:  source .venv/bin/activate
pip install -r telemetry/requirements.txt -r part5_eval/requirements.txt -r agent/requirements.txt

# 1. Mock data and the database for methods
cd telemetry
python tools/mock_data.py --out data
python -m rca_telemetry.convert --data data
cd ..

# 2. Agent without network access (pipeline check, no API key needed)
cd agent
python -m rca_agent.cli --profile dry --all
cd ..

# 3. Evaluation of all methods
cd part5_eval
python -m rca_eval.runner --config config.yaml
```

> **Windows and non-ASCII paths.** If the project path contains non-ASCII characters, run `set PYTHONUTF8=1` first (PowerShell: `$env:PYTHONUTF8=1`). Otherwise Python reads files with the wrong encoding.

> `mock_data.py` and the following `convert` step overwrite committed files in `telemetry/data/`. Do not commit those changes: `git checkout -- telemetry/data`.

## Real experiments

1. Start the testbed: `cd testbed && docker compose up -d --build`, then check it with `./scripts/smoke.sh`.
2. Run the experiments with load and faults (see [experiments/README.md](experiments/README.md)). The collector writes data to `telemetry/data_real/raw/<EXP>/`.
3. Build the dataset and check its quality: `cd telemetry && make final DATA=data_real PY=../.venv/bin/python` (`PY` points to the root virtual environment from the quick start).
   `telemetry/data_real/` is not in git. If you receive an updated copy of the raw data, `python -m rca_telemetry.convert --data data_real` is enough.
4. Evaluate on real data: `cd part5_eval && python -m rca_eval.runner --config config.yaml --mode real --splits single cascade --rules rules/b1_rules_tuned.yaml`.

## AI agent (`agent/`)

The agent receives an incident ID and a time window. It decides which logs and metrics to look at, finds the culprit service and the fault type, and supports the answer with quotes from the data.

**How it works.** The model calls tools, the agent executes them over the telemetry and returns the result, and so on until the final answer. No frameworks (LangChain, MCP) are used: only the OpenAI SDK and a custom loop.

**Model:** OpenAI `gpt-5.4-mini` via the Responses API, reasoning `low`. The cost is about $0.02 per incident, roughly $3–5 for all 170 experiments.

**Tools available to the model:**

| Tool | What it returns |
|---|---|
| `service_overview` | summary of the 4 services: normal vs anomalous (errors, latency, CPU, memory, DB pool, availability) |
| `count_logs`, `search_logs`, `get_log_record` | counting, searching and reading log lines |
| `metric_series` | time series of any metric |
| `get_incident_window` | window bounds and the list of metrics |

The agent has no access to ground truth or raw SQL, only the `Telemetry` API.

**Safeguards against agent failures:**
- limits on turns, tool calls, tokens, cost and time. When the turn, token or cost limit is exceeded the agent returns `budget_exceeded`, when time runs out `timeout`, instead of crashing; after the tool-call limit, further calls are refused and the model is told to submit;
- if the model declines or never submits an answer, the agent returns `parse_error`;
- every quote is checked before the answer is returned: the record exists, lies within the window, and contains the quoted text. The model gets one attempt to fix invalid quotes, then they are dropped.

**Usage:**

```bash
cd agent
export OPENAI_API_KEY=sk-...         # PowerShell: $env:OPENAI_API_KEY="sk-..."; cmd: set OPENAI_API_KEY=sk-...
python -m rca_agent.cli --profile gpt-mini --incident EXP-002          # one incident
python -m rca_agent.cli --profile gpt-mini --all --out results/gpt     # all, JSON into a folder
python -m rca_agent.cli --profile gpt-mini --all --data data_real      # real data
python -m pytest -q tests                                              # tests, offline
```

The key is passed only through an environment variable. Do not write it into repository files.
To include the agent in the common evaluation, set `enabled: true` for the `agent` method in `part5_eval/config.yaml`.
Settings (model, reasoning, limits, prices) are in `agent/config.yaml`.

### Multi-agent version (`multi_agent`)

The same model works as a team: one agent per service plus a coordinator (`agent/rca_agent/multi.py`).

1. Each service agent sees only its own logs and metrics (enforced in code) and sends a report: healthy, victim or own fault, and which callee it blames.
2. Each complaint is passed to the blamed agent, which checks its data and replies.
3. The coordinator has no telemetry tools. It reads the messages and a few key numbers that code attaches to each report, may ask up to 3 questions and submits the diagnosis in the common format.

```bash
cd agent
python -m rca_agent.cli --profile dry --multi --incident EXP-002        # offline check, prints the messages
python -m rca_agent.cli --profile gpt-mini --multi --incident EXP-002   # real model
```

In the evaluation it is a separate method: `--methods multi_agent`. All messages are saved in `details.messages`.

## Answer format (the same for all methods)

```json
{
  "schema_version": "1.0",
  "incident_id": "EXP-002",
  "status": "ok",
  "root_cause_service": "orders",
  "service_ranking": ["orders", "gateway", "inventory", "payments"],
  "fault_type": "db_pool_exhaustion",
  "confidence": 0.9,
  "affected_services": ["gateway"],
  "evidence": [
    {"source": "log", "record_id": "EXP-002:orders:181", "service": "orders",
     "timestamp": "2026-12-07T10:10:20.712Z", "quote": "pool acquire timeout"},
    {"source": "metric", "record_id": null, "service": "orders", "metric": "db_pool_acquired_conns",
     "labels": null, "timestamp": "2026-12-07T10:10:20.025Z", "value": 10,
     "window": {"from": "2026-12-07T10:10:18.525Z", "to": "2026-12-07T10:10:21.525Z"}}
  ],
  "next_check": "Check which queries in orders are holding database connections",
  "usage": {"input_tokens": 30273, "output_tokens": 2778, "cost_usd": 0.0216,
            "latency_s": 21.6, "tool_calls": 10, "model": "gpt-5.4-mini"}
}
```

- `status`: `ok`, `parse_error`, `timeout` or `budget_exceeded`. Anything other than `ok` counts as a miss, but its time and cost are still included.
- `service_ranking`: all 4 services, the first one matches `root_cause_service`.
- `evidence`: quotes from logs (`record_id` + an exact substring of the record) or metric points (`metric`, `labels`, `timestamp`, `window`).

Exact definition: [part5_eval/rca_eval/contracts.py](part5_eval/rca_eval/contracts.py), example: [part5_eval/examples/agent_response_example.json](part5_eval/examples/agent_response_example.json).

## How quality is measured

| Metric | Meaning |
|---|---|
| top-1 / top-3 | the correct service is ranked first / within the top three |
| fault-type accuracy | correct fault type |
| blamed victim | share of cases where the method blamed a cascade victim instead of the culprit |
| evidence precision | share of quotes that exist in the data and fall within the fault window |
| evidence recall | share of incidents where the method quoted at least one reference log line or metric sample |
| latency, cost | time and cost of one diagnosis |

Everything is computed separately for single and cascade faults; cascades are the headline number. Tables and charts are written to `part5_eval/results/<run>/report/`.

## Rules for all methods

- Methods see only logs and metrics through the `Telemetry` class. Ground truth (`data/private`, `GroundTruthStore`) is available only to the evaluation runner.
- The incident window starts 20–28 s before the fault and ends 5–12 s after it. The margin is random but fixed per experiment, so the window bounds do not reveal when the fault happened.
- API keys and real-run ground truth (`data_real/private`) are not committed; the mock ground truth in `telemetry/data/private` is.

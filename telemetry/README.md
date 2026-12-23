# Telemetry & Data Pipeline

Data format and access API: [SCHEMA.md](SCHEMA.md).

```
testbed (Docker) ──> collector (Go) ──> data/raw/<EXP>/*.jsonl ──> convert ──> Parquet + telemetry.duckdb ──> Telemetry API
                                                                  (ground truth separately: data/private, evaluation only)
```

## Quick start (mock data, no Docker needed)
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python tools/mock_data.py --out data         # 7 experiments, all fault types
.venv/bin/python -m rca_telemetry.convert --data data  # JSONL -> Parquet + data/telemetry.duckdb for methods
.venv/bin/python -m rca_telemetry.quality --data data  # quality checks (--min-records 1000000)
```
Or `make test` / `make mock` (see Makefile).

## Collector
Build: `cd collector && go build -o collector .` (Go 1.22+, no dependencies).

```
collector --experiment-id EXP-001 --out data_real/raw/
```
The runner starts it after `ready`, before warmup, and sends `SIGTERM` 2 s after recovery.
The collector reads the remaining logs (1.5 s), flushes buffers and exits with code 0 (usually within ~2 s).
Output: `data_real/raw/EXP-001/{logs.jsonl, metrics.jsonl, collector_report.json}` and `logs_unparsed.txt` if there were non-JSON lines.

| Flag | Default | Meaning |
|---|---|---|
| `--experiment-id` | (required) | written into every line and into `record_id` |
| `--out` | `data/raw` | output location |
| `--targets` | `gateway=http://localhost:8080,...:8083` | where to scrape `/metrics` |
| `--containers` | `gateway=gateway,...,postgres=postgres` | container names (set here if compose adds a project prefix) |
| `--interval` | `1s` | scrape period |
| `--metrics-filter` | metrics from the Testbed contract | regexp on the name; empty string = all metrics |
| `--drain` | `1500ms` | how long to keep reading logs after `SIGTERM` |
| `--docker` | `docker` | docker CLI to call |
| `--overwrite` | off | otherwise a repeated run of the same experiment is refused (code 2), so data is not overwritten |

What the collector does:
- logs: `docker logs --follow --since <start>` for the 4 services; `record_id` numbering starts at 1 within an experiment; after `docker kill` and `docker start` it reconnects and drops duplicates; postgres stdout is not read;
- non-JSON lines get no numbers, are counted in the report and saved to `logs_unparsed.txt`;
- metrics: `/metrics` is scraped once a second, `labels` have sorted keys; on a failed scrape only `up=0` is written (a gap, not zeros);
- `docker stats` for 5 containers; a stopped container (zero memory) is not recorded.

Known limitations:
- `docker stats --no-stream` itself takes ~2 s, so container metrics arrive every ~2.4 s rather than every second;
- log lines written in the last milliseconds before SIGTERM may be missed (the runner waits 2 s after recovery, which covers this).

## Checks
| What | Command |
|---|---|
| Python tests (data layer, convert, quality) | `.venv/bin/python -m pytest -q` |
| Collector Go tests | `cd collector && go test -race ./...` |
| End-to-end collector test on the mock testbed in Docker (59 checks: kill/start, metric gaps, duplicates, losses, `docker logs` oracle) | `.venv/bin/python tools/integration_collector.py` (`--stress` for ~500 lines/s per service) |

## Using the data layer
```python
from rca_telemetry import Telemetry
t = Telemetry("data")
w = t.get_window("EXP-001")
t.get_logs("EXP-001", service="orders", event="upstream_call", outcome="timeout", t_from=w["from"], t_to=w["to"])
t.get_quantile("EXP-001", "gateway", "http_request_duration_seconds", 0.95, t_from=w["from"], t_to=w["to"])
```

## Contents
- `collector/` — the Go collector
- `testbed-mock/` — mock testbed in Docker, only for checking the collector (not the real testbed)
- `tools/mock_data.py` — mock data generator; `tools/integration_collector.py` — end-to-end test
- `rca_telemetry/convert.py` — JSONL -> Parquet and the database for methods; `store.py` — DuckDB access layer; `quality.py` — dataset checks
- `data/private/` — ground truth, for the evaluation runner only

## Final build and quality report

```
make final DATA=data_real
```
Runs `convert`, the quality checks (`--min-records 1000000`) and builds `data_real/QUALITY_REPORT.md`
(`tools/quality_report.py`): composition by fault type, fault visibility in logs, reference records, collector statistics.

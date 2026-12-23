# Telemetry schema (v0, Telemetry & Data Pipeline)

For the short 30/60/15 phases the standard window margin is now 20–28 s before and
5–12 s after the fault. The private field `metric_evidence` holds reference samples
`{service, metric, timestamp, labels, value}` for CPU/memory, separately from the log
`evidence_records`. GroundTruthStore and evaluation support both kinds.
If `private/manifest.json` exists, the quality command checks the full expected set of
IDs and the report of every real experiment. Run details:
`../experiments/MULTISTAND.md`.

## General
- `incident_id` = `experiment_id` (for example `EXP-001`), one name everywhere.
- Time: UTC, RFC 3339 with milliseconds (`2026-12-07T10:15:30.123Z`).
- Field names: snake_case. Services: `gateway`, `orders`, `inventory`, `payments`.
- Storage (Parquet, one file per experiment): `data/parquet/logs/EXP-001.parquet`, `data/parquet/metrics/EXP-001.parquet`.
- Ground truth is stored separately: `data/private/experiments.parquet` and `data/private/ground_truth/*.json`. Methods have no access to it.
- For methods, `convert` builds `data/telemetry.duckdb` (tables `logs`, `metrics`, `windows`, no ground truth). `Telemetry` opens it read-only with file access disabled and the configuration locked, so even raw SQL cannot read the answers.
- Raw collector data: `data/raw/{experiment_id}/logs.jsonl`, `metrics.jsonl`.

## Table `logs`
One row per service log line. Fields that an event does not have are NULL.

| Field | Type | Notes |
|---|---|---|
| record_id | string | `{experiment_id}:{service}:{line number}`, for example `EXP-001:orders:123`. Set by the collector |
| experiment_id | string | set by the collector |
| ts | timestamp | from the service log |
| level | string | debug, info, warn, error |
| service | string | gateway, orders, inventory, payments |
| event | string | http_request, upstream_call, db_query, lifecycle |
| request_id | string, NULL | NULL only for lifecycle |
| msg | string | |
| caller | string | http_request |
| method | string | http_request, upstream_call |
| route | string | http_request, upstream_call (template, not path) |
| status | int | http_request, upstream_call (0 if no response) |
| latency_ms | double | http_request, upstream_call, db_query |
| error_code | string | http_request |
| target | string | upstream_call |
| attempt | int | upstream_call (from 1) |
| outcome | string | upstream_call: ok, http_error, timeout, conn_refused, conn_reset; db_query: ok, error, timeout, pool_timeout |
| error | string | upstream_call, db_query |
| op | string | db_query: select, insert, update, delete |
| table | string | db_query |
| pool_wait_ms | double | db_query |
| phase | string | lifecycle: starting, ready, stopping |
| version | string | lifecycle |

## Table `metrics`
Long format: one row per series per scrape (once a second).

| Field | Type | Notes |
|---|---|---|
| experiment_id | string | |
| timestamp | timestamp | scrape time, set by the collector |
| service | string | the 4 services and `postgres` (container CPU and memory only) |
| metric | string | for example `http_requests_total`, `http_request_duration_seconds_bucket`, `container_cpu_percent` |
| labels | string (JSON) | compact JSON with sorted keys, for example `{"route":"/api/orders","status":"504"}`; buckets have `le`; `{}` if no labels |
| value | double | |

Rules:
- On a crash there are no metrics of the service at all (a gap, not 0). The only exception is `up`: 1 on a successful scrape and 0 on a failed one. `up=0` rows are written for every failed scrape.
- Counters are cumulative. After a container restart they drop to 0, which `get_rate` accounts for.
- Histograms: `*_bucket` (label `le`), `*_sum`, `*_count`.
- Container metrics (docker stats): `container_cpu_percent`, `container_memory_bytes` for 5 containers. Frequency is ~1 sample per 2.4 s (`docker stats --no-stream` itself takes ~2 s). A stopped container produces a gap, not zero. Zero CPU in an idle container is allowed.

## Table `experiments` (evaluation runner only)
`experiment_id, split, root_cause_service, fault_type, affected_services, warmup_start, fault_start, fault_end, recovery_end, fault_params, evidence_records, metric_evidence`.
`fault_start` = started_at from the Fault API (for crash, the moment of docker kill), `fault_end` = fault cleared (also the start of recovery), `recovery_end` = end of recovery. `evidence_records` (VARCHAR[]) = reference record_ids of log lines left by the fault itself; the runner labels them from `data/raw/<EXP>/logs.jsonl` after stopping the collector; if the field is missing, the list is empty.
Times are actual values from the Fault Injector. Methods do not see this table.

## DuckDB API (Python, package `rca_telemetry`)
`Telemetry(data_dir)` sees only `logs` and `metrics`. `GroundTruthStore` (for the evaluation runner) adds ground truth.
Input times: ISO string or datetime; output: ISO strings.

- `list_experiments()`, `services(experiment_id)`, `list_metrics(experiment_id, service=None)`
- `get_window(experiment_id)` -> `{"from","to"}`: the window is computed at conversion time (`convert --window-before 20,28 --window-after 5,12`): the margin is random, deterministic by ID and clipped to the data; exact fault bounds are not available to methods
- `get_logs(experiment_id, service, t_from, t_to, level, event, request_id, contains, outcome, min_status, limit=200)`
- `count_logs(experiment_id, service, t_from, t_to, group_by)`: summary before reading lines
- `get_metrics(experiment_id, service, metric, labels, t_from, t_to, limit=1000)`
- `get_rate(experiment_id, service, metric, labels, t_from, t_to)`: counter rate, handles restarts
- `get_quantile(experiment_id, service, metric, q, labels, t_from, t_to, step_s)`: quantile from a histogram
- `metric_summary(...)`: min/avg/max/last for gauges (CPU, memory, pool)
- `scrape_gaps(experiment_id, service, gap_s)`: intervals without successful scrapes (up=1), a sign of unavailability
- `check_metric_evidence(experiment_id, service, metric, timestamp, labels, value)`: metric quote (service, metric, labels, timestamp)
- `record_exists(record_id)`, `get_record(record_id)`, `check_quote(record_id, service, quote, t_from, t_to)`: quote checks
- `GroundTruthStore` only: `get_ground_truth(experiment_id)`, `all_ground_truth()`

## Dataset quality checks
- 1M+ records in total.
- No duplicate `record_id`.
- Every experiment contains all 4 services.
- Crash experiments have metric gaps, not zeros.
- Log timestamps lie within the experiment window.
- No unparsed log lines, schema errors or malformed metric lines in `collector_report.json` (checked only when `private/manifest.json` exists, so not for mock data).

## Metric list (from the Testbed v0 contract)
Service metrics (`/metrics`, 1 s scrape), labels in parentheses:
`http_requests_total` (route, method, status), `http_request_duration_seconds_{bucket,sum,count}` (route, le),
`http_inflight_requests`, `upstream_requests_total` (target, outcome), `upstream_request_duration_seconds_*` (target),
`db_queries_total` (op, outcome), `db_query_duration_seconds_*` (op), `db_pool_acquired_conns`, `db_pool_idle_conns`,
`db_pool_max_conns`, `db_pool_acquire_wait_seconds_total`, `go_goroutines`, `process_cpu_seconds_total`,
`process_resident_memory_bytes`. The gateway has no `db_*` (no database of its own).
Added by the collector: `up` (1 successful scrape, 0 failed), `container_cpu_percent`, `container_memory_bytes` (docker stats, 5 containers).
By default the collector keeps only these metrics from `/metrics` (flag `--metrics-filter`); the rest (`go_memstats_*`, `go_gc_*`, etc.) is dropped. The default filter is `defaultMetricsFilter` in `collector/main.go`; the actual list from the data: `Telemetry.list_metrics(experiment_id)`.

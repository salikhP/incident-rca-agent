# Experiments: runner, load and faults

Current way to run on several real testbeds: [MULTISTAND.md](MULTISTAND.md).
The main set keeps the 170 IDs and fault parameters; phases are now **30/60/15 s**,
with a 1 s pause and random window margins of 20–28 s before and 5–12 s after the fault.
In real mode, a successful ground truth requires a healthy collector, usable
telemetry, a confirmed fault/cascade and recovery. `--resume` checks the whole
successful result, not just the presence of ground truth.
CPU/memory faults also have a verifiable `metric_evidence`; log evidence may be
empty if a resource fault did not increase HTTP latency.

Everything needed to generate data: 170 scenarios, running experiments on the testbed,
load, injecting and clearing 7 faults, and ground truth for evaluation. It follows the
Testbed v0 contract and the telemetry format (`telemetry/SCHEMA.md`).

| Folder | Contents |
|---|---|
| `cmd/exprun` | CLI: `gen`, `check`, `run`, `demo`, `report`, `label` |
| `scenario/` | YAML format (contract 2), generator of 170 scenarios, ground truth, `evidence_records` labelling |
| `runner/` | experiment execution, Fault API, reset, readiness, load generator |
| `stub/`, `cmd/stubstand` | stub testbed implementing the Testbed v0 contract, for work without the real testbed |
| `cmd/stubcollector` | simplified collector for the pilot on the stub |
| `faultkit/` | Fault API and 6 in-service faults; used by the stub, reusable by services |
| `config/` | `runner.yaml` (real testbed), `runner_stub_docker.yaml`, `runner_stub_local.yaml` |
| `scenarios/` | `experiments.yaml` (170), `pilot.yaml` (14 for the pilot: 7 single, 7 cascade) |

Requires Go 1.22+ and Docker. Testbed: folder `testbed/`, started with
`docker compose -f testbed/compose.yaml up -d`. Collector: `cd telemetry/collector && go build -o collector .`
(its path is already set in `config/runner.yaml`).

## A single experiment
1. `docker start` for all 4 containers (in case something is down after a crash) → `DELETE /internal/faults`
   and `POST /internal/reset` on all of them → wait for `GET /health/ready` = 200 everywhere (once a second, up to 60 s).
2. Start the collector: `collector --experiment-id EXP-001 --out ../telemetry/data_real/raw/ --overwrite` (set in `config/runner.yaml`).
3. Load on the gateway at the given RPS: `GET /api/products/{1..1000}`, `POST /api/orders`
   (`user_id` 1..500, 1–3 items, `qty` 1..3), `GET /api/orders/{id}` only for IDs returned by POST.
4. warmup → `POST /internal/faults {fault_id: EXP-001-f1, type, params, duration_s}`
   (crash: `docker kill`) → fault → `DELETE /internal/faults/EXP-001-f1` (crash: `docker start`) → recovery.
   `duration_s` = duration + 5 s margin: if the runner dies, the fault clears itself.
   If a service dies from memory_leak (OOM kill), the runner restarts it and records `note: oom_killed`; in real mode such an experiment is rejected.
5. Stop the load, then SIGTERM the collector after 2 s.
6. Label `evidence_records` from the collector logs and write the ground truth.

If the fault was not injected or the testbed did not come up, no ground truth is written; the reason is in `telemetry/data_real/private/runs/<EXP>.json`.
On Ctrl+C the fault is still cleared. To continue a run: `-resume`.

## Commands
```bash
cd experiments
go test ./...                                    # all tests, the stub testbed starts inside the tests
go build -o bin/exprun ./cmd/exprun
bin/exprun gen -out scenarios/experiments.yaml   # 170: 30 tuning, 100 single, 40 cascade, seed 42
bin/exprun check -scenarios scenarios/experiments.yaml
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml -dry-run   # plan and duration
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml            # ~5.2 h
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml -resume    # after an interruption
bin/exprun report -config config/runner.yaml     # table: what failed, whether the fault reached the gateway, evidence count
```
Live demo at the defence (the instructor chooses the parameters):
```bash
bin/exprun demo -config config/runner.yaml -service inventory -fault high_latency -param latency_ms=1500 -warmup 30 -fault-s 30 -recovery 15
```

## Pilot on the stub (without the real testbed)
```bash
docker compose -f stub/docker-compose.yml up -d --build
go build -o bin/stubcollector ./cmd/stubcollector
bin/exprun run -config config/runner_stub_docker.yaml -scenarios scenarios/pilot.yaml   # ~20 min
bin/exprun report -config config/runner_stub_docker.yaml
docker compose -f stub/docker-compose.yml down
```
Pilot data: `pilot_data/raw/` (logs and metrics), `pilot_data/private/` (ground truth, reports).
The stub follows the contract: names and ports, limits of 1 CPU / 256 MB, Fault API, reset, health,
log format, `/metrics`. Difference: instead of PostgreSQL it has a pool of 10 "connections" and a short sleep.

## YAML format (contract 2)
Durations are in **seconds**. `fault` requires `service` and `type`; the other keys are `params`.
```yaml
version: 2
defaults:
  load: {rps: 20}
  duration: {warmup: 30, fault: 60, recovery: 15}
experiments:
  - id: EXP-001
    split: single              # tuning | single | cascade
    fault:
      service: inventory
      type: high_latency
      latency_ms: 1500
    load: {rps: 20}            # optional, otherwise defaults
    duration: {warmup: 45, fault: 60, recovery: 15}   # optional
    ground_truth:              # optional
      affected_services: [orders, gateway]
```
`root_cause_service` = `fault.service`, `fault_type` = `fault.type`. `affected_services` defaults
to the call graph: inventory → `[orders, gateway]`, payments → `[orders, gateway]`, orders → `[gateway]`.
In real mode the runner replaces it with the services actually observed to degrade.

Generator parameters (single and tuning / cascade) were agreed with the testbed owner based on the testbed pilot (9 December):
- db_slow: the DB query timeout is 1 s, so anything above 1000 ms behaves the same (timeout -> 500). A reservation in inventory
  is 4–5 queries, so a cascade starts at about 250 ms. Testbed pilot (inventory): 100 ms = gateway p95 ~0.6 s without errors,
  200 ms = 9% errors on the gateway, 500 = 36%, 900 = 79%. Hence single 50–150, cascade 200–900.
- db_pool_exhaustion: held_conns is 10 everywhere. At 8–9 the fault is visible only in the pool gauge (nothing for the agent
  to quote); at 10 the logs contain db_query with outcome=pool_timeout and pool_wait_ms ~500, which distinguishes it from error_rate.
- cpu_hog cores=3 and memory_leak max_mb=185: in the pilot the gateway does not degrade (cpu: p95 +40 ms, no errors;
  memory: no OOM, RSS up to ~213 MB). So these two types appear only in single and tuning, not in cascades
  (`CascadeFaultTypes`; `exprun check` rejects them in cascade).

| type | parameters | single / tuning | cascade |
|---|---|---|---|
| high_latency | latency_ms | 300–1500 | 1500–3000 |
| error_rate | rate, status 500/503 | 0.2–0.6 | 0.6–0.9 |
| crash | — | docker kill / start | same |
| db_pool_exhaustion | held_conns (≤10) | 10 | 10 |
| db_slow | latency_ms | 50–150 (rounded down to a multiple of 50) | 200–900 |
| cpu_hog | cores | 3 | not in cascades |
| memory_leak | rate_mb_per_s, max_mb | 2, 185 | not in cascades |

`db_*` faults are not generated for the gateway (no database). A cascade root is inventory or payments.
The experiment order is shuffled (seed 42) so that the split does not depend on the number or run time.

## Ground truth
`data_real/private/ground_truth/<EXP>.json`, with the same fields as the mock data:
`experiment_id, split, root_cause_service, fault_type, affected_services, fault_params,
warmup_start, fault_start, fault_end, recovery_end` (UTC, `2026-12-07T10:15:30.123Z`) and `evidence_records`.
- `fault_start` = `started_at` from the Fault API response (for crash, the moment of `docker kill`).
- `fault_end` = the moment the fault was cleared, which is also the start of recovery.
- `evidence_records` = `record_id`s of log lines in `[fault_start, fault_end + 5 s]` left by the fault itself:

| type | which lines |
|---|---|
| error_rate | 5xx in the culprit, `upstream_call` to it with `http_error` |
| high_latency | culprit requests with latency ≥ 0.8·latency_ms, call timeouts to it |
| db_slow | culprit `db_query` with latency ≥ 0.8·latency_ms, timeout, pool_timeout |
| db_pool_exhaustion | culprit `db_query` with pool_timeout or pool_wait_ms ≥ 100 |
| crash | `conn_refused` / `conn_reset` / timeout in callers, culprit lifecycle |
| cpu_hog, memory_leak | culprit requests at least 3 times and 20 ms slower than its pre-fault median for the same route (memory_leak also OOM traces: `conn_refused` / `conn_reset` in callers, culprit lifecycle) |

To relabel data already collected: `bin/exprun label -config config/runner.yaml`.

`private/runs/<EXP>.json` (next to `ground_truth/`) is an internal summary: gateway by phase (requests, 5xx share, p50/p95), the
`gateway_degraded` flag (must be `true` for a cascade), evidence count, notes.

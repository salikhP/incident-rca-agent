# Readiness for data collection on three testbeds

Check date: 10 December 2026, Asia/Almaty.

## Result

**Ready to run 170 experiments on three isolated testbeds.**
At the time of this check the final dataset had not yet been collected. The
configuration is prepared in `experiments/workspaces/final`, distribution 57 / 57 / 56,
phases 30/60/15 s, load 20 RPS per testbed, pause 1 s. Expected duration is about
1 h 45 min – 2 h, excluding retries and the initial image build.

## Isolation and neighbour interference check

Each worker has its own network, PostgreSQL, five containers, four local ports,
runner and collector. There are no shared writable mounts. A collector reads only its
own five containers. Names, addresses, IDs and directories match the manifest.

The same CONTROL IDs were run first sequentially, then simultaneously on three
testbeds. A CPU hog was injected on two testbeds; the third had only a 1 ms delay for
a control measurement. All control scenarios had 0 HTTP errors and 0 lost requests.
1500 request IDs per testbed, with 0 overlap between testbeds.

| Control | Gateway p95 during fault, sequential | Parallel |
|---|---:|---:|
| Control gateway, neighbouring CPU hogs | 18.547 ms | 10.581 ms |
| CPU hog orders | 35.430 ms | 31.560 ms |
| CPU hog inventory | 54.377 ms | 49.801 ms |

All checks passed the threshold `parallel p95 ≤ max(serial p95 × 1.5, serial p95 + 20 ms)`
with an error increase ≤ 1 pp. The warmup of all four services was compared separately.
This confirms there is no noticeable interference under the measured conditions;
physical CPU/memory isolation between testbeds is not claimed. Other local Docker
projects were not stopped or modified.

Details: `telemetry/data_pilot/isolation_report.json` and
`telemetry/data_pilot/{serial,parallel}/private/isolation.json`.

## Fault pilot

**14 of 14** accepted, all seven fault types, 7 single and 7 cascade.
Phases 30/30/15; for memory leak 30/60/15.

| ID | Split | Fault | Root | Status | Correlated chains |
|---|---|---|---|---|---:|
| PILOT-001 | cascade | error_rate | payments | ok | 116 |
| PILOT-002 | single | crash | gateway | ok | 0 |
| PILOT-003 | cascade | high_latency | inventory | ok | 198 |
| PILOT-004 | single | error_rate | payments | ok | 0 |
| PILOT-005 | single | db_pool_exhaustion | orders | ok | 0 |
| PILOT-006 | cascade | crash | inventory | ok | 180 |
| PILOT-007 | single | memory_leak | inventory | ok | 0 |
| PILOT-008 | cascade | db_pool_exhaustion | payments | ok | 170 |
| PILOT-009 | cascade | db_slow | payments | ok | 192 |
| PILOT-010 | single | high_latency | inventory | ok | 0 |
| PILOT-011 | single | db_slow | payments | ok | 0 |
| PILOT-012 | single | cpu_hog | orders | ok | 0 |
| PILOT-013 | cascade | db_slow | inventory | ok | 172 |
| PILOT-014 | cascade | high_latency | payments | ok | 196 |

Collected 174,726 logs + 404,899 metric samples = **579,625 records**.
All quality checks passed: complete IDs, all four services, no duplicates, schema
errors or unparsed lines, correct crash gaps, timestamps within windows, existing
reference log/metric evidence, private ground truth. All cascades were confirmed by
gateway and orders degradation and by orders → root and gateway → orders calls linked
by request ID.

Inventory memory leak: baseline median ~14.5 MiB, peak ~138.5 MiB, recovery median
~16.9 MiB, no OOM. At 2 MiB/s over 60 s this is about 120 MiB of allocations;
`max_mb=185` is an upper bound, not a level that must be reached.

The data went through JSONL → Parquet → DuckDB → GroundTruthStore. Random and Rules
produced 28 answers on 14 real incidents without runtime or contract errors. This is an
integration check; pilot accuracy figures are not final results. BARO and external LLMs
were not run in this check.

Report: `telemetry/data_pilot/faults/QUALITY_REPORT.md`.

## Final build

`go vet ./...` and `go test -race ./...` passed for experiments and collector.
Python: 55 passed, 25 skipped (missing optional dependencies / mock databases).
The real integration of telemetry and evaluation was additionally checked on the pilot.
New regression tests cover a collector crash before and after readiness, no commit when
saving the report fails, and rejection of unrelated traces as cascade evidence.

Final run of the release binaries on three testbeds, with two CPU hogs and full
30/60/15 phases:

3/3 accepted; elapsed 109.7 s; 0 HTTP errors, 0 dropped requests.

| ID | Gateway warmup p95, ms | Fault p95, ms | Metric references |
|---|---:|---:|---:|
| VERIFY-001 | 17.668 | 10.546 | 0 |
| VERIFY-002 | 17.610 | 57.330 | 1 |
| VERIFY-003 | 16.380 | 60.280 | 1 |

The original 170 IDs, fault params and splits are preserved: the main YAML matched a
regeneration with seed 42 and the new durations exactly. Fixed: collector shutdown,
acceptance, resume, closing of idle HTTP connections, resource recovery checks, atomic
writing of the run summary, and random windows for the shortened warmup.

## Running the final set

> Historical note: this section describes the state on the check date. The final set has since been collected, see `report/QUALITY_REPORT.md`.

Instructions: `experiments/MULTISTAND.md`.
Prepared workspace: `experiments/workspaces/final`.
Output directory: `telemetry/data_real` (pilot data does not go there).
Ports: 18080–18083, 18090–18093, 18100–18103, localhost only.

To start collection:

```sh
.venv/bin/python experiments/tools/multistand.py up --workspace experiments/workspaces/final
.venv/bin/python experiments/tools/multistand.py run --workspace experiments/workspaces/final
.venv/bin/python experiments/tools/multistand.py verify --workspace experiments/workspaces/final
```

The prepared runner and collector were built for the Mac used in this check. Python
dependencies in that session were available through `/private/tmp/rca-review-env/bin/python`;
MULTISTAND.md gives the commands for a permanent environment. Do not change sources or
settings after prepare: the manifest records the verified configuration. During
collection, do not run heavy builds or indexing and do not let the laptop sleep.
To resume, use the same run command with `--resume`.

This check is finite: it does not guarantee absence of interference under any future
background load, or success of every scenario not yet run. Strict per-experiment checks
and the final manifest prevent incomplete data from being accepted silently. The 1M+
size requirement is checked separately for the final set.

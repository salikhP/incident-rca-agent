# Data collection on three testbeds

Main set: the same 170 IDs and fault parameters, phases **30/60/15 s**, 20 RPS.
Pause between experiments: 1 s. At least 20 s of normal data is kept before the
fault for the methods; the standard random window margins are 20–28 s before and
5–12 s after. Build Parquet only after all workers have finished.

## Setup

Run the commands from the repository root. Python 3.10+ is recommended; Python 3.9
is supported by the current dependencies. Docker/OrbStack is required.

```sh
python3 -m venv .venv
.venv/bin/pip install -r telemetry/requirements.txt
sh experiments/tools/build.sh
```

Each worker gets its own PostgreSQL, network, container names, four local ports,
runner and collector. The dataset is shared, but IDs are split without overlap:
57/57/56. Files of one ID are never merged across workers. Service images are
shared; database data and writable mounts are separate.

## Prepare the final run (no experiments start yet)

```sh
.venv/bin/python experiments/tools/multistand.py prepare \
  --workspace experiments/workspaces/final \
  --output telemetry/data_real --workers 3 --base-port 18080 --prefix rca-data
.venv/bin/python experiments/tools/multistand.py up \
  --workspace experiments/workspaces/final
```

`prepare` requires a new workspace and an empty dataset directory. It saves the exact
scenarios, IDs, settings, source hashes and distribution. Port ranges:
18080–18083, 18090–18093, 18100–18103. Another `--base-port` can be chosen.
Ports are bound to 127.0.0.1. Other Docker projects are not modified.

## Run once it is decided to collect the final data

```sh
.venv/bin/python experiments/tools/multistand.py run \
  --workspace experiments/workspaces/final
# After an interruption, in the same workspace:
.venv/bin/python experiments/tools/multistand.py run \
  --workspace experiments/workspaces/final --resume
```

Process logs: `experiments/workspaces/final/worker-N/runner.log`.
Results: `telemetry/data_real/raw` and `telemetry/data_real/private`.
Locks prevent two runners from running at the same time on the same testbeds or in
the same dataset directory. Ctrl+C is forwarded to all workers: each runner clears
the active fault and stops its collector.

`--resume` checks the scenario and a successful report; ground truth alone is not enough.
The collector must confirm startup, stay alive and exit with code 0. Missing telemetry,
schema errors, lost load, an unhealthy warmup, an unconfirmed cascade or unfinished
recovery reject the experiment. The private `service_phases` shows the degradation
actually observed; in real mode `affected_services` contains the observed effects, not
the full list of potential victims from the graph. A cascade requires a shared request ID
across the orders → root and gateway → orders calls, plus degradation of both callers.

CPU/memory faults are confirmed by `container_cpu_percent` / `container_memory_bytes`
samples in `metric_evidence`, separately from the log `evidence_records`. The extra field
is supported by the converter, GroundTruthStore and evaluation. Answers stay private.

## Check completeness and build the database

```sh
.venv/bin/python experiments/tools/multistand.py verify \
  --workspace experiments/workspaces/final
cd telemetry
../.venv/bin/python -m rca_telemetry.convert --data data_real
../.venv/bin/python -m rca_telemetry.quality --data data_real --min-records 1000000
../.venv/bin/python tools/quality_report.py --data data_real --min-records 1000000
cd ..
.venv/bin/python experiments/tools/multistand.py down \
  --workspace experiments/workspaces/final
```

`verify` checks exactly the expected IDs, finalised collector reports, all four
services, absence of foreign or duplicated logs, row counts matching the report, and
the existence of the reference log/metric evidence. `quality` automatically repeats
the acceptance checks if the dataset has `private/manifest.json`.

## Pilot and limits of the check

`scenarios/isolation.yaml`: identical control requests with a negligible delay on the
gateway and two CPU-hog scenarios. First run with `run --serial`, then the same IDs on
the same testbeds in parallel, in a different data directory. Comparison:

```sh
.venv/bin/python experiments/tools/compare_isolation.py \
  --serial telemetry/data_pilot/serial --parallel telemetry/data_pilot/parallel \
  --out telemetry/data_pilot/isolation_report.json
```

Criterion: parallel p95 ≤ max(serial p95 × 1.5, serial p95 + 20 ms), error increase
≤ 1 pp, no dropped requests; request IDs of different testbeds do not overlap.
This is a measured bound on interference on this machine under this background load,
not a guarantee of physical CPU/memory isolation. Significant new background load
requires re-checking. During collection, do not run builds or indexing and do not let
the laptop sleep. The pilot does not change the parameters of the 40 held-out cascades.

`scenarios/pilot.yaml`: separate PILOT IDs, all seven fault types and seven cascades;
phases 30/30/15, memory leak 30/60/15. This data must not be mixed with the final
set EXP-001…EXP-170.

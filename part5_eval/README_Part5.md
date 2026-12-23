# Baselines and evaluation

Baselines B0 (Random), B1 (rules), B2 (LLM without tools), B3 (BARO), the evaluation runner and evidence checking. Data is read through the `rca_telemetry` package (folder `telemetry/`, see `telemetry/SCHEMA.md`). The AI agent (`agent/`) is plugged in as the `agent` method.

## Running

The code lives in `part5_eval/` next to `telemetry/`, which is located automatically (one level up). Before the first run, build the database for methods once: `cd telemetry && python -m rca_telemetry.convert --data data`.

```bash
cd part5_eval
pip install -r requirements.txt
python -m rca_eval.runner --config config.yaml   # run + tables and charts in results/<mode>_<time>/report/
python -m rca_eval.report results/<mode>_<time>  # rebuild tables and charts for a finished run
python -m pytest -q                              # tests
```

Switching between mock and real data: `data.mode` in `config.yaml` (or `--mode real`). Both modes read the same format and differ only in the folder: `mock` = `telemetry/data` (7 mock experiments), `real` = `telemetry/data_real` (data from the testbed).

If `telemetry/` is located elsewhere, set the path in `telemetry_dir` in the config, and for tests set `RCA_TELEMETRY_DIR=/path/to/telemetry`. Without telemetry, tests that need data are skipped rather than failed. B3 tests are skipped if `fse-baro` is not installed.

## Final run (real data, 170 experiments)

1. The real dataset is in `telemetry/data_real/` (`telemetry.duckdb`, `parquet/`, `private/`). The folder is listed in `.gitignore`.
2. Tune the B1 thresholds on the 30 tuning experiments only: `python -m rca_eval.tune_rules --mode real`. It writes `rules/b1_rules_tuned.yaml` and prints tuning top-1 before and after.
3. Free methods on the remaining 140: `python -m rca_eval.runner --mode real --splits single cascade --rules rules/b1_rules_tuned.yaml --methods random rules baro`.
4. Trial paid run on 2–3 incidents: `export OPENAI_API_KEY='sk-...'`, then `... --methods llm agent --incidents EXP-031 EXP-140`.
5. Everything together: `python -m rca_eval.runner --mode real --splits single cascade --rules rules/b1_rules_tuned.yaml --methods random rules baro llm agent`.

Runner flags: `--splits` (only these splits), `--incidents` (only these experiments), `--methods` (only these methods, including ones disabled in the config), `--rules` (a different B1 rules file), `--no-cache`.

Cache: answers of paid methods (`llm`, `agent`) are saved one file per incident in `results/cache/<mode>/<method>/`. A repeated run reads them from there and does not pay again, so an interrupted run can simply be restarted. To query the model again (for example, after changing the model or effort), delete that folder or add `--no-cache`. Without `OPENAI_API_KEY` the runner stops immediately with a hint instead of wasting the run on errors.

## File layout

| File | Contents |
|---|---|
| `rca_eval/contracts.py` | Formats and allowed values (services, fault types, splits, call graph). The only place to change them |
| `rca_eval/data_source.py` | The only data access layer: `GroundTruthStore` for answers, `Telemetry` for methods |
| `rca_eval/methods/base.py` | Common method interface: `diagnose(incident) -> MethodResponse` |
| `rca_eval/methods/random_baseline.py` | B0: random service and fault type, seeded per incident |
| `rca_eval/methods/features.py` | Per-service features from metrics via the `Telemetry` API |
| `rca_eval/methods/rule_baseline.py` | B1: threshold rules over features, does not read log text |
| `rules/b1_rules.yaml` | B1 rules and thresholds |
| `rules/b1_rules_tuned.yaml` | B1 thresholds fitted on the tuning split |
| `rca_eval/tune_rules.py` | Fits the B1 thresholds on the tuning split |
| `rca_eval/methods/agent_method.py` | Connects the AI agent (`agent/`) to the method interface |
| `rca_eval/methods/baro_baseline.py` | B3: BARO via the authors' `fse-baro` package |
| `rca_eval/methods/llm_baseline.py` | B2: one LLM call per incident over a telemetry summary, no tools |
| `rca_eval/evidence.py` | Evidence checking: precision / recall |
| `rca_eval/metrics.py` | top-1, fault-type accuracy, latency; separately for each split |
| `rca_eval/report.py` | CSV tables and PNG charts for the Results and Discuss Results slides |
| `rca_eval/runner.py` | Runs the methods, compares with ground truth, writes results |

## What a method sees

`Incident` contains only `id`, `window` (from `Telemetry.get_window`, with a random margin, so it does not reveal the fault start) and `telemetry` (a `Telemetry` object: logs and metrics, no ground truth). Split, ground truth and exact fault times stay with the runner.

## B1 (rules)

Per-service features (the first `reference_s` seconds of the window are treated as normal, the rest is checked for anomalies):

| Feature | Source metrics | Rule |
|---|---|---|
| `up_zero_count` | number of times `up` = 0 | crash |
| `scrape_gap_s` | scrape gaps (`scrape_gaps`) | crash |
| `pool_util_max` | `db_pool_acquired_conns / db_pool_max_conns` | db_pool_exhaustion |
| `pool_wait_rate_max` | rate of `db_pool_acquire_wait_seconds_total` | db_slow |
| `cpu_max_percent` | `container_cpu_percent` | cpu_hog |
| `memory_growth` | `container_memory_bytes` relative to normal | memory_leak |
| `error_ratio` | share of 5xx in `http_requests_total` | error_rate |
| `p95_ratio` | p95 of `http_request_duration_seconds` relative to normal | high_latency |

- Rules are checked top to bottom for each service; the first one that fires gives the fault type.
- If several services fire, the culprit is chosen by the `culprit` setting: `downstream` takes the deepest one in the call graph, `strongest` takes the strongest signal. With `strongest`, B1 blames victims, which shows up in the `blamed_victim` flag.
- If nothing fires, the signal closest to its threshold is taken and `details.fallback: true` is set.
- `details` records the fired rules and all features, for error analysis.
- Thresholds in `b1_rules.yaml` were checked on the 7 mock experiments and are placeholders. The tuned ones are in `b1_rules_tuned.yaml`, fitted only on the 30 tuning incidents; pass it with `--rules` (the config points to `b1_rules.yaml` by default).

## B3 (BARO)

BARO (Pham et al., FSE 2024) is called through the authors' `fse-baro` package (MIT). Per-second series `<service>_latency`, `_error`, `_cpu`, `_mem` are built from the metrics. `bocpd` finds the anomaly onset, `robust_scorer` ranks the series by deviation from normal (median / IQR), and the series ranking gives the service ranking. BARO does not determine the fault type, so `fault_type` is empty and B3 does not take part in fault-type accuracy.

If `bocpd` finds no change point, the first 15 seconds of the window are treated as normal and the answer has `details.fallback: true`. On the 7 mock experiments this happened in 5 of 7 cases; the series there are short (about 60 seconds).

## B2 (LLM without tools)

One model call per incident. The model receives a text summary of the window: per-service metric features (the same as B1), log line counts by service and level, and up to 5 warn/error lines per service with their `record_id`. Unlike the agent, it cannot query telemetry itself. The answer follows the answer contract (JSON schema), with evidence and `next_check`. Cost is computed from tokens and the prices in the config.

- Enabled in `config.yaml`: set `enabled: true` for the `llm` method. Disabled by default because every run costs money.
- Provider and model are set there too. The default is `openai` with `gpt-5.4-mini` and `effort: low`, the same as the agent (key in `OPENAI_API_KEY`), to keep the comparison fair. Also available: `anthropic` (Claude, `pip install anthropic`, `ANTHROPIC_API_KEY`) and `mock` (offline, for checks).
- `fallbacks: true` (`anthropic` only): if the model refuses a request, the API retries it on a fallback model.
- The test with a real call is run manually only and uses Anthropic (needs `pip install anthropic` and `ANTHROPIC_API_KEY`): `RCA_LLM_LIVE=1 python -m pytest tests/test_llm_baseline.py`.

## Answer contract (version 1.0, revised on 2026-12-09)

One JSON per incident. Both the baselines and the agent answer this way.

| Field | Required | Description |
|---|---|---|
| `schema_version` | yes | `"1.0"` |
| `incident_id` | yes | `EXP-xxx` |
| `status` | yes | `ok`, `parse_error`, `timeout`, `budget_exceeded`. Anything other than `ok` is a broken answer: it is saved in the results and counts as a miss, and its time and cost are included |
| `root_cause_service` | yes if `ok` | one of the 4 services |
| `service_ranking` | yes if `ok` | all 4 services, the first = `root_cause_service`. This makes top-1 and top-3 comparable across methods |
| `fault_type` | no | one of the 7 types; B3 does not provide it |
| `evidence` | no | list of quotes, see below |
| `usage` | yes | `input_tokens`, `output_tokens`, `cost_usd`, `latency_s`, `tool_calls`, `model`. If a method does not fill `latency_s`, the runner uses its own measurement |
| `confidence` | no | from 0 to 1 |
| `affected_services` | no | victim services, useful for cascades |
| `next_check` | no | free text, not used in metrics |

The agent's JSON answer is read with `MethodResponse.from_dict(...)`; extra fields are ignored.

## Evidence

An answer may quote:
- a log line: `source: log`, `record_id` (such as `EXP-001:orders:123`), `service`, `timestamp`, `quote`. `quote` must be an exact, case-sensitive substring of the record (its `msg` or a value of one of its fields);
- a metric: `source: metric`, `record_id: null`, `service`, `metric`, `labels` (if any), `window: {"from", "to"}`, optionally `value`. The quote is valid if the series has points in this window and the window overlaps the fault. If `value` is given, at least one point must match it within 5 %. A single `timestamp` may be given instead of `window`.

A log quote is valid if the record exists, belongs to the stated service, lies within the fault window (`fault_start` .. `fault_end` + 30 seconds, setting `evidence.grace_s`), and contains `quote` exactly. Checks use `check_quote` and `check_metric_evidence` from `rca_telemetry`.

- Precision = valid quotes / all quotes, over all quotes of a method.
- Recall is computed only if the ground truth has reference evidence: `evidence_records` (log lines, labelled by the experiment runner) or `metric_evidence` (metric samples, for cpu_hog / memory_leak). There are hundreds of reference lines per experiment and a method quotes up to 5, so the main recall is the share of incidents where at least one valid quote hits the reference set. The classic variant (hit references / all references) is also in the table, column `evidence_recall_records`.
- A method that quotes nothing gets a dash in recall, not 0.
- Among the baselines only B2 quotes evidence; B0, B1 and B3 show dashes.

## Run results

- `responses.jsonl`: each method's answer per contract 1 + ground truth + flags `top1_correct`, `fault_type_correct`, `blamed_victim`.
- `metrics.json`: metrics by method and split, tagged with `data_mode`. Mock numbers only verify the code and do not go on slides.
- `config.yaml`: copy of the run config.

## Tables and charts for slides

After each run, `results/<run>/report/` contains:

| File | Contents |
|---|---|
| `table_overall.csv` | Method × split: top-1, top-3, fault-type accuracy, blamed-victim rate, evidence precision / recall, latency (p50, p95), cost, tokens |
| `table_by_fault_type.csv` | Method × fault type: top-1, top-3, fault-type accuracy |
| `top1_top3.png` | Top-1 (solid) and top-3 (hatched) by method, separately by split |
| `accuracy_by_fault_type.png` | Heatmaps: correct service and correct fault type for each type |
| `evidence.png` | Evidence precision and recall by method |
| `cost_latency.png` | Time and cost of one diagnosis (two separate charts, no secondary axis) |

Each method has a fixed colour: agent blue, B2 yellow, B1 orange, B3 teal, B0 pink. On mock data every chart carries a red «МОК-ДАННЫЕ» (mock data) label. Such numbers do not go on slides. Real data (`data.mode: real`) has no label.

Cost is taken from the `usage` field of the answer (tokens and `cost_usd`) and is 0 for non-LLM baselines. Time (`latency_ms`) is measured by the runner.

## Decisions to confirm with the team

- The runner measures each method's time (`latency_ms`) and puts it into `usage.latency_s` if the method did not fill it.
- If a method raises an exception instead of returning an answer, the results show `status: exception`. This is an internal value and is not part of the contract.
- The `details` field holds a method's debug information and is not used in metrics.
- `metrics.json` includes `n_failed` and `failed_by_status`: how many answers are broken and why.
- Evidence recall is computed only over incidents with reference evidence (log lines or metric samples); incidents without any are excluded and do not count as misses.
- Fault-type accuracy is computed only over answers with a non-empty `fault_type` (B3 does not provide one).

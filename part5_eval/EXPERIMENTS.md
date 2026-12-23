# Multi-agent runs

Log of the `multi_agent` versions. Prompts are tuned only on the 30 tuning incidents; the 140 test incidents are run once, with frozen prompts. Run folders are in `part5_eval/results/` (local, not in git). Model: `gpt-5.4-mini`, effort `low`.

| Version | Run | Incidents | Service and fault type correct | Evidence precision | Evidence recall | Cost per incident |
|---|---|---|---|---|---|---|
| single agent | `real_20261222T184048906372Z` | 30 tuning | 30/30 | 0.88 | 0.90 | $0.024 |
| v1 | `real_20261222T184048906372Z` | 30 tuning | 29/30 | 0.75 | 0.63 | $0.059 |
| v2 | `real_20261222T185817572534Z` | 30 tuning | 28/30 | 0.95 | 0.80 | $0.058 |
| v3 | `real_20261222T190525926712Z` | 3 hard tuning (EXP-012, 037, 049) | 3/3 | 0.63 | 0.33 | $0.115 |
| v3 (frozen) | `real_20261222T192309234236Z` | 30 tuning, incl. the 3 above | 29/30 (service 30/30) | 0.86 | 0.63 | $0.068 |

## Changes

- **v1**: four service agents, complaints, coordinator. Problem: 7 finished reports were lost because they were rejected on the last turn; evidence often showed normal operation. The code of v1 and v2 was not committed.
- **v2**: a report is never lost because of bad evidence, extra turns to fix errors, baseline samples are not accepted as evidence. Problem: on `db_slow` the gateway blamed itself, because slow upstream calls were still successful, and the coordinator believed it.
- **v3**: agents compare their latency with upstream and database latency; code attaches measured numbers to every report, and the coordinator trusts them over the agent's words. Remaining miss: EXP-020, `high_latency` named `memory_leak` (v1 and v2 had it right). Known weakness: evidence recall; on slow services the agents often cite side effects (pool usage, goroutines) instead of slow log lines. Frozen for the 140 test incidents, commit `31d0b3a`.

## Final: 140 test incidents

Run `real_20261222T203943678376Z`, v3 frozen, run once. The single agent's answers come from the cache (same model and effort).

| Method | Service correct | Fault type correct | Fault type, cascade (40) | Evidence precision / recall | Cost per incident | Median time |
|---|---|---|---|---|---|---|
| single agent | 136/140 (97.1%) | 128/140 (91.4%) | 33/40 | 0.92 / 0.79 | $0.023 | 15 s |
| multi-agent | 138/140 (98.6%) | 128/140 (91.4%) | 32/40 | 0.94 / 0.76 | $0.072 | 25 s |

- **No significant accuracy difference.** Service: only the multi-agent is right in 3 incidents, only the single agent in 1 (exact McNemar p = 0.63). Fault type: 3 against 3 (p = 1).
- **The multi-agent costs about 3.1 times more** and is about 1.6 times slower.
- **Shared weakness: `db_slow`.** 10 of the 12 multi-agent fault type misses are `db_slow` named `db_pool_exhaustion`; 9 of the 12 incidents are missed by both methods.
- All 140 runs ended `ok`, no lost reports. Messages: 560 reports, 179 complaints, 154 replies, 9 coordinator questions.

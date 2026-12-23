# Dataset quality report

Source: `data_real`. Generated automatically (`tools/quality_report.py`).

## 1. Summary

| Indicator | Value |
|---|---|
| Experiments | 170 |
| Logs | 2,814,499 |
| Metric points | 6,835,408 |
| Total records | 9,649,907 (1M+ target: met) |
| Logs per experiment (min–max) | 7795–19431 |
| Quality checks | 20 of 20 passed |
| Raw JSONL size | 2.1 GB |
| Parquet size | 43.6 MB |
| telemetry.duckdb size | 134.8 MB |

## 2. Quality checks

|  | Check | Result |
|---|---|---|
| OK | dataset size | logs=2814499 metrics=6835408 total=9649907 (required >= 1000000), experiments=170 |
| OK | record_id is unique | duplicates: 0 |
| OK | required log fields | rows with NULL: 0 |
| OK | record_id format | rows with wrong prefix: 0 |
| OK | request_id outside lifecycle | rows without request_id: 0 |
| OK | service values in logs | unknown: 0 |
| OK | all 4 services present in every experiment log | missing: [] |
| OK | every experiment has ground truth | without ground truth: [] |
| OK | every experiment has metrics | without metrics: [] |
| OK | logs within the experiment window | outside window: 0 |
| OK | metrics within the experiment window | outside window: 0 |
| OK | crash: metric gaps, not zeros | ok, crash experiments: 26 |
| OK | counters are monotonic (except restarts after crash) | value drops: 47 (allowed only after a crash restart, crash experiments: 26) |
| OK | labels: JSON with sorted keys | non-canonical: 0 [] |
| OK | docker stats: no zeros from stopped containers | rows with zero memory: 0 (zero CPU in an idle container is allowed) |
| OK | postgres has no logs | rows: 0 |
| OK | crash: the failed service has up=0 | up=0 rows: 1560 |
| OK | methods database has no ground truth | tables: ['logs', 'metrics', 'windows'] |
| OK | evidence_records point to existing records | total reference records: 178313, broken: 0 [] |
| OK | completeness and usability per manifest | {'ok': True, 'expected_experiments': 170, 'ground_truth_experiments': 170, 'logs': 2814499, 'metrics': 6835408, 'errors': []} |

All checks passed.

## 3. Composition by fault type

| Split | Fault type | Experiments | Logs | Metrics | Reference records |
|---|---|---|---|---|---|
| cascade | crash | 8 | 110865 | 285541 | 10625 |
| cascade | db_pool_exhaustion | 8 | 132234 | 329414 | 10522 |
| cascade | db_slow | 8 | 134838 | 334131 | 15498 |
| cascade | error_rate | 8 | 133942 | 326351 | 13174 |
| cascade | high_latency | 8 | 142235 | 327997 | 21154 |
| single | cpu_hog | 15 | 264717 | 624786 | 809 |
| single | crash | 14 | 169246 | 502479 | 12301 |
| single | db_pool_exhaustion | 14 | 231592 | 571544 | 15223 |
| single | db_slow | 15 | 267796 | 611439 | 25847 |
| single | error_rate | 14 | 225443 | 570024 | 9546 |
| single | high_latency | 14 | 249882 | 573293 | 17351 |
| single | memory_leak | 14 | 249713 | 576794 | 31 |
| tuning | cpu_hog | 4 | 71681 | 165190 | 223 |
| tuning | crash | 4 | 46275 | 139287 | 3213 |
| tuning | db_pool_exhaustion | 4 | 68122 | 163923 | 4024 |
| tuning | db_slow | 5 | 89341 | 205336 | 8820 |
| tuning | error_rate | 5 | 83176 | 204775 | 2970 |
| tuning | high_latency | 4 | 71990 | 162048 | 7009 |
| tuning | memory_leak | 4 | 71411 | 161056 | 10 |

## 4. Root cause coverage

| Root cause service | Experiments |
|---|---|
| gateway | 23 |
| inventory | 55 |
| orders | 36 |
| payments | 56 |

## 5. Logs by service and event

| Service | http_request | upstream_call | db_query | lifecycle | Total |
|---|---|---|---|---|---|
| gateway | 352754 | 370113 | 0 | 8 | 722875 |
| inventory | 292785 | 0 | 662145 | 18 | 954948 |
| orders | 172899 | 218737 | 305116 | 8 | 696760 |
| payments | 97006 | 0 | 342892 | 18 | 439916 |

Log levels: info=2545326, error=224814, warn=44359


upstream_call and db_query outcomes: ok=1749221, http_error=67752, pool_timeout=34854, conn_refused=26131, timeout=21044, conn_reset=1

## 6. Metrics

| Metric | Points | Services |
|---|---|---|
| http_request_duration_seconds_bucket | 1871922 | 4 |
| db_query_duration_seconds_bucket | 1860222 | 3 |
| upstream_request_duration_seconds_bucket | 941824 | 2 |
| http_requests_total | 369896 | 4 |
| upstream_requests_total | 217492 | 2 |
| db_queries_total | 191658 | 3 |
| http_request_duration_seconds_count | 143994 | 4 |
| http_request_duration_seconds_sum | 143994 | 4 |
| db_query_duration_seconds_count | 143094 | 3 |
| db_query_duration_seconds_sum | 143094 | 3 |
| up | 73516 | 4 |
| upstream_request_duration_seconds_count | 72448 | 2 |
| upstream_request_duration_seconds_sum | 72448 | 2 |
| process_cpu_seconds_total | 71860 | 4 |
| process_resident_memory_bytes | 71860 | 4 |
| http_inflight_requests | 71860 | 4 |
| go_goroutines | 71860 | 4 |
| db_pool_max_conns | 53745 | 3 |
| db_pool_acquired_conns | 53745 | 3 |
| db_pool_acquire_wait_seconds_total | 53745 | 3 |
| db_pool_idle_conns | 53745 | 3 |
| container_memory_bytes | 43693 | 5 |
| container_cpu_percent | 43693 | 5 |

## 7. Fault visibility in the data

Share of error logs (`outcome` not `ok`, `status` ≥ 500 or `level` not `info`) in the fault window and in warmup. If the fault window has no errors, the fault cannot be found from logs: this is expected for memory leaks and light CPU load, but suspicious for other types.

| Experiment | Split | Type | Root cause | Errors during fault | Errors before fault | Visible in logs |
|---|---|---|---|---|---|---|
| EXP-001 | single | db_pool_exhaustion | inventory | 7166 of 8226 (87.1%) | 0 of 4903 (0.0%) | yes |
| EXP-002 | cascade | error_rate | payments | 1739 of 8795 (19.8%) | 0 of 5410 (0.0%) | yes |
| EXP-003 | cascade | crash | inventory | 3672 of 4593 (79.9%) | 1 of 5146 (0.0%) | yes |
| EXP-004 | tuning | memory_leak | inventory | 0 of 9988 (0.0%) | 0 of 5542 (0.0%) | no |
| EXP-005 | single | high_latency | inventory | 0 of 10179 (0.0%) | 0 of 5307 (0.0%) | no |
| EXP-006 | single | db_pool_exhaustion | orders | 2304 of 9214 (25.0%) | 0 of 5139 (0.0%) | yes |
| EXP-007 | single | cpu_hog | gateway | 0 of 10266 (0.0%) | 0 of 5336 (0.0%) | no |
| EXP-008 | single | high_latency | payments | 1712 of 9959 (17.2%) | 0 of 4941 (0.0%) | yes |
| EXP-009 | cascade | high_latency | inventory | 3480 of 9391 (37.1%) | 0 of 5025 (0.0%) | yes |
| EXP-010 | single | crash | inventory | 3595 of 4564 (78.8%) | 10 of 5126 (0.2%) | yes |
| EXP-011 | tuning | error_rate | payments | 590 of 9650 (6.1%) | 0 of 5208 (0.0%) | yes |
| EXP-012 | tuning | db_slow | orders | 0 of 9884 (0.0%) | 0 of 5054 (0.0%) | no |
| EXP-013 | cascade | error_rate | inventory | 2567 of 8794 (29.2%) | 0 of 5238 (0.0%) | yes |
| EXP-014 | single | error_rate | gateway | 378 of 7240 (5.2%) | 0 of 5079 (0.0%) | yes |
| EXP-015 | cascade | crash | payments | 1920 of 7888 (24.3%) | 0 of 5024 (0.0%) | yes |
| EXP-016 | single | db_pool_exhaustion | inventory | 7232 of 8254 (87.6%) | 0 of 5121 (0.0%) | yes |
| EXP-017 | tuning | memory_leak | orders | 0 of 10150 (0.0%) | 0 of 4924 (0.0%) | no |
| EXP-018 | tuning | error_rate | payments | 242 of 10077 (2.4%) | 0 of 5137 (0.0%) | yes |
| EXP-019 | single | db_slow | payments | 0 of 10256 (0.0%) | 0 of 5229 (0.0%) | no |
| EXP-020 | tuning | high_latency | gateway | 0 of 10306 (0.0%) | 0 of 5036 (0.0%) | no |
| EXP-021 | single | db_slow | inventory | 0 of 9884 (0.0%) | 0 of 5285 (0.0%) | no |
| EXP-022 | cascade | db_pool_exhaustion | inventory | 7360 of 8308 (88.6%) | 0 of 5565 (0.0%) | yes |
| EXP-023 | cascade | db_slow | payments | 377 of 11589 (3.3%) | 0 of 5168 (0.0%) | yes |
| EXP-024 | tuning | high_latency | payments | 1710 of 9994 (17.1%) | 0 of 4978 (0.0%) | yes |
| EXP-025 | single | memory_leak | orders | 0 of 10541 (0.0%) | 0 of 4744 (0.0%) | no |
| EXP-026 | single | memory_leak | inventory | 0 of 9401 (0.0%) | 0 of 5297 (0.0%) | no |
| EXP-027 | cascade | crash | payments | 1817 of 7703 (23.6%) | 5 of 4990 (0.1%) | yes |
| EXP-028 | single | db_pool_exhaustion | payments | 3006 of 8829 (34.0%) | 0 of 5068 (0.0%) | yes |
| EXP-029 | single | error_rate | payments | 535 of 10001 (5.3%) | 0 of 5127 (0.0%) | yes |
| EXP-030 | cascade | db_pool_exhaustion | inventory | 7284 of 8280 (88.0%) | 0 of 5046 (0.0%) | yes |
| EXP-031 | single | db_pool_exhaustion | inventory | 7377 of 8261 (89.3%) | 0 of 5288 (0.0%) | yes |
| EXP-032 | single | db_slow | payments | 33 of 10078 (0.3%) | 0 of 5165 (0.0%) | no |
| EXP-033 | single | db_slow | orders | 145 of 10263 (1.4%) | 0 of 5280 (0.0%) | yes |
| EXP-034 | single | high_latency | inventory | 3435 of 9436 (36.4%) | 0 of 5105 (0.0%) | yes |
| EXP-035 | single | error_rate | inventory | 1640 of 10004 (16.4%) | 0 of 4895 (0.0%) | yes |
| EXP-036 | cascade | db_pool_exhaustion | inventory | 7216 of 8253 (87.4%) | 0 of 5061 (0.0%) | yes |
| EXP-037 | tuning | db_slow | inventory | 0 of 10130 (0.0%) | 0 of 5269 (0.0%) | no |
| EXP-038 | single | db_slow | orders | 0 of 10173 (0.0%) | 0 of 4719 (0.0%) | no |
| EXP-039 | single | memory_leak | gateway | 0 of 9892 (0.0%) | 0 of 5113 (0.0%) | no |
| EXP-040 | single | crash | orders | 1228 of 3604 (34.1%) | 8 of 4812 (0.2%) | yes |
| EXP-041 | single | cpu_hog | payments | 0 of 10172 (0.0%) | 0 of 5043 (0.0%) | no |
| EXP-042 | tuning | db_pool_exhaustion | orders | 2468 of 9590 (25.7%) | 0 of 5061 (0.0%) | yes |
| EXP-043 | single | db_pool_exhaustion | orders | 2348 of 9372 (25.1%) | 0 of 4848 (0.0%) | yes |
| EXP-044 | tuning | cpu_hog | orders | 0 of 10071 (0.0%) | 0 of 4871 (0.0%) | no |
| EXP-045 | tuning | error_rate | gateway | 400 of 7373 (5.4%) | 0 of 4970 (0.0%) | yes |
| EXP-046 | cascade | error_rate | inventory | 3022 of 8653 (34.9%) | 0 of 4833 (0.0%) | yes |
| EXP-047 | single | db_slow | payments | 0 of 10401 (0.0%) | 0 of 4931 (0.0%) | no |
| EXP-048 | single | db_pool_exhaustion | orders | 2328 of 9351 (24.9%) | 0 of 5177 (0.0%) | yes |
| EXP-049 | tuning | db_slow | orders | 0 of 10130 (0.0%) | 0 of 5096 (0.0%) | no |
| EXP-050 | cascade | db_pool_exhaustion | inventory | 7485 of 8391 (89.2%) | 0 of 5295 (0.0%) | yes |
| EXP-051 | cascade | error_rate | inventory | 4713 of 7532 (62.6%) | 0 of 5178 (0.0%) | yes |
| EXP-052 | single | memory_leak | payments | 0 of 10410 (0.0%) | 0 of 4751 (0.0%) | no |
| EXP-053 | single | high_latency | payments | 0 of 9776 (0.0%) | 0 of 5176 (0.0%) | no |
| EXP-054 | single | memory_leak | gateway | 0 of 10375 (0.0%) | 0 of 5003 (0.0%) | no |
| EXP-055 | cascade | db_slow | payments | 2943 of 9597 (30.7%) | 0 of 5031 (0.0%) | yes |
| EXP-056 | cascade | crash | inventory | 3535 of 4576 (77.3%) | 6 of 5064 (0.1%) | yes |
| EXP-057 | single | cpu_hog | orders | 0 of 9946 (0.0%) | 0 of 5177 (0.0%) | no |
| EXP-058 | single | cpu_hog | gateway | 0 of 9886 (0.0%) | 0 of 5165 (0.0%) | no |
| EXP-059 | single | db_pool_exhaustion | inventory | 7432 of 8364 (88.9%) | 0 of 4748 (0.0%) | yes |
| EXP-060 | cascade | db_slow | inventory | 6107 of 8649 (70.6%) | 0 of 4954 (0.0%) | yes |
| EXP-061 | single | cpu_hog | orders | 0 of 10194 (0.0%) | 0 of 4755 (0.0%) | no |
| EXP-062 | cascade | error_rate | payments | 1429 of 9656 (14.8%) | 0 of 5331 (0.0%) | yes |
| EXP-063 | single | cpu_hog | inventory | 0 of 9954 (0.0%) | 0 of 5036 (0.0%) | no |
| EXP-064 | cascade | db_slow | inventory | 4240 of 7939 (53.4%) | 0 of 4925 (0.0%) | yes |
| EXP-065 | single | error_rate | inventory | 1499 of 10376 (14.4%) | 0 of 4807 (0.0%) | yes |
| EXP-066 | cascade | high_latency | inventory | 3528 of 9608 (36.7%) | 0 of 5045 (0.0%) | yes |
| EXP-067 | single | cpu_hog | payments | 0 of 9771 (0.0%) | 0 of 4743 (0.0%) | no |
| EXP-068 | single | crash | inventory | 3604 of 4604 (78.3%) | 9 of 5079 (0.2%) | yes |
| EXP-069 | single | high_latency | gateway | 0 of 10453 (0.0%) | 0 of 5200 (0.0%) | no |
| EXP-070 | single | high_latency | orders | 0 of 10486 (0.0%) | 0 of 5036 (0.0%) | no |
| EXP-071 | single | error_rate | gateway | 320 of 7866 (4.1%) | 0 of 5113 (0.0%) | yes |
| EXP-072 | single | db_slow | orders | 0 of 9920 (0.0%) | 0 of 5403 (0.0%) | no |
| EXP-073 | single | cpu_hog | orders | 0 of 10258 (0.0%) | 0 of 4907 (0.0%) | no |
| EXP-074 | cascade | db_pool_exhaustion | payments | 3480 of 9440 (36.9%) | 0 of 5052 (0.0%) | yes |
| EXP-075 | single | crash | orders | 1220 of 3596 (33.9%) | 4 of 5245 (0.1%) | yes |
| EXP-076 | single | db_pool_exhaustion | inventory | 7218 of 8200 (88.0%) | 0 of 5337 (0.0%) | yes |
| EXP-077 | single | high_latency | inventory | 0 of 10502 (0.0%) | 0 of 5147 (0.0%) | no |
| EXP-078 | single | memory_leak | payments | 0 of 10779 (0.0%) | 0 of 4966 (0.0%) | no |
| EXP-079 | single | high_latency | inventory | 2987 of 9783 (30.5%) | 0 of 5048 (0.0%) | yes |
| EXP-080 | tuning | memory_leak | payments | 0 of 10223 (0.0%) | 0 of 5104 (0.0%) | no |
| EXP-081 | single | memory_leak | gateway | 0 of 10219 (0.0%) | 0 of 5157 (0.0%) | no |
| EXP-082 | single | db_slow | inventory | 0 of 10375 (0.0%) | 0 of 5128 (0.0%) | no |
| EXP-083 | cascade | high_latency | payments | 1632 of 9655 (16.9%) | 0 of 5311 (0.0%) | yes |
| EXP-084 | single | crash | inventory | 3552 of 4597 (77.3%) | 10 of 5096 (0.2%) | yes |
| EXP-085 | cascade | db_pool_exhaustion | payments | 3039 of 8869 (34.3%) | 0 of 5210 (0.0%) | yes |
| EXP-086 | tuning | error_rate | orders | 498 of 8504 (5.9%) | 0 of 5171 (0.0%) | yes |
| EXP-087 | single | cpu_hog | inventory | 0 of 10271 (0.0%) | 0 of 5411 (0.0%) | no |
| EXP-088 | single | cpu_hog | gateway | 0 of 9963 (0.0%) | 0 of 4889 (0.0%) | no |
| EXP-089 | cascade | db_slow | payments | 2759 of 9781 (28.2%) | 0 of 4956 (0.0%) | yes |
| EXP-090 | single | cpu_hog | gateway | 0 of 10276 (0.0%) | 0 of 4944 (0.0%) | no |
| EXP-091 | single | db_pool_exhaustion | payments | 3240 of 9130 (35.5%) | 0 of 5141 (0.0%) | yes |
| EXP-092 | tuning | db_slow | inventory | 0 of 10123 (0.0%) | 0 of 5301 (0.0%) | no |
| EXP-093 | single | error_rate | payments | 510 of 9992 (5.1%) | 0 of 5041 (0.0%) | yes |
| EXP-094 | single | memory_leak | inventory | 0 of 10079 (0.0%) | 0 of 5168 (0.0%) | no |
| EXP-095 | single | cpu_hog | inventory | 0 of 10263 (0.0%) | 0 of 5110 (0.0%) | no |
| EXP-096 | single | db_pool_exhaustion | payments | 3108 of 8944 (34.7%) | 0 of 4854 (0.0%) | yes |
| EXP-097 | cascade | db_slow | inventory | 4393 of 7917 (55.5%) | 0 of 5181 (0.0%) | yes |
| EXP-098 | single | error_rate | inventory | 2335 of 9414 (24.8%) | 0 of 5029 (0.0%) | yes |
| EXP-099 | cascade | db_slow | payments | 2917 of 9726 (30.0%) | 0 of 5052 (0.0%) | yes |
| EXP-100 | single | crash | inventory | 3630 of 4551 (79.8%) | 10 of 5096 (0.2%) | yes |
| EXP-101 | single | memory_leak | payments | 0 of 10243 (0.0%) | 0 of 4914 (0.0%) | no |
| EXP-102 | cascade | crash | payments | 1723 of 7559 (22.8%) | 7 of 5191 (0.1%) | yes |
| EXP-103 | tuning | cpu_hog | inventory | 0 of 10775 (0.0%) | 0 of 5178 (0.0%) | no |
| EXP-104 | single | crash | gateway | 0 of 0 (—) | 0 of 5036 (0.0%) | no |
| EXP-105 | cascade | db_slow | inventory | 2196 of 8298 (26.5%) | 0 of 5075 (0.0%) | yes |
| EXP-106 | single | cpu_hog | payments | 0 of 10000 (0.0%) | 0 of 5032 (0.0%) | no |
| EXP-107 | cascade | db_pool_exhaustion | payments | 3192 of 9098 (35.1%) | 0 of 5013 (0.0%) | yes |
| EXP-108 | single | crash | gateway | 0 of 1 (0.0%) | 0 of 4918 (0.0%) | no |
| EXP-109 | single | high_latency | orders | 0 of 10539 (0.0%) | 0 of 5061 (0.0%) | no |
| EXP-110 | single | db_slow | inventory | 0 of 10482 (0.0%) | 0 of 4788 (0.0%) | no |
| EXP-111 | single | error_rate | orders | 951 of 7142 (13.3%) | 0 of 5151 (0.0%) | yes |
| EXP-112 | single | high_latency | gateway | 0 of 10397 (0.0%) | 0 of 5063 (0.0%) | no |
| EXP-113 | single | high_latency | orders | 0 of 9998 (0.0%) | 0 of 4956 (0.0%) | no |
| EXP-114 | single | db_slow | inventory | 0 of 9994 (0.0%) | 0 of 5439 (0.0%) | no |
| EXP-115 | tuning | cpu_hog | payments | 0 of 9916 (0.0%) | 0 of 5239 (0.0%) | no |
| EXP-116 | tuning | db_slow | payments | 0 of 10418 (0.0%) | 0 of 5053 (0.0%) | no |
| EXP-117 | cascade | db_pool_exhaustion | payments | 3216 of 9155 (35.1%) | 0 of 5170 (0.0%) | yes |
| EXP-118 | single | db_slow | inventory | 0 of 10187 (0.0%) | 0 of 4984 (0.0%) | no |
| EXP-119 | single | error_rate | payments | 607 of 9886 (6.1%) | 0 of 5011 (0.0%) | yes |
| EXP-120 | tuning | crash | payments | 1761 of 7624 (23.1%) | 1 of 4709 (0.0%) | yes |
| EXP-121 | single | db_slow | payments | 0 of 10142 (0.0%) | 0 of 4880 (0.0%) | no |
| EXP-122 | single | crash | payments | 1929 of 7884 (24.5%) | 1 of 5069 (0.0%) | yes |
| EXP-123 | single | crash | payments | 1640 of 7430 (22.1%) | 5 of 5013 (0.1%) | yes |
| EXP-124 | single | cpu_hog | orders | 0 of 9855 (0.0%) | 0 of 4952 (0.0%) | no |
| EXP-125 | single | high_latency | payments | 0 of 9863 (0.0%) | 0 of 5094 (0.0%) | no |
| EXP-126 | cascade | crash | inventory | 3542 of 4527 (78.2%) | 6 of 4967 (0.1%) | yes |
| EXP-127 | single | db_slow | orders | 0 of 9943 (0.0%) | 0 of 5115 (0.0%) | no |
| EXP-128 | tuning | db_pool_exhaustion | payments | 3414 of 9373 (36.4%) | 0 of 5409 (0.0%) | yes |
| EXP-129 | tuning | crash | inventory | 3601 of 4594 (78.4%) | 6 of 5288 (0.1%) | yes |
| EXP-130 | single | error_rate | payments | 660 of 9986 (6.6%) | 0 of 5373 (0.0%) | yes |
| EXP-131 | tuning | cpu_hog | gateway | 0 of 10325 (0.0%) | 0 of 4900 (0.0%) | no |
| EXP-132 | tuning | high_latency | orders | 0 of 10267 (0.0%) | 0 of 5276 (0.0%) | no |
| EXP-133 | single | db_pool_exhaustion | payments | 3084 of 8955 (34.4%) | 0 of 5077 (0.0%) | yes |
| EXP-134 | single | error_rate | gateway | 639 of 5384 (11.9%) | 0 of 5010 (0.0%) | yes |
| EXP-135 | single | cpu_hog | payments | 0 of 10363 (0.0%) | 0 of 4908 (0.0%) | no |
| EXP-136 | single | crash | gateway | 0 of 1 (0.0%) | 0 of 5483 (0.0%) | no |
| EXP-137 | single | memory_leak | orders | 0 of 10310 (0.0%) | 0 of 5123 (0.0%) | no |
| EXP-138 | tuning | memory_leak | gateway | 0 of 10483 (0.0%) | 0 of 4963 (0.0%) | no |
| EXP-139 | tuning | db_pool_exhaustion | payments | 3336 of 9260 (36.0%) | 0 of 5133 (0.0%) | yes |
| EXP-140 | single | db_pool_exhaustion | orders | 2452 of 9548 (25.7%) | 0 of 5166 (0.0%) | yes |
| EXP-141 | cascade | error_rate | inventory | 2861 of 9166 (31.2%) | 0 of 5105 (0.0%) | yes |
| EXP-142 | cascade | high_latency | payments | 1784 of 10185 (17.5%) | 0 of 5028 (0.0%) | yes |
| EXP-143 | single | db_pool_exhaustion | orders | 2308 of 9313 (24.8%) | 0 of 4986 (0.0%) | yes |
| EXP-144 | single | memory_leak | orders | 0 of 10358 (0.0%) | 0 of 5101 (0.0%) | no |
| EXP-145 | cascade | high_latency | payments | 1939 of 10665 (18.2%) | 0 of 4906 (0.0%) | yes |
| EXP-146 | single | crash | payments | 1649 of 7449 (22.1%) | 1 of 5135 (0.0%) | yes |
| EXP-147 | cascade | high_latency | inventory | 3535 of 9652 (36.6%) | 0 of 4927 (0.0%) | yes |
| EXP-148 | single | crash | payments | 1749 of 7625 (22.9%) | 1 of 4960 (0.0%) | yes |
| EXP-149 | cascade | error_rate | payments | 1321 of 10039 (13.2%) | 0 of 5141 (0.0%) | yes |
| EXP-150 | cascade | error_rate | payments | 1427 of 9441 (15.1%) | 0 of 4824 (0.0%) | yes |
| EXP-151 | single | memory_leak | orders | 0 of 10113 (0.0%) | 0 of 4855 (0.0%) | no |
| EXP-152 | single | memory_leak | gateway | 0 of 10159 (0.0%) | 0 of 4812 (0.0%) | no |
| EXP-153 | single | memory_leak | inventory | 0 of 10009 (0.0%) | 0 of 5202 (0.0%) | no |
| EXP-154 | single | error_rate | orders | 921 of 7273 (12.7%) | 0 of 4980 (0.0%) | yes |
| EXP-155 | tuning | error_rate | inventory | 2159 of 9591 (22.5%) | 0 of 4824 (0.0%) | yes |
| EXP-156 | cascade | high_latency | payments | 1696 of 9882 (17.2%) | 0 of 5175 (0.0%) | yes |
| EXP-157 | single | high_latency | orders | 0 of 10158 (0.0%) | 0 of 4886 (0.0%) | no |
| EXP-158 | tuning | db_pool_exhaustion | inventory | 7245 of 8236 (88.0%) | 0 of 5242 (0.0%) | yes |
| EXP-159 | tuning | high_latency | inventory | 3519 of 9657 (36.4%) | 0 of 5054 (0.0%) | yes |
| EXP-160 | tuning | crash | orders | 1174 of 3640 (32.3%) | 2 of 4902 (0.0%) | yes |
| EXP-161 | single | crash | orders | 1164 of 3653 (31.9%) | 2 of 5390 (0.0%) | yes |
| EXP-162 | cascade | crash | payments | 1834 of 7737 (23.7%) | 1 of 5239 (0.0%) | yes |
| EXP-163 | cascade | crash | inventory | 3602 of 4546 (79.2%) | 1 of 4720 (0.0%) | yes |
| EXP-164 | single | db_slow | orders | 0 of 10104 (0.0%) | 0 of 5195 (0.0%) | no |
| EXP-165 | single | db_slow | payments | 0 of 10694 (0.0%) | 0 of 5082 (0.0%) | no |
| EXP-166 | tuning | crash | gateway | 0 of 1 (0.0%) | 0 of 5242 (0.0%) | no |
| EXP-167 | single | error_rate | gateway | 503 of 6421 (7.8%) | 0 of 5301 (0.0%) | yes |
| EXP-168 | cascade | high_latency | inventory | 3535 of 9446 (37.4%) | 0 of 5152 (0.0%) | yes |
| EXP-169 | single | high_latency | gateway | 0 of 9816 (0.0%) | 0 of 5023 (0.0%) | no |
| EXP-170 | single | error_rate | orders | 861 of 7378 (11.7%) | 0 of 5000 (0.0%) | yes |

## 8. Ground truth and reference records

Experiments without reference records: 0 of 170.

| Experiment | Type | Split | Reference records |
|---|---|---|---|
| EXP-001 | db_pool_exhaustion | single | 1863 |
| EXP-002 | error_rate | cascade | 1040 |
| EXP-003 | crash | cascade | 1950 |
| EXP-004 | memory_leak | tuning | 2 |
| EXP-005 | high_latency | single | 971 |
| EXP-006 | db_pool_exhaustion | single | 579 |
| EXP-007 | cpu_hog | single | 67 |
| EXP-008 | high_latency | single | 1398 |
| EXP-009 | high_latency | cascade | 3836 |
| EXP-010 | crash | single | 1928 |
| EXP-011 | error_rate | tuning | 404 |
| EXP-012 | db_slow | tuning | 1253 |
| EXP-013 | error_rate | cascade | 1906 |
| EXP-014 | error_rate | single | 378 |
| EXP-015 | crash | cascade | 771 |
| EXP-016 | db_pool_exhaustion | single | 1883 |
| EXP-017 | memory_leak | tuning | 5 |
| EXP-018 | error_rate | tuning | 194 |
| EXP-019 | db_slow | single | 1452 |
| EXP-020 | high_latency | tuning | 1200 |
| EXP-021 | db_slow | single | 2329 |
| EXP-022 | db_pool_exhaustion | cascade | 1914 |
| EXP-023 | db_slow | cascade | 1907 |
| EXP-024 | high_latency | tuning | 1392 |
| EXP-025 | memory_leak | single | 1 |
| EXP-026 | memory_leak | single | 2 |
| EXP-027 | crash | cascade | 730 |
| EXP-028 | db_pool_exhaustion | single | 673 |
| EXP-029 | error_rate | single | 394 |
| EXP-030 | db_pool_exhaustion | cascade | 1887 |
| EXP-031 | db_pool_exhaustion | single | 1921 |
| EXP-032 | db_slow | single | 1406 |
| EXP-033 | db_slow | single | 1307 |
| EXP-034 | high_latency | single | 3798 |
| EXP-035 | error_rate | single | 1296 |
| EXP-036 | db_pool_exhaustion | cascade | 1878 |
| EXP-037 | db_slow | tuning | 2389 |
| EXP-038 | db_slow | single | 1304 |
| EXP-039 | memory_leak | single | 2 |
| EXP-040 | crash | single | 616 |
| EXP-041 | cpu_hog | single | 40 |
| EXP-042 | db_pool_exhaustion | tuning | 619 |
| EXP-043 | db_pool_exhaustion | single | 588 |
| EXP-044 | cpu_hog | tuning | 66 |
| EXP-045 | error_rate | tuning | 400 |
| EXP-046 | error_rate | cascade | 2200 |
| EXP-047 | db_slow | single | 1487 |
| EXP-048 | db_pool_exhaustion | single | 588 |
| EXP-049 | db_slow | tuning | 1303 |
| EXP-050 | db_pool_exhaustion | cascade | 1942 |
| EXP-051 | error_rate | cascade | 3320 |
| EXP-052 | memory_leak | single | 2 |
| EXP-053 | high_latency | single | 332 |
| EXP-054 | memory_leak | single | 3 |
| EXP-055 | db_slow | cascade | 1296 |
| EXP-056 | crash | cascade | 1892 |
| EXP-057 | cpu_hog | single | 78 |
| EXP-058 | cpu_hog | single | 36 |
| EXP-059 | db_pool_exhaustion | single | 1923 |
| EXP-060 | db_slow | cascade | 2323 |
| EXP-061 | cpu_hog | single | 56 |
| EXP-062 | error_rate | cascade | 892 |
| EXP-063 | cpu_hog | single | 51 |
| EXP-064 | db_slow | cascade | 2268 |
| EXP-065 | error_rate | single | 1192 |
| EXP-066 | high_latency | cascade | 3850 |
| EXP-067 | cpu_hog | single | 54 |
| EXP-068 | crash | single | 1917 |
| EXP-069 | high_latency | single | 1200 |
| EXP-070 | high_latency | single | 599 |
| EXP-071 | error_rate | single | 320 |
| EXP-072 | db_slow | single | 1288 |
| EXP-073 | cpu_hog | single | 65 |
| EXP-074 | db_pool_exhaustion | cascade | 780 |
| EXP-075 | crash | single | 612 |
| EXP-076 | db_pool_exhaustion | single | 1894 |
| EXP-077 | high_latency | single | 938 |
| EXP-078 | memory_leak | single | 2 |
| EXP-079 | high_latency | single | 3553 |
| EXP-080 | memory_leak | tuning | 2 |
| EXP-081 | memory_leak | single | 2 |
| EXP-082 | db_slow | single | 2451 |
| EXP-083 | high_latency | cascade | 1334 |
| EXP-084 | crash | single | 1892 |
| EXP-085 | db_pool_exhaustion | cascade | 681 |
| EXP-086 | error_rate | tuning | 332 |
| EXP-087 | cpu_hog | single | 43 |
| EXP-088 | cpu_hog | single | 29 |
| EXP-089 | db_slow | cascade | 1481 |
| EXP-090 | cpu_hog | single | 43 |
| EXP-091 | db_pool_exhaustion | single | 726 |
| EXP-092 | db_slow | tuning | 2376 |
| EXP-093 | error_rate | single | 354 |
| EXP-094 | memory_leak | single | 1 |
| EXP-095 | cpu_hog | single | 71 |
| EXP-096 | db_pool_exhaustion | single | 697 |
| EXP-097 | db_slow | cascade | 2186 |
| EXP-098 | error_rate | single | 1780 |
| EXP-099 | db_slow | cascade | 1348 |
| EXP-100 | crash | single | 1953 |
| EXP-101 | memory_leak | single | 1 |
| EXP-102 | crash | cascade | 690 |
| EXP-103 | cpu_hog | tuning | 62 |
| EXP-104 | crash | single | 2 |
| EXP-105 | db_slow | cascade | 2689 |
| EXP-106 | cpu_hog | single | 55 |
| EXP-107 | db_pool_exhaustion | cascade | 719 |
| EXP-108 | crash | single | 2 |
| EXP-109 | high_latency | single | 617 |
| EXP-110 | db_slow | single | 2475 |
| EXP-111 | error_rate | single | 634 |
| EXP-112 | high_latency | single | 1200 |
| EXP-113 | high_latency | single | 605 |
| EXP-114 | db_slow | single | 2336 |
| EXP-115 | cpu_hog | tuning | 48 |
| EXP-116 | db_slow | tuning | 1499 |
| EXP-117 | db_pool_exhaustion | cascade | 721 |
| EXP-118 | db_slow | single | 2409 |
| EXP-119 | error_rate | single | 424 |
| EXP-120 | crash | tuning | 707 |
| EXP-121 | db_slow | single | 1415 |
| EXP-122 | crash | single | 773 |
| EXP-123 | crash | single | 658 |
| EXP-124 | cpu_hog | single | 61 |
| EXP-125 | high_latency | single | 336 |
| EXP-126 | crash | cascade | 1918 |
| EXP-127 | db_slow | single | 1289 |
| EXP-128 | db_pool_exhaustion | tuning | 763 |
| EXP-129 | crash | tuning | 1915 |
| EXP-130 | error_rate | single | 444 |
| EXP-131 | cpu_hog | tuning | 47 |
| EXP-132 | high_latency | tuning | 599 |
| EXP-133 | db_pool_exhaustion | single | 692 |
| EXP-134 | error_rate | single | 639 |
| EXP-135 | cpu_hog | single | 60 |
| EXP-136 | crash | single | 2 |
| EXP-137 | memory_leak | single | 2 |
| EXP-138 | memory_leak | tuning | 1 |
| EXP-139 | db_pool_exhaustion | tuning | 747 |
| EXP-140 | db_pool_exhaustion | single | 616 |
| EXP-141 | error_rate | cascade | 2106 |
| EXP-142 | high_latency | cascade | 1450 |
| EXP-143 | db_pool_exhaustion | single | 580 |
| EXP-144 | memory_leak | single | 3 |
| EXP-145 | high_latency | cascade | 1598 |
| EXP-146 | crash | single | 661 |
| EXP-147 | high_latency | cascade | 3822 |
| EXP-148 | crash | single | 701 |
| EXP-149 | error_rate | cascade | 832 |
| EXP-150 | error_rate | cascade | 878 |
| EXP-151 | memory_leak | single | 5 |
| EXP-152 | memory_leak | single | 3 |
| EXP-153 | memory_leak | single | 2 |
| EXP-154 | error_rate | single | 614 |
| EXP-155 | error_rate | tuning | 1640 |
| EXP-156 | high_latency | cascade | 1384 |
| EXP-157 | high_latency | single | 605 |
| EXP-158 | db_pool_exhaustion | tuning | 1895 |
| EXP-159 | high_latency | tuning | 3818 |
| EXP-160 | crash | tuning | 589 |
| EXP-161 | crash | single | 584 |
| EXP-162 | crash | cascade | 735 |
| EXP-163 | crash | cascade | 1939 |
| EXP-164 | db_slow | single | 1332 |
| EXP-165 | db_slow | single | 1567 |
| EXP-166 | crash | tuning | 2 |
| EXP-167 | error_rate | single | 503 |
| EXP-168 | high_latency | cascade | 3880 |
| EXP-169 | high_latency | single | 1199 |
| EXP-170 | error_rate | single | 574 |

## 9. Windows for methods

Windows: 170. Window length, s: min 86, mean 93, max 100. Margin 20–28 s before the fault and 5–12 s after, random but deterministic by experiment ID. The methods database contains only the logs, metrics and windows tables.

## 10. Collector statistics

Reports: 170. Totals over all services and experiments:

| Counter | Value |
|---|---|
| duplicates_skipped | 26 |
| filtered_out_metric_lines | 3233700 |
| log_records | 2814499 |
| malformed_metric_lines | 0 |
| metric_rows | 6748022 |
| reconnects | 26 |
| schema_errors | 0 |
| scrapes_failed | 1656 |
| scrapes_ok | 71860 |
| skipped_nan_inf | 0 |
| unparsed_lines | 0 |

No contract violations: no unparsed lines, schema errors or malformed metrics.

Log reconnects (container restarts, crash): 26, duplicates skipped: 26, failed scrapes (`up=0`): 1656.

## 11. Known limitations

- Container metrics (`container_cpu_percent`, `container_memory_bytes`) come from `docker stats` about every 2–2.5 s, other metrics every second.
- During a crash there are no metrics at all (except `up=0`); this is not a collection error.
- postgres has no logs, only container metrics.
- `record_id` is assigned by the collector from line order in the service log, so it is stable only within one collection.

# Отчёт о качестве датасета

Источник: `data_real`. Построен автоматически (`tools/quality_report.py`).

## 1. Итог

| Показатель | Значение |
|---|---|
| Экспериментов | 170 |
| Логов | 2 814 499 |
| Точек метрик | 6 835 408 |
| Всего записей | 9 649 907 (цель 1M+: достигнута) |
| Логов на эксперимент (мин–макс) | 7795–19431 |
| Проверки качества | 20 из 20 пройдены |
| Размер сырых JSONL | 2.1 ГБ |
| Размер Parquet | 43.6 МБ |
| Размер telemetry.duckdb | 134.8 МБ |

## 2. Проверки качества

|  | Проверка | Результат |
|---|---|---|
| OK | объём датасета | logs=2814499 metrics=6835408 всего=9649907 (нужно >= 1000000), экспериментов=170 |
| OK | record_id уникален | дублей: 0 |
| OK | обязательные поля логов | строк с NULL: 0 |
| OK | формат record_id | строк с неверным префиксом: 0 |
| OK | request_id вне lifecycle | строк без request_id: 0 |
| OK | значения service в логах | неизвестных: 0 |
| OK | все 4 сервиса есть в логах каждого эксперимента | пропущено: [] |
| OK | у каждого эксперимента есть ground truth | без ground truth: [] |
| OK | у каждого эксперимента есть метрики | без метрик: [] |
| OK | логи внутри окна эксперимента | вне окна: 0 |
| OK | метрики внутри окна эксперимента | вне окна: 0 |
| OK | crash: пропуски метрик, а не нули | ок, crash-экспериментов: 26 |
| OK | счётчики монотонны (кроме рестартов после crash) | падений значения: 47 (допустимо только после рестарта crash, экспериментов crash: 26) |
| OK | labels: JSON с отсортированными ключами | неканоничных: 0 [] |
| OK | docker stats: нет нулей остановленных контейнеров | строк с нулевой памятью: 0 (нулевой CPU у простаивающего контейнера допустим) |
| OK | у postgres нет логов | строк: 0 |
| OK | crash: у упавшего сервиса есть up=0 | строк up=0: 1560 |
| OK | БД методов без ground truth | таблицы: ['logs', 'metrics', 'windows'] |
| OK | evidence_records ссылаются на существующие записи | всего эталонных записей: 178313, битых: 0 [] |
| OK | полнота и пригодность по manifest | {'ok': True, 'expected_experiments': 170, 'ground_truth_experiments': 170, 'logs': 2814499, 'metrics': 6835408, 'errors': []} |

Все проверки пройдены.

## 3. Состав по типам неисправностей

| Split | Тип неисправности | Экспериментов | Логов | Метрик | Эталонных записей |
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

## 4. Покрытие корневых причин

| Сервис-причина | Экспериментов |
|---|---|
| gateway | 23 |
| inventory | 55 |
| orders | 36 |
| payments | 56 |

## 5. Логи по сервисам и событиям

| Сервис | http_request | upstream_call | db_query | lifecycle | Всего |
|---|---|---|---|---|---|
| gateway | 352754 | 370113 | 0 | 8 | 722875 |
| inventory | 292785 | 0 | 662145 | 18 | 954948 |
| orders | 172899 | 218737 | 305116 | 8 | 696760 |
| payments | 97006 | 0 | 342892 | 18 | 439916 |

Уровни логов: info=2545326, error=224814, warn=44359


Исходы upstream_call и db_query: ok=1749221, http_error=67752, pool_timeout=34854, conn_refused=26131, timeout=21044, conn_reset=1

## 6. Метрики

| Метрика | Точек | Сервисов |
|---|---|---|
| http_request_duration_seconds_bucket | 1871922 | 4 |
| db_query_duration_seconds_bucket | 1860222 | 3 |
| upstream_request_duration_seconds_bucket | 941824 | 2 |
| http_requests_total | 369896 | 4 |
| upstream_requests_total | 217492 | 2 |
| db_queries_total | 191658 | 3 |
| http_request_duration_seconds_count | 143994 | 4 |
| http_request_duration_seconds_sum | 143994 | 4 |
| db_query_duration_seconds_sum | 143094 | 3 |
| db_query_duration_seconds_count | 143094 | 3 |
| up | 73516 | 4 |
| upstream_request_duration_seconds_sum | 72448 | 2 |
| upstream_request_duration_seconds_count | 72448 | 2 |
| process_cpu_seconds_total | 71860 | 4 |
| go_goroutines | 71860 | 4 |
| process_resident_memory_bytes | 71860 | 4 |
| http_inflight_requests | 71860 | 4 |
| db_pool_idle_conns | 53745 | 3 |
| db_pool_max_conns | 53745 | 3 |
| db_pool_acquired_conns | 53745 | 3 |
| db_pool_acquire_wait_seconds_total | 53745 | 3 |
| container_memory_bytes | 43693 | 5 |
| container_cpu_percent | 43693 | 5 |

## 7. Видимость неисправности в данных

Доля логов с ошибкой (`outcome` не `ok`, `status` ≥ 500 или `level` не `info`) в окне неисправности и в прогреве. Если в окне неисправности ошибок нет, по логам её не найти: это нормально для утечек памяти и слабой нагрузки на CPU, но подозрительно для остальных типов.

| Эксперимент | Split | Тип | Причина | Ошибок в сбое | Ошибок до сбоя | Заметно по логам |
|---|---|---|---|---|---|---|
| EXP-001 | single | db_pool_exhaustion | inventory | 7166 из 8226 (87.1%) | 0 из 4903 (0.0%) | да |
| EXP-002 | cascade | error_rate | payments | 1739 из 8795 (19.8%) | 0 из 5410 (0.0%) | да |
| EXP-003 | cascade | crash | inventory | 3672 из 4593 (79.9%) | 1 из 5146 (0.0%) | да |
| EXP-004 | tuning | memory_leak | inventory | 0 из 9988 (0.0%) | 0 из 5542 (0.0%) | нет |
| EXP-005 | single | high_latency | inventory | 0 из 10179 (0.0%) | 0 из 5307 (0.0%) | нет |
| EXP-006 | single | db_pool_exhaustion | orders | 2304 из 9214 (25.0%) | 0 из 5139 (0.0%) | да |
| EXP-007 | single | cpu_hog | gateway | 0 из 10266 (0.0%) | 0 из 5336 (0.0%) | нет |
| EXP-008 | single | high_latency | payments | 1712 из 9959 (17.2%) | 0 из 4941 (0.0%) | да |
| EXP-009 | cascade | high_latency | inventory | 3480 из 9391 (37.1%) | 0 из 5025 (0.0%) | да |
| EXP-010 | single | crash | inventory | 3595 из 4564 (78.8%) | 10 из 5126 (0.2%) | да |
| EXP-011 | tuning | error_rate | payments | 590 из 9650 (6.1%) | 0 из 5208 (0.0%) | да |
| EXP-012 | tuning | db_slow | orders | 0 из 9884 (0.0%) | 0 из 5054 (0.0%) | нет |
| EXP-013 | cascade | error_rate | inventory | 2567 из 8794 (29.2%) | 0 из 5238 (0.0%) | да |
| EXP-014 | single | error_rate | gateway | 378 из 7240 (5.2%) | 0 из 5079 (0.0%) | да |
| EXP-015 | cascade | crash | payments | 1920 из 7888 (24.3%) | 0 из 5024 (0.0%) | да |
| EXP-016 | single | db_pool_exhaustion | inventory | 7232 из 8254 (87.6%) | 0 из 5121 (0.0%) | да |
| EXP-017 | tuning | memory_leak | orders | 0 из 10150 (0.0%) | 0 из 4924 (0.0%) | нет |
| EXP-018 | tuning | error_rate | payments | 242 из 10077 (2.4%) | 0 из 5137 (0.0%) | да |
| EXP-019 | single | db_slow | payments | 0 из 10256 (0.0%) | 0 из 5229 (0.0%) | нет |
| EXP-020 | tuning | high_latency | gateway | 0 из 10306 (0.0%) | 0 из 5036 (0.0%) | нет |
| EXP-021 | single | db_slow | inventory | 0 из 9884 (0.0%) | 0 из 5285 (0.0%) | нет |
| EXP-022 | cascade | db_pool_exhaustion | inventory | 7360 из 8308 (88.6%) | 0 из 5565 (0.0%) | да |
| EXP-023 | cascade | db_slow | payments | 377 из 11589 (3.3%) | 0 из 5168 (0.0%) | да |
| EXP-024 | tuning | high_latency | payments | 1710 из 9994 (17.1%) | 0 из 4978 (0.0%) | да |
| EXP-025 | single | memory_leak | orders | 0 из 10541 (0.0%) | 0 из 4744 (0.0%) | нет |
| EXP-026 | single | memory_leak | inventory | 0 из 9401 (0.0%) | 0 из 5297 (0.0%) | нет |
| EXP-027 | cascade | crash | payments | 1817 из 7703 (23.6%) | 5 из 4990 (0.1%) | да |
| EXP-028 | single | db_pool_exhaustion | payments | 3006 из 8829 (34.0%) | 0 из 5068 (0.0%) | да |
| EXP-029 | single | error_rate | payments | 535 из 10001 (5.3%) | 0 из 5127 (0.0%) | да |
| EXP-030 | cascade | db_pool_exhaustion | inventory | 7284 из 8280 (88.0%) | 0 из 5046 (0.0%) | да |
| EXP-031 | single | db_pool_exhaustion | inventory | 7377 из 8261 (89.3%) | 0 из 5288 (0.0%) | да |
| EXP-032 | single | db_slow | payments | 33 из 10078 (0.3%) | 0 из 5165 (0.0%) | нет |
| EXP-033 | single | db_slow | orders | 145 из 10263 (1.4%) | 0 из 5280 (0.0%) | да |
| EXP-034 | single | high_latency | inventory | 3435 из 9436 (36.4%) | 0 из 5105 (0.0%) | да |
| EXP-035 | single | error_rate | inventory | 1640 из 10004 (16.4%) | 0 из 4895 (0.0%) | да |
| EXP-036 | cascade | db_pool_exhaustion | inventory | 7216 из 8253 (87.4%) | 0 из 5061 (0.0%) | да |
| EXP-037 | tuning | db_slow | inventory | 0 из 10130 (0.0%) | 0 из 5269 (0.0%) | нет |
| EXP-038 | single | db_slow | orders | 0 из 10173 (0.0%) | 0 из 4719 (0.0%) | нет |
| EXP-039 | single | memory_leak | gateway | 0 из 9892 (0.0%) | 0 из 5113 (0.0%) | нет |
| EXP-040 | single | crash | orders | 1228 из 3604 (34.1%) | 8 из 4812 (0.2%) | да |
| EXP-041 | single | cpu_hog | payments | 0 из 10172 (0.0%) | 0 из 5043 (0.0%) | нет |
| EXP-042 | tuning | db_pool_exhaustion | orders | 2468 из 9590 (25.7%) | 0 из 5061 (0.0%) | да |
| EXP-043 | single | db_pool_exhaustion | orders | 2348 из 9372 (25.1%) | 0 из 4848 (0.0%) | да |
| EXP-044 | tuning | cpu_hog | orders | 0 из 10071 (0.0%) | 0 из 4871 (0.0%) | нет |
| EXP-045 | tuning | error_rate | gateway | 400 из 7373 (5.4%) | 0 из 4970 (0.0%) | да |
| EXP-046 | cascade | error_rate | inventory | 3022 из 8653 (34.9%) | 0 из 4833 (0.0%) | да |
| EXP-047 | single | db_slow | payments | 0 из 10401 (0.0%) | 0 из 4931 (0.0%) | нет |
| EXP-048 | single | db_pool_exhaustion | orders | 2328 из 9351 (24.9%) | 0 из 5177 (0.0%) | да |
| EXP-049 | tuning | db_slow | orders | 0 из 10130 (0.0%) | 0 из 5096 (0.0%) | нет |
| EXP-050 | cascade | db_pool_exhaustion | inventory | 7485 из 8391 (89.2%) | 0 из 5295 (0.0%) | да |
| EXP-051 | cascade | error_rate | inventory | 4713 из 7532 (62.6%) | 0 из 5178 (0.0%) | да |
| EXP-052 | single | memory_leak | payments | 0 из 10410 (0.0%) | 0 из 4751 (0.0%) | нет |
| EXP-053 | single | high_latency | payments | 0 из 9776 (0.0%) | 0 из 5176 (0.0%) | нет |
| EXP-054 | single | memory_leak | gateway | 0 из 10375 (0.0%) | 0 из 5003 (0.0%) | нет |
| EXP-055 | cascade | db_slow | payments | 2943 из 9597 (30.7%) | 0 из 5031 (0.0%) | да |
| EXP-056 | cascade | crash | inventory | 3535 из 4576 (77.3%) | 6 из 5064 (0.1%) | да |
| EXP-057 | single | cpu_hog | orders | 0 из 9946 (0.0%) | 0 из 5177 (0.0%) | нет |
| EXP-058 | single | cpu_hog | gateway | 0 из 9886 (0.0%) | 0 из 5165 (0.0%) | нет |
| EXP-059 | single | db_pool_exhaustion | inventory | 7432 из 8364 (88.9%) | 0 из 4748 (0.0%) | да |
| EXP-060 | cascade | db_slow | inventory | 6107 из 8649 (70.6%) | 0 из 4954 (0.0%) | да |
| EXP-061 | single | cpu_hog | orders | 0 из 10194 (0.0%) | 0 из 4755 (0.0%) | нет |
| EXP-062 | cascade | error_rate | payments | 1429 из 9656 (14.8%) | 0 из 5331 (0.0%) | да |
| EXP-063 | single | cpu_hog | inventory | 0 из 9954 (0.0%) | 0 из 5036 (0.0%) | нет |
| EXP-064 | cascade | db_slow | inventory | 4240 из 7939 (53.4%) | 0 из 4925 (0.0%) | да |
| EXP-065 | single | error_rate | inventory | 1499 из 10376 (14.4%) | 0 из 4807 (0.0%) | да |
| EXP-066 | cascade | high_latency | inventory | 3528 из 9608 (36.7%) | 0 из 5045 (0.0%) | да |
| EXP-067 | single | cpu_hog | payments | 0 из 9771 (0.0%) | 0 из 4743 (0.0%) | нет |
| EXP-068 | single | crash | inventory | 3604 из 4604 (78.3%) | 9 из 5079 (0.2%) | да |
| EXP-069 | single | high_latency | gateway | 0 из 10453 (0.0%) | 0 из 5200 (0.0%) | нет |
| EXP-070 | single | high_latency | orders | 0 из 10486 (0.0%) | 0 из 5036 (0.0%) | нет |
| EXP-071 | single | error_rate | gateway | 320 из 7866 (4.1%) | 0 из 5113 (0.0%) | да |
| EXP-072 | single | db_slow | orders | 0 из 9920 (0.0%) | 0 из 5403 (0.0%) | нет |
| EXP-073 | single | cpu_hog | orders | 0 из 10258 (0.0%) | 0 из 4907 (0.0%) | нет |
| EXP-074 | cascade | db_pool_exhaustion | payments | 3480 из 9440 (36.9%) | 0 из 5052 (0.0%) | да |
| EXP-075 | single | crash | orders | 1220 из 3596 (33.9%) | 4 из 5245 (0.1%) | да |
| EXP-076 | single | db_pool_exhaustion | inventory | 7218 из 8200 (88.0%) | 0 из 5337 (0.0%) | да |
| EXP-077 | single | high_latency | inventory | 0 из 10502 (0.0%) | 0 из 5147 (0.0%) | нет |
| EXP-078 | single | memory_leak | payments | 0 из 10779 (0.0%) | 0 из 4966 (0.0%) | нет |
| EXP-079 | single | high_latency | inventory | 2987 из 9783 (30.5%) | 0 из 5048 (0.0%) | да |
| EXP-080 | tuning | memory_leak | payments | 0 из 10223 (0.0%) | 0 из 5104 (0.0%) | нет |
| EXP-081 | single | memory_leak | gateway | 0 из 10219 (0.0%) | 0 из 5157 (0.0%) | нет |
| EXP-082 | single | db_slow | inventory | 0 из 10375 (0.0%) | 0 из 5128 (0.0%) | нет |
| EXP-083 | cascade | high_latency | payments | 1632 из 9655 (16.9%) | 0 из 5311 (0.0%) | да |
| EXP-084 | single | crash | inventory | 3552 из 4597 (77.3%) | 10 из 5096 (0.2%) | да |
| EXP-085 | cascade | db_pool_exhaustion | payments | 3039 из 8869 (34.3%) | 0 из 5210 (0.0%) | да |
| EXP-086 | tuning | error_rate | orders | 498 из 8504 (5.9%) | 0 из 5171 (0.0%) | да |
| EXP-087 | single | cpu_hog | inventory | 0 из 10271 (0.0%) | 0 из 5411 (0.0%) | нет |
| EXP-088 | single | cpu_hog | gateway | 0 из 9963 (0.0%) | 0 из 4889 (0.0%) | нет |
| EXP-089 | cascade | db_slow | payments | 2759 из 9781 (28.2%) | 0 из 4956 (0.0%) | да |
| EXP-090 | single | cpu_hog | gateway | 0 из 10276 (0.0%) | 0 из 4944 (0.0%) | нет |
| EXP-091 | single | db_pool_exhaustion | payments | 3240 из 9130 (35.5%) | 0 из 5141 (0.0%) | да |
| EXP-092 | tuning | db_slow | inventory | 0 из 10123 (0.0%) | 0 из 5301 (0.0%) | нет |
| EXP-093 | single | error_rate | payments | 510 из 9992 (5.1%) | 0 из 5041 (0.0%) | да |
| EXP-094 | single | memory_leak | inventory | 0 из 10079 (0.0%) | 0 из 5168 (0.0%) | нет |
| EXP-095 | single | cpu_hog | inventory | 0 из 10263 (0.0%) | 0 из 5110 (0.0%) | нет |
| EXP-096 | single | db_pool_exhaustion | payments | 3108 из 8944 (34.7%) | 0 из 4854 (0.0%) | да |
| EXP-097 | cascade | db_slow | inventory | 4393 из 7917 (55.5%) | 0 из 5181 (0.0%) | да |
| EXP-098 | single | error_rate | inventory | 2335 из 9414 (24.8%) | 0 из 5029 (0.0%) | да |
| EXP-099 | cascade | db_slow | payments | 2917 из 9726 (30.0%) | 0 из 5052 (0.0%) | да |
| EXP-100 | single | crash | inventory | 3630 из 4551 (79.8%) | 10 из 5096 (0.2%) | да |
| EXP-101 | single | memory_leak | payments | 0 из 10243 (0.0%) | 0 из 4914 (0.0%) | нет |
| EXP-102 | cascade | crash | payments | 1723 из 7559 (22.8%) | 7 из 5191 (0.1%) | да |
| EXP-103 | tuning | cpu_hog | inventory | 0 из 10775 (0.0%) | 0 из 5178 (0.0%) | нет |
| EXP-104 | single | crash | gateway | 0 из 0 (—) | 0 из 5036 (0.0%) | нет |
| EXP-105 | cascade | db_slow | inventory | 2196 из 8298 (26.5%) | 0 из 5075 (0.0%) | да |
| EXP-106 | single | cpu_hog | payments | 0 из 10000 (0.0%) | 0 из 5032 (0.0%) | нет |
| EXP-107 | cascade | db_pool_exhaustion | payments | 3192 из 9098 (35.1%) | 0 из 5013 (0.0%) | да |
| EXP-108 | single | crash | gateway | 0 из 1 (0.0%) | 0 из 4918 (0.0%) | нет |
| EXP-109 | single | high_latency | orders | 0 из 10539 (0.0%) | 0 из 5061 (0.0%) | нет |
| EXP-110 | single | db_slow | inventory | 0 из 10482 (0.0%) | 0 из 4788 (0.0%) | нет |
| EXP-111 | single | error_rate | orders | 951 из 7142 (13.3%) | 0 из 5151 (0.0%) | да |
| EXP-112 | single | high_latency | gateway | 0 из 10397 (0.0%) | 0 из 5063 (0.0%) | нет |
| EXP-113 | single | high_latency | orders | 0 из 9998 (0.0%) | 0 из 4956 (0.0%) | нет |
| EXP-114 | single | db_slow | inventory | 0 из 9994 (0.0%) | 0 из 5439 (0.0%) | нет |
| EXP-115 | tuning | cpu_hog | payments | 0 из 9916 (0.0%) | 0 из 5239 (0.0%) | нет |
| EXP-116 | tuning | db_slow | payments | 0 из 10418 (0.0%) | 0 из 5053 (0.0%) | нет |
| EXP-117 | cascade | db_pool_exhaustion | payments | 3216 из 9155 (35.1%) | 0 из 5170 (0.0%) | да |
| EXP-118 | single | db_slow | inventory | 0 из 10187 (0.0%) | 0 из 4984 (0.0%) | нет |
| EXP-119 | single | error_rate | payments | 607 из 9886 (6.1%) | 0 из 5011 (0.0%) | да |
| EXP-120 | tuning | crash | payments | 1761 из 7624 (23.1%) | 1 из 4709 (0.0%) | да |
| EXP-121 | single | db_slow | payments | 0 из 10142 (0.0%) | 0 из 4880 (0.0%) | нет |
| EXP-122 | single | crash | payments | 1929 из 7884 (24.5%) | 1 из 5069 (0.0%) | да |
| EXP-123 | single | crash | payments | 1640 из 7430 (22.1%) | 5 из 5013 (0.1%) | да |
| EXP-124 | single | cpu_hog | orders | 0 из 9855 (0.0%) | 0 из 4952 (0.0%) | нет |
| EXP-125 | single | high_latency | payments | 0 из 9863 (0.0%) | 0 из 5094 (0.0%) | нет |
| EXP-126 | cascade | crash | inventory | 3542 из 4527 (78.2%) | 6 из 4967 (0.1%) | да |
| EXP-127 | single | db_slow | orders | 0 из 9943 (0.0%) | 0 из 5115 (0.0%) | нет |
| EXP-128 | tuning | db_pool_exhaustion | payments | 3414 из 9373 (36.4%) | 0 из 5409 (0.0%) | да |
| EXP-129 | tuning | crash | inventory | 3601 из 4594 (78.4%) | 6 из 5288 (0.1%) | да |
| EXP-130 | single | error_rate | payments | 660 из 9986 (6.6%) | 0 из 5373 (0.0%) | да |
| EXP-131 | tuning | cpu_hog | gateway | 0 из 10325 (0.0%) | 0 из 4900 (0.0%) | нет |
| EXP-132 | tuning | high_latency | orders | 0 из 10267 (0.0%) | 0 из 5276 (0.0%) | нет |
| EXP-133 | single | db_pool_exhaustion | payments | 3084 из 8955 (34.4%) | 0 из 5077 (0.0%) | да |
| EXP-134 | single | error_rate | gateway | 639 из 5384 (11.9%) | 0 из 5010 (0.0%) | да |
| EXP-135 | single | cpu_hog | payments | 0 из 10363 (0.0%) | 0 из 4908 (0.0%) | нет |
| EXP-136 | single | crash | gateway | 0 из 1 (0.0%) | 0 из 5483 (0.0%) | нет |
| EXP-137 | single | memory_leak | orders | 0 из 10310 (0.0%) | 0 из 5123 (0.0%) | нет |
| EXP-138 | tuning | memory_leak | gateway | 0 из 10483 (0.0%) | 0 из 4963 (0.0%) | нет |
| EXP-139 | tuning | db_pool_exhaustion | payments | 3336 из 9260 (36.0%) | 0 из 5133 (0.0%) | да |
| EXP-140 | single | db_pool_exhaustion | orders | 2452 из 9548 (25.7%) | 0 из 5166 (0.0%) | да |
| EXP-141 | cascade | error_rate | inventory | 2861 из 9166 (31.2%) | 0 из 5105 (0.0%) | да |
| EXP-142 | cascade | high_latency | payments | 1784 из 10185 (17.5%) | 0 из 5028 (0.0%) | да |
| EXP-143 | single | db_pool_exhaustion | orders | 2308 из 9313 (24.8%) | 0 из 4986 (0.0%) | да |
| EXP-144 | single | memory_leak | orders | 0 из 10358 (0.0%) | 0 из 5101 (0.0%) | нет |
| EXP-145 | cascade | high_latency | payments | 1939 из 10665 (18.2%) | 0 из 4906 (0.0%) | да |
| EXP-146 | single | crash | payments | 1649 из 7449 (22.1%) | 1 из 5135 (0.0%) | да |
| EXP-147 | cascade | high_latency | inventory | 3535 из 9652 (36.6%) | 0 из 4927 (0.0%) | да |
| EXP-148 | single | crash | payments | 1749 из 7625 (22.9%) | 1 из 4960 (0.0%) | да |
| EXP-149 | cascade | error_rate | payments | 1321 из 10039 (13.2%) | 0 из 5141 (0.0%) | да |
| EXP-150 | cascade | error_rate | payments | 1427 из 9441 (15.1%) | 0 из 4824 (0.0%) | да |
| EXP-151 | single | memory_leak | orders | 0 из 10113 (0.0%) | 0 из 4855 (0.0%) | нет |
| EXP-152 | single | memory_leak | gateway | 0 из 10159 (0.0%) | 0 из 4812 (0.0%) | нет |
| EXP-153 | single | memory_leak | inventory | 0 из 10009 (0.0%) | 0 из 5202 (0.0%) | нет |
| EXP-154 | single | error_rate | orders | 921 из 7273 (12.7%) | 0 из 4980 (0.0%) | да |
| EXP-155 | tuning | error_rate | inventory | 2159 из 9591 (22.5%) | 0 из 4824 (0.0%) | да |
| EXP-156 | cascade | high_latency | payments | 1696 из 9882 (17.2%) | 0 из 5175 (0.0%) | да |
| EXP-157 | single | high_latency | orders | 0 из 10158 (0.0%) | 0 из 4886 (0.0%) | нет |
| EXP-158 | tuning | db_pool_exhaustion | inventory | 7245 из 8236 (88.0%) | 0 из 5242 (0.0%) | да |
| EXP-159 | tuning | high_latency | inventory | 3519 из 9657 (36.4%) | 0 из 5054 (0.0%) | да |
| EXP-160 | tuning | crash | orders | 1174 из 3640 (32.3%) | 2 из 4902 (0.0%) | да |
| EXP-161 | single | crash | orders | 1164 из 3653 (31.9%) | 2 из 5390 (0.0%) | да |
| EXP-162 | cascade | crash | payments | 1834 из 7737 (23.7%) | 1 из 5239 (0.0%) | да |
| EXP-163 | cascade | crash | inventory | 3602 из 4546 (79.2%) | 1 из 4720 (0.0%) | да |
| EXP-164 | single | db_slow | orders | 0 из 10104 (0.0%) | 0 из 5195 (0.0%) | нет |
| EXP-165 | single | db_slow | payments | 0 из 10694 (0.0%) | 0 из 5082 (0.0%) | нет |
| EXP-166 | tuning | crash | gateway | 0 из 1 (0.0%) | 0 из 5242 (0.0%) | нет |
| EXP-167 | single | error_rate | gateway | 503 из 6421 (7.8%) | 0 из 5301 (0.0%) | да |
| EXP-168 | cascade | high_latency | inventory | 3535 из 9446 (37.4%) | 0 из 5152 (0.0%) | да |
| EXP-169 | single | high_latency | gateway | 0 из 9816 (0.0%) | 0 из 5023 (0.0%) | нет |
| EXP-170 | single | error_rate | orders | 861 из 7378 (11.7%) | 0 из 5000 (0.0%) | да |

## 8. Ground truth и эталонные записи

Экспериментов без эталонных записей: 0 из 170.

| Эксперимент | Тип | Split | Эталонных записей |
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

## 9. Окна для методов

Окон: 170. Длина окна, с: мин 86, средняя 93, макс 100. Запас до сбоя 20–28 с и после 5–12 с, случайный, но детерминирован по ID эксперимента. БД методов содержит только таблицы logs, metrics, windows.

## 10. Работа collector

Отчётов: 170. Сумма по всем сервисам и экспериментам:

| Счётчик | Значение |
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

Нарушений контракта нет: строки без разбора, ошибки схемы и битые метрики отсутствуют.

Переподключений к логам (рестарты контейнеров, crash): 26, пропущенных дублей: 26, неудачных скрейпов (`up=0`): 1656.

## 11. Известные ограничения

- Метрики контейнеров (`container_cpu_percent`, `container_memory_bytes`) приходят из `docker stats` примерно раз в 2–2,5 с, остальные метрики раз в секунду.
- Во время crash метрик нет вовсе (кроме `up=0`), это не ошибка сбора.
- У postgres нет логов, только метрики контейнера.
- `record_id` назначает collector по порядку строк в логе сервиса, поэтому он стабилен только внутри одного сбора.

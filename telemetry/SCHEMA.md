# Схема телеметрии (v0, Telemetry & Data Pipeline)

Для коротких фаз 30/60/15 стандартный запас окна теперь 20–28 с до сбоя и
5–12 с после. Приватное поле `metric_evidence` содержит эталонные samples
`{service, metric, timestamp, labels, value}` для CPU/memory, отдельно от
логовых `evidence_records`. GroundTruthStore и evaluation поддерживают оба вида.
При наличии `private/manifest.json` команда quality проверяет полный ожидаемый
набор ID и отчёты каждого реального эксперимента. Подробности запуска:
`../experiments/MULTISTAND.md`.

## Общее
- `incident_id` = `experiment_id` (например `EXP-001`), везде одно имя.
- Время: UTC, RFC 3339 с миллисекундами (`2026-12-07T10:15:30.123Z`).
- Имена полей: snake_case. Сервисы: `gateway`, `orders`, `inventory`, `payments`.
- Хранение (Parquet, по файлу на эксперимент): `data/parquet/logs/EXP-001.parquet`, `data/parquet/metrics/EXP-001.parquet`.
- Ответы лежат отдельно: `data/private/experiments.parquet` и `data/private/ground_truth/*.json`. Методы к ним доступа не имеют.
- Для методов `convert` строит `data/telemetry.duckdb` (таблицы `logs`, `metrics`, `windows`, без ground truth). `Telemetry` открывает её только на чтение с отключённым доступом к файлам и заблокированной конфигурацией, так что даже сырой SQL не прочитает ответы.
- Сырые данные collector: `data/raw/{experiment_id}/logs.jsonl`, `metrics.jsonl`.

## Таблица `logs`
Одна строка на строку лога сервиса. Поля, которых нет у события, равны NULL.

| Поле | Тип | Примечание |
|---|---|---|
| record_id | string | `{experiment_id}:{service}:{номер строки}`, например `EXP-001:orders:123`. Ставит collector |
| experiment_id | string | ставит collector |
| ts | timestamp | из лога сервиса |
| level | string | debug, info, warn, error |
| service | string | gateway, orders, inventory, payments |
| event | string | http_request, upstream_call, db_query, lifecycle |
| request_id | string, NULL | NULL только у lifecycle |
| msg | string | |
| caller | string | http_request |
| method | string | http_request, upstream_call |
| route | string | http_request, upstream_call (шаблон, не путь) |
| status | int | http_request, upstream_call (0 без ответа) |
| latency_ms | double | http_request, upstream_call, db_query |
| error_code | string | http_request |
| target | string | upstream_call |
| attempt | int | upstream_call (с 1) |
| outcome | string | upstream_call: ok, http_error, timeout, conn_refused, conn_reset; db_query: ok, error, timeout, pool_timeout |
| error | string | upstream_call, db_query |
| op | string | db_query: select, insert, update, delete |
| table | string | db_query |
| pool_wait_ms | double | db_query |
| phase | string | lifecycle: starting, ready, stopping |
| version | string | lifecycle |

## Таблица `metrics`
Длинный формат: одна строка на серию на скрейп (раз в 1 с).

| Поле | Тип | Примечание |
|---|---|---|
| experiment_id | string | |
| timestamp | timestamp | время скрейпа, ставит collector |
| service | string | 4 сервиса и `postgres` (только CPU и память контейнера) |
| metric | string | например `http_requests_total`, `http_request_duration_seconds_bucket`, `container_cpu_percent` |
| labels | string (JSON) | компактный JSON с отсортированными ключами, например `{"route":"/api/orders","status":"504"}`; у bucket есть `le`; без лейблов `{}` |
| value | double | |

Правила:
- При crash метрик сервиса нет вообще (пропуск, не 0). Единственное исключение — `up`: 1 при успешном скрейпе и 0 при неудачном. Строки `up=0` пишутся каждый неудавшийся скрейп.
- Счётчики кумулятивные. После рестарта контейнера падают в 0, `get_rate` это учитывает.
- Гистограммы: `*_bucket` (лейбл `le`), `*_sum`, `*_count`.
- Метрики контейнеров (docker stats): `container_cpu_percent`, `container_memory_bytes` для 5 контейнеров. Частота ~1 замер в 2,4 с (сам `docker stats --no-stream` занимает ~2 с). Остановленный контейнер даёт пропуск, не ноль. Нулевой CPU у простаивающего контейнера допустим.

## Таблица `experiments` (только evaluation runner)
`experiment_id, split, root_cause_service, fault_type, affected_services, warmup_start, fault_start, fault_end, recovery_end, fault_params, evidence_records`.
`fault_start` = started_at из Fault API (для crash момент docker kill), `fault_end` = снятие сбоя (он же начало recovery), `recovery_end` = конец recovery. `evidence_records` (VARCHAR[]) = эталонные record_id строк логов, оставленных самим сбоем; размечает runner после остановки collector по `data/raw/<EXP>/logs.jsonl`; если поля нет, список пустой.
Времена фактические, от Fault Injector. Методы эту таблицу не видят.

## API на DuckDB (Python, пакет `rca_telemetry`)
`Telemetry(data_dir)` видит только `logs` и `metrics`. `GroundTruthStore` (для evaluation runner) добавляет ground truth.
Время на входе: ISO-строка или datetime, на выходе ISO-строки.

- `list_experiments()`, `services(experiment_id)`, `list_metrics(experiment_id, service=None)`
- `get_window(experiment_id)` -> `{"from","to"}`: окно считается при конвертации (`convert --window-before 20,28 --window-after 5,12`): запас случайный, детерминированный по ID, обрезан по данным; точные границы сбоя методам недоступны
- `get_logs(experiment_id, service, t_from, t_to, level, event, request_id, contains, outcome, min_status, limit=200)`
- `count_logs(experiment_id, service, t_from, t_to, group_by)`: сводка перед чтением строк
- `get_metrics(experiment_id, service, metric, labels, t_from, t_to, limit=1000)`
- `get_rate(experiment_id, service, metric, labels, t_from, t_to)`: скорость счётчика, учитывает рестарты
- `get_quantile(experiment_id, service, metric, q, labels, t_from, t_to, step_s)`: квантиль из гистограммы
- `metric_summary(...)`: min/avg/max/last для gauge (CPU, память, пул)
- `scrape_gaps(experiment_id, service, gap_s)`: интервалы без успешных скрейпов (up=1), признак недоступности
- `check_metric_evidence(experiment_id, service, metric, timestamp, labels, value)`: цитата по метрике (service, metric, labels, timestamp)
- `record_exists(record_id)`, `get_record(record_id)`, `check_quote(record_id, service, quote, t_from, t_to)`: проверка цитат
- Только `GroundTruthStore`: `get_ground_truth(experiment_id)`, `all_ground_truth()`

## Проверки качества датасета
- 1M+ записей суммарно.
- Нет дублей `record_id`.
- В каждом эксперименте есть все 4 сервиса.
- В crash-экспериментах есть пропуски метрик, а не нули.
- Времена логов лежат внутри окна эксперимента.
- Доля нераспарсенных строк логов = 0.

## Список метрик (из контракта Алижана v0)
Сервисные (`/metrics`, скрейп 1 с), лейблы в скобках:
`http_requests_total` (route, method, status), `http_request_duration_seconds_{bucket,sum,count}` (route, le),
`http_inflight_requests`, `upstream_requests_total` (target, outcome), `upstream_request_duration_seconds_*` (target),
`db_queries_total` (op, outcome), `db_query_duration_seconds_*` (op), `db_pool_acquired_conns`, `db_pool_idle_conns`,
`db_pool_max_conns`, `db_pool_acquire_wait_seconds_total`, `go_goroutines`, `process_cpu_seconds_total`,
`process_resident_memory_bytes`. У gateway нет `db_*` (нет своей БД).
Добавляет collector: `up` (1 успешный скрейп, 0 неудачный), `container_cpu_percent`, `container_memory_bytes` (docker stats, 5 контейнеров).
Collector по умолчанию сохраняет из `/metrics` только эти метрики (флаг `--metrics-filter`), остальное (`go_memstats_*`, `go_gc_*` и т.п.) отбрасывается. Точный список подтверждает Алижан после пилота; актуальный список по данным: `Telemetry.list_metrics(experiment_id)`.

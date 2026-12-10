# Experiments: runner, нагрузка и сбои (часть Салиха)

Актуальный запуск на нескольких реальных стендах: [MULTISTAND.md](MULTISTAND.md).
Основной набор сохраняет 170 ID и параметры сбоев; фазы теперь **30/60/15 с**,
пауза 1 с, случайные поля окна 20–28 с до и 5–12 с после сбоя.
В real-режиме успешный ground truth требует исправного collector, пригодной
телеметрии, подтверждённого сбоя/каскада и восстановления. `--resume` проверяет
весь успешный результат, а не только наличие ground truth.
CPU/memory дополнительно имеют проверяемый `metric_evidence`; log evidence
может быть пустым, если ресурсный сбой не увеличил HTTP latency.

Всё для генерации данных: 170 сценариев, прогон экспериментов на стенде, нагрузка,
включение и снятие 7 сбоев, ground truth для evaluation. Сделано по контракту
Testbed v0 (Алижан) и формату телеметрии Даулета (`telemetry/SCHEMA.md`).

| Папка | Что внутри |
|---|---|
| `cmd/exprun` | CLI: `gen`, `check`, `run`, `demo`, `report`, `label` |
| `scenario/` | формат YAML (контракт 2), генератор 170 сценариев, ground truth, разметка `evidence_records` |
| `runner/` | прогон эксперимента, Fault API, reset, readiness, генератор нагрузки |
| `stub/`, `cmd/stubstand` | стенд-заглушка по контракту Testbed v0 (пока нет стенда Алижана) |
| `cmd/stubcollector` | упрощённый collector для пилота на заглушке (пока нет collector Даулета) |
| `faultkit/` | Fault API и 6 сбоев внутри сервиса; используется заглушкой, Алижан может взять себе |
| `config/` | `runner.yaml` (настоящий стенд), `runner_stub_docker.yaml`, `runner_stub_local.yaml` |
| `scenarios/` | `experiments.yaml` (170 штук), `pilot.yaml` (14 штук для пилота: 7 single, 7 cascade) |

Нужен Go 1.22+ и Docker. Стенд Алижана: ветка `testbed`, папка `testbed/`,
запуск `docker compose -f testbed/compose.yaml up -d`. Collector Даулета: `cd telemetry/collector && go build -o collector .`
(путь к нему уже прописан в `config/runner.yaml`).

## Один эксперимент
1. `docker start` всех 4 контейнеров (если что-то лежит после crash) → `DELETE /internal/faults`
   и `POST /internal/reset` на всех → ожидание `GET /health/ready` = 200 у всех (раз в 1 с, до 60 с).
2. Запуск collector: `collector --experiment-id EXP-001 --out data/raw/`.
3. Нагрузка в Gateway с заданным RPS: `GET /api/products/{1..1000}`, `POST /api/orders`
   (`user_id` 1..500, 1–3 позиции, `qty` 1..3), `GET /api/orders/{id}` только для id из ответов POST.
4. warmup → `POST /internal/faults {fault_id: EXP-001-f1, type, params, duration_s}`
   (crash: `docker kill`) → сбой → `DELETE /internal/faults/EXP-001-f1` (crash: `docker start`) → recovery.
   `duration_s` = длительность + 5 с запаса: если runner упадёт, сбой снимется сам.
   Если сервис умер от memory_leak (OOM-kill), runner поднимает его и пишет `note: oom_killed`.
5. Остановка нагрузки, через 2 с SIGTERM collector.
6. Разметка `evidence_records` по логам collector и запись ground truth.

Если сбой не включился или стенд не поднялся, ground truth не пишется, причина — в `runs/<EXP>.json`.
При Ctrl+C сбой всё равно снимается. Продолжить прогон: `-resume`.

## Команды
```bash
cd experiments
go test ./...                                    # все тесты, стенд-заглушка поднимается внутри тестов
go build -o bin/exprun ./cmd/exprun
bin/exprun gen -out scenarios/experiments.yaml   # 170: 30 tuning, 100 single, 40 cascade, seed 42
bin/exprun check -scenarios scenarios/experiments.yaml
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml -dry-run   # план и время
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml            # ~5.2 ч
bin/exprun run -config config/runner.yaml -scenarios scenarios/experiments.yaml -resume    # после обрыва
bin/exprun report -config config/runner.yaml     # таблица: что упало, дошёл ли сбой до gateway, сколько доказательств
```
Живое демо на защите (параметры называет преподаватель):
```bash
bin/exprun demo -config config/runner.yaml -service inventory -fault high_latency -param latency_ms=1500 -warmup 30 -fault-s 30 -recovery 15
```

## Пилот на заглушке (без стенда Алижана)
```bash
docker compose -f stub/docker-compose.yml up -d --build
go build -o bin/stubcollector ./cmd/stubcollector
bin/exprun run -config config/runner_stub_docker.yaml -scenarios scenarios/pilot.yaml   # ~20 мин
bin/exprun report -config config/runner_stub_docker.yaml
docker compose -f stub/docker-compose.yml down
```
Данные пилота: `pilot_data/raw/` (логи и метрики), `pilot_data/private/` (ground truth, отчёты).
Заглушка повторяет контракт: имена и порты, лимиты 1 CPU / 256 MB, Fault API, reset, health,
формат логов, `/metrics`. Отличие: вместо PostgreSQL пул из 10 «соединений» и короткий sleep.

## Формат YAML (контракт 2)
Длительности в **секундах**. В `fault` обязательны `service` и `type`, остальные ключи это `params`.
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
    load: {rps: 20}            # необязательно, иначе defaults
    duration: {warmup: 45, fault: 60, recovery: 15}   # необязательно
    ground_truth:              # необязательно
      affected_services: [orders, gateway]
```
`root_cause_service` = `fault.service`, `fault_type` = `fault.type`. `affected_services` по умолчанию
по графу вызовов: inventory → `[orders, gateway]`, payments → `[orders, gateway]`, orders → `[gateway]`.

Параметры генератора (одиночные и тюнинг / каскады) согласованы с Алижаном по итогам пилота на стенде (9 декабря):
- db_slow: таймаут запроса к БД 1 с, поэтому выше 1000 мс всё одинаково (timeout -> 500). Резерв в inventory = 4-5 запросов,
  каскад начинается примерно с 250 мс. Пилот на стенде (inventory): 100 мс = p95 gateway ~0.6 с без ошибок,
  200 мс = 9% ошибок на gateway, 500 = 36%, 900 = 79%. Отсюда single 50–150, cascade 200–900.
- db_pool_exhaustion: held_conns 10 везде. При 8-9 сбой виден только в gauge пула (агенту нечего процитировать),
  при 10 в логах есть db_query с outcome=pool_timeout и pool_wait_ms ~500, этим он отличается от error_rate.
- cpu_hog cores=3 и memory_leak max_mb=185: на пилоте gateway не деградирует (cpu: p95 +40 мс, без ошибок;
  memory: без OOM, RSS до ~213 МБ). Поэтому эти два типа только в single и tuning, в каскадах их нет
  (`CascadeFaultTypes`; `exprun check` не пропустит их в cascade).

| type | параметры | single / tuning | cascade |
|---|---|---|---|
| high_latency | latency_ms | 300–1500 | 1500–3000 |
| error_rate | rate, status 500/503 | 0.2–0.6 | 0.6–0.9 |
| crash | — | docker kill / start | то же |
| db_pool_exhaustion | held_conns (≤10) | 10 | 10 |
| db_slow | latency_ms | 50–150 | 200–900 |
| cpu_hog | cores | 3 | нет в каскадах |
| memory_leak | rate_mb_per_s, max_mb | 2, 185 | нет в каскадах |

`db_*` не генерируются для gateway (нет БД). Корень каскада — inventory или payments.
Порядок экспериментов перемешан (seed 42), чтобы split не зависел от номера и времени прогона.

## Ground truth
`data_real/private/ground_truth/<EXP>.json`, поля как в моках Даулета:
`experiment_id, split, root_cause_service, fault_type, affected_services, fault_params,
warmup_start, fault_start, fault_end, recovery_end` (UTC, `2026-12-07T10:15:30.123Z`) и `evidence_records`.
- `fault_start` = `started_at` из ответа Fault API (для crash — момент `docker kill`).
- `fault_end` = момент снятия сбоя, он же начало recovery.
- `evidence_records` = `record_id` строк логов в окне `[fault_start, fault_end + 5 с]`, которые оставил сам сбой:

| type | какие строки |
|---|---|
| error_rate | 5xx у виновника, `upstream_call` с `http_error` к нему |
| high_latency | запросы виновника с задержкой ≥ 0.8·latency_ms, таймауты вызовов к нему |
| db_slow | `db_query` виновника с задержкой ≥ 0.8·latency_ms, timeout, pool_timeout |
| db_pool_exhaustion | `db_query` виновника с pool_timeout или pool_wait_ms ≥ 100 |
| crash | `conn_refused` / `conn_reset` / timeout у вызывающих, lifecycle виновника |
| cpu_hog, memory_leak | запросы виновника в 3+ раза медленнее его же медианы до сбоя (memory_leak + следы OOM, как у crash) |

Переразметить уже собранное: `bin/exprun label -config config/runner.yaml`.

`runs/<EXP>.json` — служебная сводка: gateway по фазам (запросы, доля 5xx, p50/p95), флаг
`gateway_degraded` (у каскада должен быть `true`), число доказательств, заметки.

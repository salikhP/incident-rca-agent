# Telemetry & Data Pipeline

Формат данных и API доступа: [SCHEMA.md](SCHEMA.md).

```
стенд (Docker) ──> collector (Go) ──> data/raw/<EXP>/*.jsonl ──> convert ──> Parquet + telemetry.duckdb ──> Telemetry API
                                                                  (ответы отдельно: data/private, только для evaluation)
```

## Быстрый старт (мок-данные, Docker не нужен)
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python tools/mock_data.py --out data         # 7 экспериментов, все типы сбоев
.venv/bin/python -m rca_telemetry.convert --data data  # JSONL -> Parquet + data/telemetry.duckdb для методов
.venv/bin/python -m rca_telemetry.quality --data data  # проверки качества (--min-records 1000000)
```
Или `make test` / `make mock` (см. Makefile).

## Collector
Сборка: `cd collector && go build -o collector .` (Go 1.22+, зависимостей нет).

```
collector --experiment-id EXP-001 --out data_real/raw/
```
Runner запускает его после `ready`, до warmup, и через 2 с после recovery шлёт `SIGTERM`.
Collector дочитывает хвост логов (1,5 с), сбрасывает буферы и выходит с кодом 0 (обычно за ~2 с).
Выход: `data_real/raw/EXP-001/{logs.jsonl, metrics.jsonl, collector_report.json}` и `logs_unparsed.txt`, если были строки не-JSON.

| Флаг | По умолчанию | Смысл |
|---|---|---|
| `--experiment-id` | (обязателен) | попадает в каждую строку и в `record_id` |
| `--out` | `data/raw` | куда писать |
| `--targets` | `gateway=http://localhost:8080,...:8083` | откуда скрейпить `/metrics` |
| `--containers` | `gateway=gateway,...,postgres=postgres` | имена контейнеров (если в compose добавляется префикс проекта, задать здесь) |
| `--interval` | `1s` | период скрейпа |
| `--metrics-filter` | метрики из контракта Testbed | regexp по имени; пустая строка = все метрики |
| `--overwrite` | выкл. | иначе повторный запуск того же эксперимента отказывает (код 2), данные не затираются |

Что делает collector:
- логи: `docker logs --follow --since <старт>` по 4 сервисам; нумерация `record_id` с 1 внутри эксперимента; после `docker kill` и `docker start` переподключается и отсекает дубли; stdout postgres не читает;
- не-JSON строки не получают номера, считаются в отчёте и сохраняются в `logs_unparsed.txt`;
- метрики: скрейп `/metrics` раз в 1 с, `labels` с отсортированными ключами; при неудачном скрейпе пишется только `up=0` (пропуск, не нули);
- `docker stats` для 5 контейнеров; остановленный контейнер (нулевая память) не записывается.

Известные ограничения:
- `docker stats --no-stream` сам занимает ~2 с, поэтому метрики контейнеров идут раз в ~2,4 с, а не раз в секунду;
- строки логов, записанные в последние миллисекунды перед SIGTERM, могут не попасть в данные (Runner ждёт 2 с после recovery, это покрывает).

## Проверки
| Что | Команда |
|---|---|
| Python-тесты (слой данных, convert, quality) | `.venv/bin/python -m pytest -q` |
| Go-тесты collector | `cd collector && go test -race ./...` |
| Сквозной тест collector на мок-стенде в Docker (59 проверок: kill/start, пропуски метрик, дубли, потери, оракул по `docker logs`) | `.venv/bin/python tools/integration_collector.py` (`--stress` для ~500 строк/с на сервис) |

## Использование слоя данных
```python
from rca_telemetry import Telemetry
t = Telemetry("data")
w = t.get_window("EXP-001")
t.get_logs("EXP-001", service="orders", event="upstream_call", outcome="timeout", t_from=w["from"], t_to=w["to"])
t.get_quantile("EXP-001", "gateway", "http_request_duration_seconds", 0.95, t_from=w["from"], t_to=w["to"])
```

## Состав
- `collector/` — collector на Go
- `testbed-mock/` — мок-стенд в Docker только для проверки collector (не стенд Алижана)
- `tools/mock_data.py` — генератор мок-данных; `tools/integration_collector.py` — сквозной тест
- `rca_telemetry/convert.py` — JSONL -> Parquet и БД для методов; `store.py` — слой доступа DuckDB; `quality.py` — проверки датасета
- `data/private/` — ответы (ground truth), только для evaluation runner

## Финальная сборка и отчёт о качестве

```
make final DATA=data_real
```
Выполняет `convert`, проверки качества (`--min-records 1000000`) и строит `data_real/QUALITY_REPORT.md`
(`tools/quality_report.py`): состав по типам неисправностей, видимость сбоя в логах, эталонные записи, работа collector.

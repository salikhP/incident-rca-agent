# Telemetry & Data Pipeline

Схема данных и API: [SCHEMA.md](SCHEMA.md).

## Быстрый старт
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python tools/mock_data.py --out data        # мок-данные (7 экспериментов, все типы сбоев)
.venv/bin/python -m rca_telemetry.convert --data data  # JSONL -> Parquet + data/telemetry.duckdb для методов
.venv/bin/python -m rca_telemetry.quality --data data  # проверки качества (--min-records 1000000)
.venv/bin/python -m pytest -q
```

## Использование
```python
from rca_telemetry import Telemetry
t = Telemetry("data")
w = t.get_window("EXP-001")
t.get_logs("EXP-001", service="orders", event="upstream_call", outcome="timeout", t_from=w["from"], t_to=w["to"])
t.get_quantile("EXP-001", "gateway", "http_request_duration_seconds", 0.95, t_from=w["from"], t_to=w["to"])
```

## Состав
- `tools/mock_data.py` — генератор мок-данных в формате collector
- `rca_telemetry/convert.py` — JSONL -> Parquet
- `data/private/` — ответы (ground truth); только для evaluation runner, методы их не видят
- `rca_telemetry/store.py` — слой доступа DuckDB (`Telemetry`, `GroundTruthStore`)
- `rca_telemetry/quality.py` — проверки качества датасета
- `collector/` (Go) — сбор логов и метрик со стенда (в работе)

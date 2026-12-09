# RCA Bench: AI-агент для поиска первопричины инцидентов

Командный университетский проект. Мы проверяем, может ли AI-агент с инструментами находить **первопричину сбоя в микросервисах** (какой сервис сломался и как) точнее простых методов, и сколько это стоит.

Для этого мы собрали небольшую систему из 4 сервисов, ломаем её контролируемыми сбоями, записываем логи и метрики и даём разным методам угадать, что произошло. Правильный ответ мы знаем заранее, поэтому качество можно посчитать честно.

## Как это устроено

```
 1. Стенд (Docker)            4 сервиса на Go + PostgreSQL
        │  нагрузка + инжектор сбоев
        ▼
 2. Collector (Go)            логи и метрики -> JSONL
        │
        ▼
 3. Конвертер                 JSONL -> Parquet + DuckDB
        │                     (правильные ответы лежат отдельно, методам недоступны)
        ▼
 4. Методы диагностики        Random · Правила · LLM без инструментов · BARO · AI-агент
        │  каждый отвечает в одном JSON-формате
        ▼
 5. Оценка                    сравнение с правильным ответом -> таблицы и графики
```

### Система, которую мы ломаем

| Сервис | Порт | Кого вызывает | Своя БД |
|---|---|---|---|
| gateway | 8080 | orders, inventory | нет |
| orders | 8081 | inventory, payments | да |
| inventory | 8082 | — | да |
| payments | 8083 | — | да |

Сбой в нижнем сервисе (например, inventory) вызывает ошибки и у тех, кто его вызывает (orders, gateway). Главная трудность — не обвинить «жертву» вместо настоящего виновника.

### Какие сбои бывают

| Сбой | Что происходит |
|---|---|
| `high_latency` | сервис отвечает медленно |
| `error_rate` | сервис возвращает ошибки 500/503 на часть запросов |
| `db_slow` | медленные запросы к БД |
| `db_pool_exhaustion` | все соединения с БД заняты |
| `cpu_hog` | сервис нагружает процессор |
| `memory_leak` | память сервиса растёт |
| `crash` | процесс убит (`docker kill`) |

### План экспериментов

170 экспериментов: 30 для подбора настроек (tuning), 100 одиночных сбоев (single), 40 каскадных (cascade). Каждый длится 110 с: 30 с нормальной работы, 60 с сбоя, 20 с восстановления. Пилот на 17 экспериментах пройден.

## Кто за что отвечает

| Часть | Папка | Ответственный | Подробности |
|---|---|---|---|
| Стенд: сервисы, PostgreSQL, логи, Fault API | `testbed/` | Алижан | [testbed/README.md](testbed/README.md) |
| Прогон экспериментов: нагрузка, инжектор, 170 конфигов, ground truth | пока не в репозитории | Салих | — |
| Collector, формат телеметрии, Parquet/DuckDB, датасет | `telemetry/` | Даулет | [telemetry/README.md](telemetry/README.md), [SCHEMA.md](telemetry/SCHEMA.md) |
| AI-агент | `agent/` | Фазил | этот файл, раздел «AI-агент» |
| Бейзлайны, evaluation runner, метрики, графики | `part5_eval/` | Мади | [part5_eval/README_Part5.md](part5_eval/README_Part5.md) |

## Быстрый старт (без Docker, на мок-данных)

Мок-данные — 7 синтетических инцидентов, по одному на каждый тип сбоя. Они нужны, чтобы проверить, что всё работает. Цифры на них **не идут на слайды**.

Нужен Python 3.10+ (проверено на 3.12).

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux/macOS:  source .venv/bin/activate
pip install -r telemetry/requirements.txt -r part5_eval/requirements.txt -r agent/requirements.txt

# 1. Мок-данные и база для методов
cd telemetry
python tools/mock_data.py --out data
python -m rca_telemetry.convert --data data
cd ..

# 2. Агент без сети (проверка пайплайна, ключ не нужен)
cd agent
python -m rca_agent.cli --profile dry --all
cd ..

# 3. Оценка всех методов
cd part5_eval
python -m rca_eval.runner --config config.yaml
```

> **Windows и кириллица в пути.** Если папка проекта лежит, например, в `Рабочий стол`, перед запуском выполните `set PYTHONUTF8=1` (PowerShell: `$env:PYTHONUTF8=1`). Иначе Python читает файлы не в той кодировке.

> `mock_data.py` перезаписывает закоммиченные `telemetry/data/**/*.parquet`. Не коммитьте эти изменения: `git checkout -- telemetry/data`.

## Реальные эксперименты

1. Поднять стенд: `cd testbed && docker compose up -d --build`, проверка: `./scripts/smoke.sh`.
2. Прогон экспериментов с нагрузкой и сбоями (часть Салиха). Collector пишет данные в `telemetry/data_real/raw/<EXP>/`.
3. Собрать датасет и проверить его качество: `cd telemetry && make final DATA=data_real`.
   После `git pull` с новыми данными достаточно `python -m rca_telemetry.convert --data data_real`.
4. Оценка на реальных данных: `cd part5_eval && python -m rca_eval.runner --config config.yaml --mode real`.

## AI-агент (`agent/`)

Агент получает номер инцидента и окно времени. Он сам решает, какие логи и метрики посмотреть, находит сервис-виновник и тип сбоя и подтверждает ответ цитатами из данных.

**Как он работает.** Модель вызывает инструменты, агент выполняет их над телеметрией и возвращает результат, и так до финального ответа. Фреймворков (langchain, MCP) нет: только SDK OpenAI и свой цикл.

**Модель:** OpenAI `gpt-5.4-mini` через Responses API, reasoning `low`. Цена около $0.02 за инцидент на мок-данных, то есть примерно $3–5 на все 170 экспериментов.

**Инструменты модели:**

| Инструмент | Что даёт |
|---|---|
| `service_overview` | сводка по 4 сервисам: норма против аномалии (ошибки, задержки, CPU, память, пул БД, доступность) |
| `count_logs`, `search_logs`, `get_log_record` | подсчёт, поиск и чтение строк логов |
| `metric_series` | временной ряд любой метрики |
| `get_incident_window` | границы окна и список метрик |

Правильных ответов и сырого SQL у агента нет, только API `Telemetry` Даулета.

**Защита от сбоев самого агента:**
- лимиты на число ходов, вызовов инструментов, токенов, стоимость и время. При превышении агент возвращает `budget_exceeded` или `timeout`, а не падает;
- если модель не дала нормального ответа, агент возвращает `parse_error`;
- каждая цитата проверяется до отдачи ответа: запись существует, лежит в окне, цитата точно есть в тексте. Неверные цитаты модель один раз исправляет, потом они отбрасываются.

**Запуск:**

```bash
cd agent
set OPENAI_API_KEY=sk-...            # PowerShell: $env:OPENAI_API_KEY="sk-..."
python -m rca_agent.cli --profile gpt-mini --incident EXP-002          # один инцидент
python -m rca_agent.cli --profile gpt-mini --all --out results/gpt     # все, JSON в папку
python -m rca_agent.cli --profile gpt-mini --all --data data_real      # реальные данные
python -m pytest -q tests                                              # тесты, без сети
```

Ключ задаётся только через переменную окружения. Не записывайте его в файлы репозитория.
Чтобы агент участвовал в общей оценке, в `part5_eval/config.yaml` у метода `agent` поставьте `enabled: true`.
Настройки (модель, reasoning, лимиты, цены) лежат в `agent/config.yaml`.

## Формат ответа (одинаковый для всех методов)

```json
{
  "schema_version": "1.0",
  "incident_id": "EXP-002",
  "status": "ok",
  "root_cause_service": "orders",
  "service_ranking": ["orders", "gateway", "inventory", "payments"],
  "fault_type": "db_pool_exhaustion",
  "confidence": 0.9,
  "affected_services": ["gateway"],
  "evidence": [
    {"source": "log", "record_id": "EXP-002:orders:181", "service": "orders",
     "timestamp": "2026-12-07T10:10:20.712Z", "quote": "pool acquire timeout"},
    {"source": "metric", "record_id": null, "service": "orders", "metric": "db_pool_acquired_conns",
     "labels": null, "timestamp": "2026-12-07T10:10:20.025Z", "value": 10,
     "window": {"from": "2026-12-07T10:10:18.525Z", "to": "2026-12-07T10:10:21.525Z"}}
  ],
  "next_check": "Проверить, какие запросы в orders держат соединения с БД",
  "usage": {"input_tokens": 30273, "output_tokens": 2778, "cost_usd": 0.0216,
            "latency_s": 21.6, "tool_calls": 10, "model": "gpt-5.4-mini"}
}
```

- `status`: `ok`, `parse_error`, `timeout` или `budget_exceeded`. Всё, кроме `ok`, считается промахом, но время и стоимость учитываются.
- `service_ranking`: все 4 сервиса, первый совпадает с `root_cause_service`.
- `evidence`: цитаты из логов (`record_id` + точная подстрока записи) или точки метрик (`metric`, `labels`, `timestamp`, `window`).

Точное описание: [part5_eval/rca_eval/contracts.py](part5_eval/rca_eval/contracts.py), пример: [part5_eval/examples/agent_response_example.json](part5_eval/examples/agent_response_example.json).

## Как считается качество

| Метрика | Смысл |
|---|---|
| top-1 / top-3 | правильный сервис на 1-м месте / в первой тройке рейтинга |
| fault-type accuracy | правильный тип сбоя |
| blamed victim | доля случаев, когда метод обвинил жертву каскада вместо виновника |
| evidence precision | доля цитат, которые есть в данных и попадают в окно сбоя |
| evidence recall | доля инцидентов, где метод процитировал хотя бы одну эталонную строку |
| latency, cost | время и стоимость одного диагноза |

Всё считается отдельно для single и cascade: главная цифра для нас — каскады. Таблицы и графики появляются в `part5_eval/results/<прогон>/report/`.

## Правила для всех методов

- Методы видят только логи и метрики через класс `Telemetry`. Правильные ответы (`data/private`, `GroundTruthStore`) есть только у evaluation runner.
- Окно инцидента начинается за 45–75 с до сбоя и заканчивается через 20–40 с после. Запас случайный, но фиксированный для эксперимента, поэтому по границам окна нельзя угадать момент сбоя.
- Ключи API и данные из `data/private` не коммитим.

## Статус (10.12.2026)

- Готово и в `main`: стенд, телеметрия, бейзлайны и оценка. Агент готов локально и проверен на мок-данных.
- Ждём: прогон 170 экспериментов (Салих).
- Защита: 11.12.2026.

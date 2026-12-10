# Сбор на трёх стендах

Основной набор: те же 170 ID и параметры сбоев, фазы **30/60/15 с**, 20 RPS.
Пауза между экспериментами — 1 с. До сбоя сохраняется минимум 20 с нормальных
данных для методов; стандартные случайные поля окна — 20–28 с до и 5–12 с после.
Строить Parquet нужно после окончания всех работников.

## Подготовка

Команды выполняются из корня репозитория. Python 3.10+ рекомендован; Python 3.9
поддерживается текущим набором зависимостей. Нужен Docker/OrbStack.

```sh
python3 -m venv .venv
.venv/bin/pip install -r telemetry/requirements.txt
sh experiments/tools/build.sh
```

Каждый worker получает отдельные PostgreSQL, сеть, имена контейнеров, четыре
локальных порта, runner и collector. Датасет общий, но ID распределены без
пересечений: 57/57/56. Никакого объединения файлов одного ID между работниками.
Образы сервисов общие, данные БД и writable mounts — отдельные.

## Подготовить финальный запуск (эксперименты ещё не начинаются)

```sh
.venv/bin/python experiments/tools/multistand.py prepare \
  --workspace experiments/workspaces/final \
  --output telemetry/data_real --workers 3 --base-port 18080 --prefix rca-data
.venv/bin/python experiments/tools/multistand.py up \
  --workspace experiments/workspaces/final
```

`prepare` требует новый workspace и пустой каталог датасета. Сохраняются точные
сценарии, ID, настройки, хеши исходников и распределение. Диапазоны портов:
18080–18083, 18090–18093, 18100–18103. Можно выбрать другой `--base-port`.
Порты привязаны к 127.0.0.1. Остальные Docker-проекты не изменяются.

## Запустить после решения собирать финальные данные

```sh
.venv/bin/python experiments/tools/multistand.py run \
  --workspace experiments/workspaces/final
# После прерывания, в том же workspace:
.venv/bin/python experiments/tools/multistand.py run \
  --workspace experiments/workspaces/final --resume
```

Логи процессов: `experiments/workspaces/final/worker-N/runner.log`.
Результаты: `telemetry/data_real/raw` и `telemetry/data_real/private`.
Защита блокировками запрещает одновременно запустить два runner на тех же
стендах или в том же каталоге датасета. Ctrl+C передаётся всем работникам:
runner снимает активный сбой и останавливает collector.

`--resume` сверяет сценарий и успешный отчёт; одного ground truth недостаточно.
Collector должен подтвердить запуск, оставаться живым и завершиться с кодом 0.
Отсутствующая телеметрия, ошибки схемы, потерянная нагрузка, нездоровый warmup,
неподтверждённый каскад или неоконченное восстановление отвергают эксперимент.
Приватный `service_phases` показывает фактически наблюдавшуюся деградацию;
`affected_services` в real-режиме содержит наблюдавшиеся последствия, а не весь
список потенциальных жертв по графу. Каскад требует общего request ID в вызовах
orders → root и gateway → orders плюс деградации обоих вызывающих сервисов.

CPU/memory подтверждаются samples `container_cpu_percent` / `container_memory_bytes`
в `metric_evidence`, отдельно от `evidence_records` логов. Дополнительное поле
поддерживается конвертером, GroundTruthStore и evaluation. Ответы остаются приватными.

## Проверить полноту и собрать БД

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

`verify` проверяет ровно ожидаемые ID, финализированные collector reports, все
четыре сервиса, отсутствие чужих/дублированных логов, согласованность числа строк
с отчётом и существование эталонных log/metric evidence. `quality` автоматически
повторяет приёмку, если в датасете есть `private/manifest.json`.

## Пилот и границы проверки

`scenarios/isolation.yaml`: одинаковые контрольные запросы с ничтожной задержкой
на gateway и два CPU-hog сценария. Сначала прогон с `run --serial`, затем те же
ID на тех же стендах параллельно, но в другом каталоге данных. Сравнение:

```sh
.venv/bin/python experiments/tools/compare_isolation.py \
  --serial telemetry/data_pilot/serial --parallel telemetry/data_pilot/parallel \
  --out telemetry/data_pilot/isolation_report.json
```

Критерий: parallel p95 ≤ max(serial p95 × 1.5, serial p95 + 20 мс), увеличение
ошибок ≤ 1 п.п., без dropped requests; request ID разных стендов не пересекаются.
Это измеренная граница влияния на этой машине при этой фоновой нагрузке,
а не гарантия физической изоляции CPU/памяти. Крупная новая фоновая нагрузка
требует повторной проверки. Для сбора следует не запускать сборки/индексацию
и не усыплять ноутбук. Пилот не изменяет параметры 40 held-out каскадов.

`scenarios/pilot.yaml`: отдельные PILOT-ID, все семь типов сбоев и семь каскадов;
фазы 30/30/15, memory leak — 30/60/15. Эти данные нельзя смешивать с финальным
набором EXP-001…EXP-170.

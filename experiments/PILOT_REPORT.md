# Готовность к сбору на трёх стендах

Дата проверки: 10 декабря 2026, Asia/Almaty.

## Результат

**Готово к запуску 170 экспериментов на трёх изолированных стендах.**
Финальный датасет ещё не собирался. Конфигурация подготовлена в
`experiments/workspaces/final`, распределение 57 / 57 / 56, фазы 30/60/15 с,
нагрузка 20 RPS на стенд, пауза 1 с. Ожидаемое время — примерно 1 ч 45 мин – 2 ч,
без повторов и первоначальной сборки образов.

## Проверка изоляции и влияния соседей

У каждого worker своя сеть, PostgreSQL, пять контейнеров, четыре локальных порта,
runner и collector. Общих writable mounts нет. Collector снимает только свои
пять контейнеров. Имена, адреса, ID и каталоги согласованы с manifest.

Одни и те же CONTROL-ID сначала выполнены последовательно, затем одновременно
на трёх стендах. На двух стендах вводился CPU hog; третий имел только задержку
1 мс для контрольного измерения. Во всех контрольных сценариях ошибок HTTP и
потерянных запросов — 0. По 1500 request ID на стенд, пересечений между стендами — 0.

| Контроль | p95 gateway при сбое, последовательно | Параллельно |
|---|---:|---:|
| Контрольный gateway, соседние CPU hog | 18,547 мс | 10,581 мс |
| CPU hog orders | 35,430 мс | 31,560 мс |
| CPU hog inventory | 54,377 мс | 49,801 мс |

Все проверки прошли порог `parallel p95 ≤ max(serial p95 × 1.5, serial p95 + 20 мс)`
и прирост ошибок ≤ 1 п.п. Отдельно сравнивался warmup всех четырёх сервисов.
Это подтверждает отсутствие заметного влияния в измеренных условиях;
физическая изоляция CPU/памяти между стендами не заявляется. Другие локальные
Docker-проекты не останавливались и не изменялись.

Подробности: `telemetry/data_pilot/isolation_report.json` и
`telemetry/data_pilot/{serial,parallel}/private/isolation.json`.

## Fault-пилот

Принято **14 из 14**, все семь типов неисправностей, 7 single и 7 cascade.
Фазы 30/30/15; для memory leak — 30/60/15.

| ID | Split | Fault | Root | Status | Correlated chains |
|---|---|---|---|---|---:|
| PILOT-001 | cascade | error_rate | payments | ok | 116 |
| PILOT-002 | single | crash | gateway | ok | 0 |
| PILOT-003 | cascade | high_latency | inventory | ok | 198 |
| PILOT-004 | single | error_rate | payments | ok | 0 |
| PILOT-005 | single | db_pool_exhaustion | orders | ok | 0 |
| PILOT-006 | cascade | crash | inventory | ok | 180 |
| PILOT-007 | single | memory_leak | inventory | ok | 0 |
| PILOT-008 | cascade | db_pool_exhaustion | payments | ok | 170 |
| PILOT-009 | cascade | db_slow | payments | ok | 192 |
| PILOT-010 | single | high_latency | inventory | ok | 0 |
| PILOT-011 | single | db_slow | payments | ok | 0 |
| PILOT-012 | single | cpu_hog | orders | ok | 0 |
| PILOT-013 | cascade | db_slow | inventory | ok | 172 |
| PILOT-014 | cascade | high_latency | payments | ok | 196 |

Собрано 174 726 логов + 404 899 samples метрик = **579 625 записей**.
Все проверки качества прошли: полнота ID, все четыре сервиса, отсутствие дублей,
ошибок схемы и нераспарсенных строк, корректные crash-пропуски, времена внутри
окон, существующие эталонные log/metric evidence, приватность ground truth.
Все каскады подтверждены деградацией gateway и orders и связанными по request ID
вызовами orders → root и gateway → orders.

Memory leak inventory: baseline median ~14,5 МиБ, peak ~138,5 МиБ, recovery median
~16,9 МиБ, без OOM. При 2 МиБ/с за 60 с получается примерно 120 МиБ выделений;
`max_mb=185` — верхняя граница, а не требуемый достигнутый объём.

Данные прошли JSONL → Parquet → DuckDB → GroundTruthStore. Random и Rules дали
28 ответов на 14 реальных инцидентах без runtime/contract errors. Это проверка
интеграции; показатели точности пилота не являются финальными результатами.
BARO и внешние LLM в этой проверке не запускались.

Отчёт: `telemetry/data_pilot/faults/QUALITY_REPORT.md`.

## Финальная сборка

`go vet ./...` и `go test -race ./...` прошли для experiments и collector.
Python: 55 passed, 25 skipped (отсутствующие необязательные зависимости/БД моков).
Реальная интеграция telemetry и evaluation дополнительно проверена на пилоте.
Новые регрессионные тесты проверяют падение collector до/после readiness,
невозможность commit при ошибке сохранения отчёта и отклонение несвязанных trace
как доказательства каскада.

Заключительный прогон финальных бинарников на трёх стендах, с двумя CPU hog
и полными фазами 30/60/15:

3/3 accepted; elapsed 109.7 s; 0 HTTP errors, 0 dropped requests.

| ID | Gateway warmup p95, ms | Fault p95, ms | Metric references |
|---|---:|---:|---:|
| VERIFY-001 | 17.668 | 10.546 | 0 |
| VERIFY-002 | 17.610 | 57.330 | 1 |
| VERIFY-003 | 16.380 | 60.280 | 1 |

Исходные 170 ID, fault params и split сохранены: основной YAML в точности совпал
с регенерацией seed 42 и новыми длительностями. Исправлены завершение collector,
приёмка, resume, закрытие idle HTTP-соединений, проверка восстановления ресурсов,
атомарная запись run summary и случайные окна для сокращённого warmup.

## Запуск финального набора

Инструкция: `experiments/MULTISTAND.md`.
Подготовленный workspace: `experiments/workspaces/final`.
Каталог результата: `telemetry/data_real` (пилотные данные туда не попадают).
Порты: 18080–18083, 18090–18093, 18100–18103, только localhost.

После решения начать сбор:

```sh
.venv/bin/python experiments/tools/multistand.py up --workspace experiments/workspaces/final
.venv/bin/python experiments/tools/multistand.py run --workspace experiments/workspaces/final
.venv/bin/python experiments/tools/multistand.py verify --workspace experiments/workspaces/final
```

Подготовленные runner и collector уже собраны для этого Mac. Python-зависимости
в текущей сессии доступны через `/private/tmp/rca-review-env/bin/python`;
для постоянного окружения команды установки приведены в MULTISTAND.md.
Перед запуском не менять исходники/настройки после prepare: manifest фиксирует
проверенную конфигурацию. Во время сбора не запускать тяжёлые сборки/индексацию
и не усыплять ноутбук. Возобновление — та же команда run с `--resume`.

Проверка конечна: она не гарантирует отсутствие влияния при любой будущей
фоновой нагрузке или успешность каждого ещё не проведённого сценария. Строгие
проверки при каждом эксперименте и финальный manifest не позволят молча принять
неполные данные. Размер 1M+ проверяется отдельно для финального набора.

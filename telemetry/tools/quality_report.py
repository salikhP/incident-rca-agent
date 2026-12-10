"""Отчёт о качестве датасета (Markdown) для защиты.

Запуск:  python tools/quality_report.py --data data_real --out data_real/QUALITY_REPORT.md [--min-records 1000000]
Нужны: data/parquet, data/private/experiments.parquet; collector_report.json в data/raw/<EXP>/ необязательны.
"""
import argparse
import json
import pathlib
import sys

import duckdb

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from rca_telemetry.quality import run_checks  # noqa: E402


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if v is None else str(v) for v in r) + " |")
    return "\n".join(out)


def human(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return "%.1f %s" % (n, unit)
        n /= 1024.0


def dir_size(p):
    return sum(f.stat().st_size for f in pathlib.Path(p).rglob("*") if f.is_file()) if pathlib.Path(p).exists() else 0


def build(data, min_records):
    data = pathlib.Path(data)
    checks, stats = run_checks(str(data), min_records)
    con = duckdb.connect()
    con.execute("CREATE VIEW logs AS SELECT * FROM read_parquet('%s/parquet/logs/*.parquet')" % data)
    con.execute("CREATE VIEW metrics AS SELECT * FROM read_parquet('%s/parquet/metrics/*.parquet')" % data)
    con.execute("CREATE VIEW exp AS SELECT * FROM read_parquet('%s/private/experiments.parquet')" % data)
    q = lambda sql, *a: con.execute(sql, list(a)).fetchall()
    L = []
    total = stats["logs"] + stats["metrics"]
    ok = all(c["ok"] for c in checks)

    L.append("# Отчёт о качестве датасета\n")
    L.append("Источник: `%s`. Построен автоматически (`tools/quality_report.py`).\n" % data)
    L.append("## 1. Итог\n")
    L.append(table(["Показатель", "Значение"], [
        ["Экспериментов", stats["experiments"]],
        ["Логов", "{:,}".format(stats["logs"]).replace(",", " ")],
        ["Точек метрик", "{:,}".format(stats["metrics"]).replace(",", " ")],
        ["Всего записей", "{:,}".format(total).replace(",", " ") + (" (цель 1M+: %s)" % ("достигнута" if total >= 1000000 else "НЕ достигнута"))],
        ["Логов на эксперимент (мин–макс)", "%d–%d" % (stats["logs_per_experiment_min"], stats["logs_per_experiment_max"])],
        ["Проверки качества", "%d из %d пройдены" % (sum(c["ok"] for c in checks), len(checks))],
        ["Размер сырых JSONL", human(dir_size(data / "raw"))],
        ["Размер Parquet", human(dir_size(data / "parquet"))],
        ["Размер telemetry.duckdb", human((data / "telemetry.duckdb").stat().st_size) if (data / "telemetry.duckdb").exists() else "—"],
    ]))

    L.append("\n## 2. Проверки качества\n")
    L.append(table(["", "Проверка", "Результат"], [["OK" if c["ok"] else "**FAIL**", c["check"], c["detail"]] for c in checks]))
    L.append("\n" + ("Все проверки пройдены." if ok else "**Есть непройденные проверки.**"))

    L.append("\n## 3. Состав по типам неисправностей\n")
    rows = q("""SELECT e.split, e.fault_type, count(*) AS n,
                       sum(len(e.evidence_records) + coalesce(json_array_length(e.metric_evidence), 0)) AS ev
                FROM exp e GROUP BY 1, 2 ORDER BY 1, 2""")
    counts = {(s, f): (n, ev) for s, f, n, ev in rows}
    per = q("""SELECT e.split, e.fault_type,
                      (SELECT count(*) FROM logs l WHERE l.experiment_id IN (SELECT experiment_id FROM exp x WHERE x.split = e.split AND x.fault_type = e.fault_type)),
                      (SELECT count(*) FROM metrics m WHERE m.experiment_id IN (SELECT experiment_id FROM exp x WHERE x.split = e.split AND x.fault_type = e.fault_type))
               FROM (SELECT DISTINCT split, fault_type FROM exp) e ORDER BY 1, 2""")
    L.append(table(["Split", "Тип неисправности", "Экспериментов", "Логов", "Метрик", "Эталонных записей"],
                   [[s, f, counts[(s, f)][0], a, b, counts[(s, f)][1]] for s, f, a, b in per]))

    L.append("\n## 4. Покрытие корневых причин\n")
    L.append(table(["Сервис-причина", "Экспериментов"], q("SELECT root_cause_service, count(*) FROM exp GROUP BY 1 ORDER BY 1")))

    L.append("\n## 5. Логи по сервисам и событиям\n")
    L.append(table(["Сервис", "http_request", "upstream_call", "db_query", "lifecycle", "Всего"], q("""
        SELECT service,
               count(*) FILTER (WHERE event = 'http_request'), count(*) FILTER (WHERE event = 'upstream_call'),
               count(*) FILTER (WHERE event = 'db_query'), count(*) FILTER (WHERE event = 'lifecycle'), count(*)
        FROM logs GROUP BY 1 ORDER BY 1""")))
    L.append("\nУровни логов: " + ", ".join("%s=%d" % r for r in q("SELECT level, count(*) FROM logs GROUP BY 1 ORDER BY 2 DESC")))
    L.append("\n\nИсходы upstream_call и db_query: " + ", ".join(
        "%s=%d" % r for r in q("SELECT outcome, count(*) FROM logs WHERE outcome IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")))

    L.append("\n## 6. Метрики\n")
    L.append(table(["Метрика", "Точек", "Сервисов"], q("""
        SELECT metric, count(*), count(DISTINCT service) FROM metrics GROUP BY 1 ORDER BY 2 DESC""")))

    L.append("\n## 7. Видимость неисправности в данных\n")
    L.append("Доля логов с ошибкой (`outcome` не `ok`, `status` ≥ 500 или `level` не `info`) в окне неисправности и в прогреве. "
             "Если в окне неисправности ошибок нет, по логам её не найти: это нормально для утечек памяти и "
             "слабой нагрузки на CPU, но подозрительно для остальных типов.\n")
    vis = q("""
        WITH t AS (
          SELECT e.experiment_id, e.split, e.fault_type, e.root_cause_service,
                 count(*) FILTER (WHERE l.ts >= e.fault_start AND l.ts <= e.fault_end) AS n_f,
                 count(*) FILTER (WHERE l.ts >= e.fault_start AND l.ts <= e.fault_end
                                  AND ((l.outcome IS NOT NULL AND l.outcome <> 'ok') OR l.status >= 500 OR l.level <> 'info')) AS e_f,
                 count(*) FILTER (WHERE l.ts < e.fault_start) AS n_w,
                 count(*) FILTER (WHERE l.ts < e.fault_start
                                  AND ((l.outcome IS NOT NULL AND l.outcome <> 'ok') OR l.status >= 500 OR l.level <> 'info')) AS e_w
          FROM exp e JOIN logs l USING (experiment_id) GROUP BY ALL)
        SELECT experiment_id, split, fault_type, root_cause_service, n_f, e_f, n_w, e_w FROM t ORDER BY 1""")
    pct = lambda a, b: "%.1f%%" % (100.0 * a / b) if b else "—"
    L.append(table(["Эксперимент", "Split", "Тип", "Причина", "Ошибок в сбое", "Ошибок до сбоя", "Заметно по логам"],
                   [[a, s, f, c, "%d из %d (%s)" % (ef, nf, pct(ef, nf)), "%d из %d (%s)" % (ew, nw, pct(ew, nw)),
                     "да" if nf and (ef / nf) > 3 * (ew / nw if nw else 0) + 0.01 else "нет"]
                    for a, s, f, c, nf, ef, nw, ew in vis]))

    L.append("\n## 8. Ground truth и эталонные записи\n")
    ev = q("SELECT experiment_id, fault_type, split, len(evidence_records) + coalesce(json_array_length(metric_evidence), 0) FROM exp ORDER BY 1")
    L.append("Экспериментов без эталонных записей: %d из %d.\n" % (sum(1 for r in ev if r[3] == 0), len(ev)))
    L.append(table(["Эксперимент", "Тип", "Split", "Эталонных записей"], ev))

    L.append("\n## 9. Окна для методов\n")
    mdb = data / "telemetry.duckdb"
    if mdb.exists():
        m = duckdb.connect(str(mdb), read_only=True)
        w = m.execute("""SELECT count(*), min(epoch(win_to) - epoch(win_from)), avg(epoch(win_to) - epoch(win_from)),
                                max(epoch(win_to) - epoch(win_from)) FROM windows""").fetchone()
        L.append("Окон: %d. Длина окна, с: мин %.0f, средняя %.0f, макс %.0f. Запас до сбоя 20–28 с и после 5–12 с, "
                 "случайный, но детерминирован по ID эксперимента. БД методов содержит только таблицы logs, metrics, windows." % w)
        m.close()
    else:
        L.append("`telemetry.duckdb` не найден.")

    L.append("\n## 10. Работа collector\n")
    reps = []
    for f in sorted((data / "raw").glob("*/collector_report.json")):
        try:
            reps.append(json.loads(f.read_text()))
        except Exception:
            pass
    if reps:
        agg = {}
        for r in reps:
            for svc, s in r.get("services", {}).items():
                for k, v in s.items():
                    if isinstance(v, (int, float)):
                        agg[k] = agg.get(k, 0) + v
        L.append("Отчётов: %d. Сумма по всем сервисам и экспериментам:\n" % len(reps))
        L.append(table(["Счётчик", "Значение"], sorted(agg.items())))
        bad = [k for k in ("unparsed_lines", "schema_errors", "malformed_metric_lines") if agg.get(k)]
        L.append("\n" + ("Нарушения контракта: %s." % ", ".join(bad) if bad else "Нарушений контракта нет: строки без разбора, ошибки схемы и битые метрики отсутствуют."))
        L.append("\nПереподключений к логам (рестарты контейнеров, crash): %d, пропущенных дублей: %d, неудачных скрейпов (`up=0`): %d."
                 % (agg.get("reconnects", 0), agg.get("duplicates_skipped", 0), agg.get("scrapes_failed", 0)))
    else:
        L.append("Отчёты `collector_report.json` не найдены.")

    L.append("\n## 11. Известные ограничения\n")
    L.append("- Метрики контейнеров (`container_cpu_percent`, `container_memory_bytes`) приходят из `docker stats` примерно раз в 2–2,5 с, остальные метрики раз в секунду.")
    L.append("- Во время crash метрик нет вовсе (кроме `up=0`), это не ошибка сбора.")
    L.append("- У postgres нет логов, только метрики контейнера.")
    L.append("- `record_id` назначает collector по порядку строк в логе сервиса, поэтому он стабилен только внутри одного сбора.")
    return "\n".join(L) + "\n", ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data_real")
    ap.add_argument("--out", default=None)
    ap.add_argument("--min-records", type=int, default=1000000)
    a = ap.parse_args()
    text, ok = build(a.data, a.min_records)
    out = pathlib.Path(a.out or (pathlib.Path(a.data) / "QUALITY_REPORT.md"))
    out.write_text(text)
    print("report: %s (checks %s)" % (out, "OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

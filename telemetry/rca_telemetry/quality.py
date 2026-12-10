"""Проверки качества датасета.

Запуск:  python -m rca_telemetry.quality --data data [--min-records 1000000]
Код возврата 1, если есть провалившиеся проверки.
"""
import argparse
import sys

import duckdb

SERVICES = ["gateway", "orders", "inventory", "payments"]


def run_checks(data_dir, min_records=0):
    root = "%s/parquet" % data_dir
    con = duckdb.connect()
    con.execute("CREATE VIEW logs AS SELECT * FROM read_parquet('%s/logs/*.parquet')" % root)
    con.execute("CREATE VIEW metrics AS SELECT * FROM read_parquet('%s/metrics/*.parquet')" % root)
    con.execute("CREATE VIEW exp AS SELECT * FROM read_parquet('%s/private/experiments.parquet')" % data_dir)
    one = lambda sql: con.execute(sql).fetchone()[0]
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    n_logs, n_metrics = one("SELECT count(*) FROM logs"), one("SELECT count(*) FROM metrics")
    n_exp = one("SELECT count(DISTINCT experiment_id) FROM logs")
    add("объём датасета", n_logs + n_metrics >= min_records,
        "logs=%d metrics=%d всего=%d (нужно >= %d), экспериментов=%d" % (n_logs, n_metrics, n_logs + n_metrics, min_records, n_exp))
    dup = one("SELECT count(*) FROM (SELECT record_id FROM logs GROUP BY record_id HAVING count(*) > 1)")
    add("record_id уникален", dup == 0, "дублей: %d" % dup)
    nulls = one("SELECT count(*) FROM logs WHERE record_id IS NULL OR experiment_id IS NULL OR ts IS NULL OR service IS NULL")
    add("обязательные поля логов", nulls == 0, "строк с NULL: %d" % nulls)
    bad_pref = one("SELECT count(*) FROM logs WHERE NOT starts_with(record_id, experiment_id || ':' || service || ':')")
    add("формат record_id", bad_pref == 0, "строк с неверным префиксом: %d" % bad_pref)
    miss_req = one("SELECT count(*) FROM logs WHERE request_id IS NULL AND event <> 'lifecycle'")
    add("request_id вне lifecycle", miss_req == 0, "строк без request_id: %d" % miss_req)
    bad_svc = one("SELECT count(*) FROM logs WHERE service NOT IN ('gateway','orders','inventory','payments')")
    add("значения service в логах", bad_svc == 0, "неизвестных: %d" % bad_svc)

    miss = con.execute("""
        SELECT e.experiment_id, s.service FROM (SELECT DISTINCT experiment_id FROM exp) e
        CROSS JOIN (SELECT unnest(['gateway','orders','inventory','payments']) AS service) s
        WHERE NOT EXISTS (SELECT 1 FROM logs l WHERE l.experiment_id = e.experiment_id AND l.service = s.service)""").fetchall()
    add("все 4 сервиса есть в логах каждого эксперимента", not miss, "пропущено: %s" % miss[:5])
    nometa = con.execute("""SELECT DISTINCT experiment_id FROM logs
                            WHERE experiment_id NOT IN (SELECT experiment_id FROM exp)""").fetchall()
    add("у каждого эксперимента есть ground truth", not nometa, "без ground truth: %s" % nometa[:5])
    nolog = con.execute("""SELECT experiment_id FROM exp
                           WHERE experiment_id NOT IN (SELECT DISTINCT experiment_id FROM metrics)""").fetchall()
    add("у каждого эксперимента есть метрики", not nolog, "без метрик: %s" % nolog[:5])

    out = one("""SELECT count(*) FROM logs l JOIN exp e USING (experiment_id)
                 WHERE l.ts < e.warmup_start - INTERVAL 5 SECOND OR l.ts > e.recovery_end + INTERVAL 10 SECOND""")
    add("логи внутри окна эксперимента", out == 0, "вне окна: %d" % out)
    outm = one("""SELECT count(*) FROM metrics m JOIN exp e USING (experiment_id)
                  WHERE m."timestamp" < e.warmup_start - INTERVAL 5 SECOND
                     OR m."timestamp" > e.recovery_end + INTERVAL 10 SECOND""")
    add("метрики внутри окна эксперимента", outm == 0, "вне окна: %d" % outm)

    # crash: у упавшего сервиса должны быть пропуски метрик во время сбоя, а не нули
    crash = con.execute("SELECT experiment_id, root_cause_service, fault_start, fault_end FROM exp WHERE fault_type = 'crash'").fetchall()
    bad = []
    for eid, svc, fs, fe in crash:
        n_in = con.execute("""SELECT count(*) FROM metrics WHERE experiment_id = ? AND service = ? AND metric <> 'up'
                              AND "timestamp" > ? + INTERVAL 1 SECOND AND "timestamp" < ? """, [eid, svc, fs, fe]).fetchone()[0]
        zeros = con.execute("""SELECT count(*) FROM metrics WHERE experiment_id = ? AND service = ?
                               AND "timestamp" > ? + INTERVAL 1 SECOND AND "timestamp" < ? AND value = 0 AND metric <> 'up'""",
                            [eid, svc, fs, fe]).fetchone()[0]
        if n_in or zeros:
            bad.append((eid, n_in, zeros))
    add("crash: пропуски метрик, а не нули", not bad, "нарушения (эксп., строк, нулей): %s" % bad[:5] if bad else "ок, crash-экспериментов: %d" % len(crash))

    nonmono = one("""
        SELECT count(*) FROM (
          SELECT value, lag(value) OVER (PARTITION BY experiment_id, service, labels ORDER BY "timestamp") AS pv
          FROM metrics WHERE metric = 'http_requests_total') WHERE pv IS NOT NULL AND value < pv""")
    n_crash_resets = len(crash)
    add("счётчики монотонны (кроме рестартов после crash)", nonmono <= n_crash_resets * 20,
        "падений значения: %d (допустимо только после рестарта crash, экспериментов crash: %d)" % (nonmono, n_crash_resets))

    import json as _json
    bad_labels = [l for (l,) in con.execute("SELECT DISTINCT labels FROM metrics").fetchall()
                  if l != _json.dumps(_json.loads(l), sort_keys=True, separators=(",", ":"))]
    add("labels: JSON с отсортированными ключами", not bad_labels, "неканоничных: %d %s" % (len(bad_labels), bad_labels[:2]))
    zero_stats = one("SELECT count(*) FROM metrics WHERE metric = 'container_memory_bytes' AND value = 0")
    add("docker stats: нет нулей остановленных контейнеров", zero_stats == 0,
        "строк с нулевой памятью: %d (нулевой CPU у простаивающего контейнера допустим)" % zero_stats)
    pg_logs = one("SELECT count(*) FROM logs WHERE service = 'postgres'")
    add("у postgres нет логов", pg_logs == 0, "строк: %d" % pg_logs)

    up0 = con.execute("""SELECT count(*) FROM exp e JOIN metrics m ON m.experiment_id = e.experiment_id
                         AND m.service = e.root_cause_service AND m.metric = 'up' AND m.value = 0
                         WHERE e.fault_type = 'crash'""").fetchone()[0]
    add("crash: у упавшего сервиса есть up=0", up0 > 0 or not crash, "строк up=0: %d" % up0)
    import os
    if os.path.exists("%s/telemetry.duckdb" % data_dir):
        mdb = duckdb.connect("%s/telemetry.duckdb" % data_dir, read_only=True)
        tabs = sorted(r[0] for r in mdb.execute("SELECT table_name FROM information_schema.tables").fetchall())
        add("БД методов без ground truth", tabs == ["logs", "metrics", "windows"], "таблицы: %s" % tabs)
        mdb.close()

    bad_ev = con.execute("""
        SELECT e.experiment_id, r.rid FROM (SELECT experiment_id, unnest(evidence_records) AS rid FROM exp) r
        JOIN exp e USING (experiment_id)
        WHERE r.rid NOT IN (SELECT record_id FROM logs l WHERE l.experiment_id = e.experiment_id)""").fetchall()
    n_ev = one("SELECT coalesce(sum(len(evidence_records)), 0) FROM exp")
    add("evidence_records ссылаются на существующие записи", not bad_ev, "всего эталонных записей: %d, битых: %d %s" % (n_ev, len(bad_ev), bad_ev[:3]))

    from pathlib import Path
    import json
    manifest = Path(data_dir) / "private/manifest.json"
    if manifest.exists():
        from .dataset import validate_dataset
        result = validate_dataset(data_dir, set(json.loads(manifest.read_text())["expected_ids"]))
        add("полнота и пригодность по manifest", result["ok"], str(result))
    per_exp = con.execute("""SELECT experiment_id, count(*) AS n FROM logs GROUP BY 1 ORDER BY 1""").fetchall()
    return checks, {"logs": n_logs, "metrics": n_metrics, "experiments": n_exp,
                    "logs_per_experiment_min": min((n for _, n in per_exp), default=0),
                    "logs_per_experiment_max": max((n for _, n in per_exp), default=0)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--min-records", type=int, default=0)
    a = ap.parse_args()
    checks, stats = run_checks(a.data, a.min_records)
    for c in checks:
        print("[%s] %s: %s" % ("OK " if c["ok"] else "FAIL", c["check"], c["detail"]))
    print(stats)
    sys.exit(0 if all(c["ok"] for c in checks) else 1)


if __name__ == "__main__":
    main()

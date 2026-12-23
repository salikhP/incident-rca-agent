"""JSONL (выход collector) -> Parquet.

  data/raw/<EXP>/logs.jsonl     -> data/parquet/logs/<EXP>.parquet
  data/raw/<EXP>/metrics.jsonl  -> data/parquet/metrics/<EXP>.parquet
  data/private/ground_truth/*.json -> data/private/experiments.parquet

Запуск:  python -m rca_telemetry.convert --data data
"""
import argparse
import datetime as dt
import pathlib
import random

import duckdb

TS_FMT = "%Y-%m-%dT%H:%M:%S.%gZ"

LOG_COLUMNS = {
    "record_id": "VARCHAR", "experiment_id": "VARCHAR", "ts": "VARCHAR", "level": "VARCHAR",
    "service": "VARCHAR", "event": "VARCHAR", "request_id": "VARCHAR", "msg": "VARCHAR",
    "caller": "VARCHAR", "method": "VARCHAR", "route": "VARCHAR", "status": "INTEGER",
    "latency_ms": "DOUBLE", "error_code": "VARCHAR", "target": "VARCHAR", "attempt": "INTEGER",
    "outcome": "VARCHAR", "error": "VARCHAR", "op": "VARCHAR", "table": "VARCHAR",
    "pool_wait_ms": "DOUBLE", "phase": "VARCHAR", "version": "VARCHAR",
}
METRIC_COLUMNS = {
    "experiment_id": "VARCHAR", "timestamp": "VARCHAR", "service": "VARCHAR",
    "metric": "VARCHAR", "labels": "VARCHAR", "value": "DOUBLE",
}


def _cols_sql(cols):
    return "{" + ", ".join("'%s': '%s'" % (k, v) for k, v in cols.items()) + "}"


def _select_logs(src):
    names = []
    for c in LOG_COLUMNS:
        if c == "ts":
            names.append("strptime(ts, '%s') AS ts" % TS_FMT)
        else:
            names.append('"%s"' % c)
    return "SELECT %s FROM read_json('%s', format='newline_delimited', columns=%s, ignore_errors=false)" % (
        ", ".join(names), src, _cols_sql(LOG_COLUMNS))


def _select_metrics(src):
    names = []
    for c in METRIC_COLUMNS:
        if c == "timestamp":
            names.append("strptime(\"timestamp\", '%s') AS \"timestamp\"" % TS_FMT)
        else:
            names.append('"%s"' % c)
    return "SELECT %s FROM read_json('%s', format='newline_delimited', columns=%s)" % (
        ", ".join(names), src, _cols_sql(METRIC_COLUMNS))


def convert(data_dir):
    data = pathlib.Path(data_dir)
    out = data / "parquet"
    (out / "logs").mkdir(parents=True, exist_ok=True)
    (out / "metrics").mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    done = []
    raw = data / "raw"
    for exp_dir in (sorted(raw.iterdir()) if raw.exists() else []):  # без raw пересборка только БД методов
        if not exp_dir.is_dir():
            continue
        exp = exp_dir.name
        for kind, sel, order in (("logs", _select_logs, "service, ts, record_id"),
                                 ("metrics", _select_metrics, "\"timestamp\", service, metric")):
            src = exp_dir / (kind + ".jsonl")
            if not src.exists():
                continue
            dst = out / kind / (exp + ".parquet")
            con.execute("COPY (SELECT * FROM (%s) ORDER BY %s) TO '%s' (FORMAT PARQUET, COMPRESSION ZSTD)"
                        % (sel(src), order, dst))
        done.append(exp)
    private = data / "private"
    private.mkdir(parents=True, exist_ok=True)
    gt = list((private / "ground_truth").glob("*.json"))
    if gt and raw.exists():
        con.execute(
            """COPY (
                 SELECT experiment_id, split, root_cause_service, fault_type, affected_services,
                        fault_params, COALESCE(evidence_records, []::VARCHAR[]) AS evidence_records,
                        COALESCE(metric_evidence, '[]'::JSON) AS metric_evidence,
                        strptime(warmup_start, '%s') AS warmup_start, strptime(fault_start, '%s') AS fault_start,
                        strptime(fault_end, '%s') AS fault_end, strptime(recovery_end, '%s') AS recovery_end
                 FROM read_json('%s/*.json', format='auto', columns={'experiment_id':'VARCHAR','split':'VARCHAR','root_cause_service':'VARCHAR','fault_type':'VARCHAR','affected_services':'VARCHAR[]','fault_params':'JSON','evidence_records':'VARCHAR[]','metric_evidence':'JSON','warmup_start':'VARCHAR','fault_start':'VARCHAR','fault_end':'VARCHAR','recovery_end':'VARCHAR'})
                 ORDER BY experiment_id
               ) TO '%s' (FORMAT PARQUET)"""
            % (TS_FMT, TS_FMT, TS_FMT, TS_FMT, private / "ground_truth", private / "experiments.parquet"))
    return done


def build_method_db(data_dir, before_s=(20, 28), after_s=(5, 12)):
    """Строит data/telemetry.duckdb для методов: только logs, metrics и windows.

    Ground truth в эту БД не попадает. Окно аномалии (windows) считается здесь один раз:
    запас случайный, но детерминирован по ID эксперимента, окно обрезано по данным.
    """
    data = pathlib.Path(data_dir)
    pq, private = data / "parquet", data / "private"
    db = data / "telemetry.duckdb"
    for f in (db, pathlib.Path(str(db) + ".wal")):
        if f.exists():
            f.unlink()
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE logs AS SELECT * FROM read_parquet('%s/logs/*.parquet')" % pq)
    con.execute("CREATE TABLE metrics AS SELECT * FROM read_parquet('%s/metrics/*.parquet')" % pq)
    con.execute("CREATE TABLE windows (experiment_id VARCHAR, win_from TIMESTAMP, win_to TIMESTAMP)")
    exps = con.execute("SELECT experiment_id, fault_start, fault_end FROM read_parquet('%s/experiments.parquet')"
                       % private).fetchall()
    for eid, fs, fe in exps:
        rng = random.Random(eid)
        lo = fs - dt.timedelta(seconds=rng.uniform(*before_s))
        hi = fe + dt.timedelta(seconds=rng.uniform(*after_s))
        b = con.execute("SELECT min(ts), max(ts) FROM logs WHERE experiment_id = ?", [eid]).fetchone()
        if b[0] is not None:
            lo, hi = max(lo, b[0]), min(hi, b[1])
        con.execute("INSERT INTO windows VALUES (?, ?, ?)", [eid, lo, hi])
    con.close()
    return db


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--window-before", default="20,28", help="запас до аномалии, с: мин,макс")
    ap.add_argument("--window-after", default="5,12", help="запас после аномалии, с: мин,макс")
    a = ap.parse_args()
    done = convert(a.data)
    pair = lambda x: tuple(float(v) for v in x.split(","))
    build_method_db(a.data, pair(a.window_before), pair(a.window_after))
    print("converted %d experiments: %s" % (len(done), ", ".join(done) or "-"))
    print("built %s/telemetry.duckdb" % a.data)


if __name__ == "__main__":
    main()

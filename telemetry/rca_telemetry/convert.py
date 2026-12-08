"""JSONL (выход collector) -> Parquet.

  data/raw/<EXP>/logs.jsonl     -> data/parquet/logs/<EXP>.parquet
  data/raw/<EXP>/metrics.jsonl  -> data/parquet/metrics/<EXP>.parquet
  data/ground_truth/*.json      -> data/parquet/experiments.parquet

Запуск:  python -m rca_telemetry.convert --data data
"""
import argparse
import pathlib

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
    for exp_dir in sorted((data / "raw").iterdir()):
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
    gt = list((data / "ground_truth").glob("*.json"))
    if gt:
        con.execute(
            """COPY (
                 SELECT experiment_id, split, root_cause_service, fault_type, affected_services,
                        fault_params,
                        strptime(warmup_start, '%s') AS warmup_start, strptime(fault_start, '%s') AS fault_start,
                        strptime(fault_end, '%s') AS fault_end, strptime(recovery_end, '%s') AS recovery_end
                 FROM read_json('%s/*.json', format='auto', columns={'experiment_id':'VARCHAR','split':'VARCHAR','root_cause_service':'VARCHAR','fault_type':'VARCHAR','affected_services':'VARCHAR[]','fault_params':'JSON','warmup_start':'VARCHAR','fault_start':'VARCHAR','fault_end':'VARCHAR','recovery_end':'VARCHAR'})
                 ORDER BY experiment_id
               ) TO '%s' (FORMAT PARQUET)"""
            % (TS_FMT, TS_FMT, TS_FMT, TS_FMT, data / "ground_truth", out / "experiments.parquet"))
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    a = ap.parse_args()
    done = convert(a.data)
    print("converted %d experiments: %s" % (len(done), ", ".join(done)))


if __name__ == "__main__":
    main()

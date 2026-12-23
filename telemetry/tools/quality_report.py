"""Dataset quality report (Markdown).

Usage:  python tools/quality_report.py --data data_real --out data_real/QUALITY_REPORT.md [--min-records 1000000]
Requires: data/parquet, data/private/experiments.parquet; collector_report.json in data/raw/<EXP>/ is optional.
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
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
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

    L.append("# Dataset quality report\n")
    L.append("Source: `%s`. Generated automatically (`tools/quality_report.py`).\n" % data)
    L.append("## 1. Summary\n")
    L.append(table(["Indicator", "Value"], [
        ["Experiments", stats["experiments"]],
        ["Logs", "{:,}".format(stats["logs"])],
        ["Metric points", "{:,}".format(stats["metrics"])],
        ["Total records", "{:,}".format(total) + (" (1M+ target: %s)" % ("met" if total >= 1000000 else "NOT met"))],
        ["Logs per experiment (min–max)", "%d–%d" % (stats["logs_per_experiment_min"], stats["logs_per_experiment_max"])],
        ["Quality checks", "%d of %d passed" % (sum(c["ok"] for c in checks), len(checks))],
        ["Raw JSONL size", human(dir_size(data / "raw"))],
        ["Parquet size", human(dir_size(data / "parquet"))],
        ["telemetry.duckdb size", human((data / "telemetry.duckdb").stat().st_size) if (data / "telemetry.duckdb").exists() else "—"],
    ]))

    L.append("\n## 2. Quality checks\n")
    L.append(table(["", "Check", "Result"], [["OK" if c["ok"] else "**FAIL**", c["check"], c["detail"]] for c in checks]))
    L.append("\n" + ("All checks passed." if ok else "**Some checks failed.**"))

    L.append("\n## 3. Composition by fault type\n")
    rows = q("""SELECT e.split, e.fault_type, count(*) AS n,
                       sum(len(e.evidence_records) + coalesce(json_array_length(e.metric_evidence), 0)) AS ev
                FROM exp e GROUP BY 1, 2 ORDER BY 1, 2""")
    counts = {(s, f): (n, ev) for s, f, n, ev in rows}
    per = q("""SELECT e.split, e.fault_type,
                      (SELECT count(*) FROM logs l WHERE l.experiment_id IN (SELECT experiment_id FROM exp x WHERE x.split = e.split AND x.fault_type = e.fault_type)),
                      (SELECT count(*) FROM metrics m WHERE m.experiment_id IN (SELECT experiment_id FROM exp x WHERE x.split = e.split AND x.fault_type = e.fault_type))
               FROM (SELECT DISTINCT split, fault_type FROM exp) e ORDER BY 1, 2""")
    L.append(table(["Split", "Fault type", "Experiments", "Logs", "Metrics", "Reference records"],
                   [[s, f, counts[(s, f)][0], a, b, counts[(s, f)][1]] for s, f, a, b in per]))

    L.append("\n## 4. Root cause coverage\n")
    L.append(table(["Root cause service", "Experiments"], q("SELECT root_cause_service, count(*) FROM exp GROUP BY 1 ORDER BY 1")))

    L.append("\n## 5. Logs by service and event\n")
    L.append(table(["Service", "http_request", "upstream_call", "db_query", "lifecycle", "Total"], q("""
        SELECT service,
               count(*) FILTER (WHERE event = 'http_request'), count(*) FILTER (WHERE event = 'upstream_call'),
               count(*) FILTER (WHERE event = 'db_query'), count(*) FILTER (WHERE event = 'lifecycle'), count(*)
        FROM logs GROUP BY 1 ORDER BY 1""")))
    L.append("\nLog levels: " + ", ".join("%s=%d" % r for r in q("SELECT level, count(*) FROM logs GROUP BY 1 ORDER BY 2 DESC")))
    L.append("\n\nupstream_call and db_query outcomes: " + ", ".join(
        "%s=%d" % r for r in q("SELECT outcome, count(*) FROM logs WHERE outcome IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")))

    L.append("\n## 6. Metrics\n")
    L.append(table(["Metric", "Points", "Services"], q("""
        SELECT metric, count(*), count(DISTINCT service) FROM metrics GROUP BY 1 ORDER BY 2 DESC""")))

    L.append("\n## 7. Fault visibility in the data\n")
    L.append("Share of error logs (`outcome` not `ok`, `status` ≥ 500 or `level` not `info`) in the fault window and in warmup. "
             "If the fault window has no errors, the fault cannot be found from logs: this is expected for memory leaks and "
             "light CPU load, but suspicious for other types.\n")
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
    L.append(table(["Experiment", "Split", "Type", "Root cause", "Errors during fault", "Errors before fault", "Visible in logs"],
                   [[a, s, f, c, "%d of %d (%s)" % (ef, nf, pct(ef, nf)), "%d of %d (%s)" % (ew, nw, pct(ew, nw)),
                     "yes" if nf and (ef / nf) > 3 * (ew / nw if nw else 0) + 0.01 else "no"]
                    for a, s, f, c, nf, ef, nw, ew in vis]))

    L.append("\n## 8. Ground truth and reference records\n")
    ev = q("SELECT experiment_id, fault_type, split, len(evidence_records) + coalesce(json_array_length(metric_evidence), 0) FROM exp ORDER BY 1")
    L.append("Experiments without reference records: %d of %d.\n" % (sum(1 for r in ev if r[3] == 0), len(ev)))
    L.append(table(["Experiment", "Type", "Split", "Reference records"], ev))

    L.append("\n## 9. Windows for methods\n")
    mdb = data / "telemetry.duckdb"
    if mdb.exists():
        m = duckdb.connect(str(mdb), read_only=True)
        w = m.execute("""SELECT count(*), min(epoch(win_to) - epoch(win_from)), avg(epoch(win_to) - epoch(win_from)),
                                max(epoch(win_to) - epoch(win_from)) FROM windows""").fetchone()
        L.append("Windows: %d. Window length, s: min %.0f, mean %.0f, max %.0f. Margin 20–28 s before the fault and 5–12 s after, "
                 "random but deterministic by experiment ID. The methods database contains only the logs, metrics and windows tables." % w)
        m.close()
    else:
        L.append("`telemetry.duckdb` not found.")

    L.append("\n## 10. Collector statistics\n")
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
        L.append("Reports: %d. Totals over all services and experiments:\n" % len(reps))
        L.append(table(["Counter", "Value"], sorted(agg.items())))
        bad = [k for k in ("unparsed_lines", "schema_errors", "malformed_metric_lines") if agg.get(k)]
        L.append("\n" + ("Contract violations: %s." % ", ".join(bad) if bad else "No contract violations: no unparsed lines, schema errors or malformed metrics."))
        L.append("\nLog reconnects (container restarts, crash): %d, duplicates skipped: %d, failed scrapes (`up=0`): %d."
                 % (agg.get("reconnects", 0), agg.get("duplicates_skipped", 0), agg.get("scrapes_failed", 0)))
    else:
        L.append("No `collector_report.json` reports found.")

    L.append("\n## 11. Known limitations\n")
    L.append("- Container metrics (`container_cpu_percent`, `container_memory_bytes`) come from `docker stats` about every 2–2.5 s, other metrics every second.")
    L.append("- During a crash there are no metrics at all (except `up=0`); this is not a collection error.")
    L.append("- postgres has no logs, only container metrics.")
    L.append("- `record_id` is assigned by the collector from line order in the service log, so it is stable only within one collection.")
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

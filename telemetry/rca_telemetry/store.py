"""Слой доступа к телеметрии через DuckDB.

Telemetry          - для агента и бейзлайнов: только logs и metrics (ground truth не виден).
GroundTruthStore   - для evaluation runner: Telemetry + get_ground_truth().

Время во всех функциях: ISO-строка RFC 3339 (UTC) или datetime; на выходе ISO-строки с миллисекундами.
"""
import datetime as dt
import json
import pathlib
import random

import duckdb

LOG_FIELDS = ["record_id", "experiment_id", "ts", "level", "service", "event", "request_id", "msg",
              "caller", "method", "route", "status", "latency_ms", "error_code", "target", "attempt",
              "outcome", "error", "op", "table", "pool_wait_ms", "phase", "version"]


def _to_dt(x):
    if x is None or isinstance(x, dt.datetime):
        return x.replace(tzinfo=None) if x is not None and x.tzinfo else x
    return dt.datetime.strptime(x.replace("Z", ""), "%Y-%m-%dT%H:%M:%S.%f" if "." in x else "%Y-%m-%dT%H:%M:%S")


def _iso(x):
    if x is None:
        return None
    return x.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (x.microsecond // 1000)


class Telemetry:
    def __init__(self, data_dir="data"):
        self.root = pathlib.Path(data_dir) / "parquet"
        self.con = duckdb.connect()
        self.con.execute("CREATE VIEW logs AS SELECT * FROM read_parquet('%s/logs/*.parquet')" % self.root)
        self.con.execute("CREATE VIEW metrics AS SELECT * FROM read_parquet('%s/metrics/*.parquet')" % self.root)
        self._exp_path = self.root / "experiments.parquet"

    # ------------------------------------------------------------------ служебное
    def _q(self, sql, params=()):
        cur = self.con.execute(sql, list(params))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    @staticmethod
    def _range(col, t_from, t_to, where, params):
        if t_from is not None:
            where.append("%s >= ?" % col)
            params.append(_to_dt(t_from))
        if t_to is not None:
            where.append("%s <= ?" % col)
            params.append(_to_dt(t_to))

    def list_experiments(self):
        return [r["experiment_id"] for r in self._q("SELECT DISTINCT experiment_id FROM logs ORDER BY 1")]

    def services(self, experiment_id):
        return [r["service"] for r in self._q(
            "SELECT DISTINCT service FROM metrics WHERE experiment_id = ? ORDER BY 1", [experiment_id])]

    # ------------------------------------------------------------------ окно
    def get_window(self, experiment_id, before_s=(45, 75), after_s=(20, 40), seed=0):
        """Окно для методов: запас до аномалии 45-75 с и после 20-40 с (границы из ТЗ Мади).

        Запас случайный, но детерминированный: random с seed от (experiment_id, seed), поэтому
        повторный вызов даёт то же окно, а границы окна не выдают время начала сбоя.
        Окно обрезается по границам собранных данных.
        """
        if not self._exp_path.exists():
            raise FileNotFoundError("experiments.parquet не найден; запустите rca_telemetry.convert")
        r = self.con.execute(
            "SELECT fault_start, fault_end FROM read_parquet(?) WHERE experiment_id = ?",
            [str(self._exp_path), experiment_id]).fetchone()
        if r is None:
            raise KeyError(experiment_id)
        rng = random.Random("%s:%s" % (experiment_id, seed))
        lo = r[0] - dt.timedelta(seconds=rng.uniform(*before_s))
        hi = r[1] + dt.timedelta(seconds=rng.uniform(*after_s))
        b = self.con.execute("SELECT min(ts), max(ts) FROM logs WHERE experiment_id = ?", [experiment_id]).fetchone()
        if b[0] is not None:
            lo, hi = max(lo, b[0]), min(hi, b[1])
        return {"from": _iso(lo), "to": _iso(hi)}

    # ------------------------------------------------------------------ логи
    def get_logs(self, experiment_id, service=None, t_from=None, t_to=None, level=None, event=None,
                 request_id=None, contains=None, outcome=None, min_status=None, limit=200):
        """Строки логов по времени. contains: подстрока в msg/error/error_code/route/target."""
        where, params = ["experiment_id = ?"], [experiment_id]
        for col, val in (("service", service), ("level", level), ("event", event),
                         ("request_id", request_id), ("outcome", outcome)):
            if val is not None:
                where.append("%s = ?" % col)
                params.append(val)
        if min_status is not None:
            where.append("status >= ?")
            params.append(min_status)
        if contains:
            where.append("(msg ILIKE ? OR error ILIKE ? OR error_code ILIKE ? OR route ILIKE ? OR target ILIKE ?)")
            params += ["%" + contains + "%"] * 5
        self._range("ts", t_from, t_to, where, params)
        rows = self._q('SELECT %s FROM logs WHERE %s ORDER BY ts, record_id LIMIT %d' % (
            ", ".join('"%s"' % f for f in LOG_FIELDS), " AND ".join(where), int(limit)), params)
        return [self._clean(r) for r in rows]

    @staticmethod
    def _clean(r):
        out = {}
        for k, v in r.items():
            if isinstance(v, dt.datetime):
                v = _iso(v)
            if v is not None:
                out[k] = v
        return out

    def count_logs(self, experiment_id, service=None, t_from=None, t_to=None, group_by=("service", "event", "level")):
        """Сводка: сколько строк по группам (дешёвый обзор перед чтением строк)."""
        where, params = ["experiment_id = ?"], [experiment_id]
        if service:
            where.append("service = ?")
            params.append(service)
        self._range("ts", t_from, t_to, where, params)
        allowed = {"service", "event", "level", "outcome", "route", "error_code", "target", "status"}
        g = [c for c in group_by if c in allowed]
        rows = self._q("SELECT %s, count(*) AS n FROM logs WHERE %s GROUP BY ALL ORDER BY n DESC" % (
            ", ".join(g), " AND ".join(where)), params)
        return rows

    def record_exists(self, record_id):
        return self.con.execute("SELECT count(*) FROM logs WHERE record_id = ?", [record_id]).fetchone()[0] > 0

    def get_record(self, record_id):
        rows = self.get_logs_by_record(record_id)
        return rows[0] if rows else None

    def get_logs_by_record(self, record_id):
        rows = self._q('SELECT %s FROM logs WHERE record_id = ?' % ", ".join('"%s"' % f for f in LOG_FIELDS),
                       [record_id])
        return [self._clean(r) for r in rows]

    def check_quote(self, record_id, service=None, quote=None, t_from=None, t_to=None):
        """Проверка цитаты агента: запись существует, от нужного сервиса, в окне, цитата встречается в тексте."""
        r = self.get_record(record_id)
        if r is None:
            return {"exists": False}
        res = {"exists": True}
        if service is not None:
            res["service_ok"] = r["service"] == service
        if t_from is not None or t_to is not None:
            ts = _to_dt(r["ts"])
            res["in_window"] = (t_from is None or ts >= _to_dt(t_from)) and (t_to is None or ts <= _to_dt(t_to))
        if quote:
            text = json.dumps(r, ensure_ascii=False).lower()
            res["quote_ok"] = quote.lower() in text
        return res

    # ------------------------------------------------------------------ метрики
    def _metric_filter(self, experiment_id, service, metric, labels, t_from, t_to):
        where, params = ["experiment_id = ?"], [experiment_id]
        if service:
            where.append("service = ?")
            params.append(service)
        if metric:
            where.append("metric = ?")
            params.append(metric)
        for k, v in (labels or {}).items():
            where.append("json_extract_string(labels, '$.%s') = ?" % k.replace("'", ""))
            params.append(str(v))
        self._range('"timestamp"', t_from, t_to, where, params)
        return " AND ".join(where), params

    def list_metrics(self, experiment_id, service=None):
        where, params = "experiment_id = ?", [experiment_id]
        if service:
            where += " AND service = ?"
            params.append(service)
        return [r["metric"] for r in self._q(
            "SELECT DISTINCT metric FROM metrics WHERE %s ORDER BY 1" % where, params)]

    def get_metrics(self, experiment_id, service=None, metric=None, labels=None, t_from=None, t_to=None, limit=1000):
        w, p = self._metric_filter(experiment_id, service, metric, labels, t_from, t_to)
        rows = self._q('SELECT "timestamp", service, metric, labels, value FROM metrics WHERE %s '
                       'ORDER BY "timestamp", service, metric LIMIT %d' % (w, int(limit)), p)
        return [self._clean(r) for r in rows]

    def get_rate(self, experiment_id, service, metric, labels=None, t_from=None, t_to=None):
        """Скорость счётчика (ед/с) по секундам, сумма по всем сериям, подходящим под labels.

        Сброс счётчика (рестарт процесса, значение упало) считается как приращение = новое значение.
        Пропуски скрейпов не превращаются в нули: интервал нормируется на фактическое dt.
        """
        w, p = self._metric_filter(experiment_id, service, metric, labels, t_from, t_to)
        rows = self._q("""
            WITH s AS (
              SELECT "timestamp" AS ts, labels, value,
                     lag(value) OVER (PARTITION BY service, labels ORDER BY "timestamp") AS pv,
                     lag("timestamp") OVER (PARTITION BY service, labels ORDER BY "timestamp") AS pts
              FROM metrics WHERE %s
            ), d AS (
              SELECT ts, labels,
                     CASE WHEN pv IS NULL THEN NULL WHEN value >= pv THEN value - pv ELSE value END AS inc,
                     epoch(ts) - epoch(pts) AS dt
              FROM s
            )
            SELECT ts AS timestamp, sum(inc) / max(dt) AS rate
            FROM d WHERE inc IS NOT NULL AND dt > 0 GROUP BY ts ORDER BY ts""" % w, p)
        return [{"timestamp": _iso(r["timestamp"]), "rate": round(r["rate"], 4)} for r in rows]

    def get_quantile(self, experiment_id, service, metric, q=0.95, labels=None, t_from=None, t_to=None, step_s=None):
        """Квантиль из гистограммы Prometheus (metric без суффикса _bucket), секунды.

        Без step_s один результат на весь интервал, иначе ряд по окнам step_s.
        """
        bucket = metric if metric.endswith("_bucket") else metric + "_bucket"
        w, p = self._metric_filter(experiment_id, service, bucket, labels, t_from, t_to)
        rows = self._q("""
            WITH s AS (
              SELECT "timestamp" AS ts, labels, value,
                     json_extract_string(labels, '$.le') AS le,
                     lag(value) OVER (PARTITION BY service, labels ORDER BY "timestamp") AS pv
              FROM metrics WHERE %s
            )
            SELECT ts, le, sum(CASE WHEN pv IS NULL THEN 0 WHEN value >= pv THEN value - pv ELSE value END) AS inc
            FROM s GROUP BY ts, le""" % w, p)
        if not rows:
            return None if step_s is None else []
        t0 = min(r["ts"] for r in rows)
        groups = {}
        for r in rows:
            k = 0 if step_s is None else int((r["ts"] - t0).total_seconds() // step_s)
            groups.setdefault(k, {}).setdefault(r["le"], 0.0)
            groups[k][r["le"]] += r["inc"]

        def quant(cum):
            les = sorted(((float("inf") if k == "+Inf" else float(k)), v) for k, v in cum.items())
            total = les[-1][1]
            if total <= 0:
                return None
            target, prev_le, prev_c = q * total, 0.0, 0.0
            for le, c in les:
                if c >= target:
                    if le == float("inf"):
                        return prev_le
                    return prev_le + (le - prev_le) * ((target - prev_c) / (c - prev_c) if c > prev_c else 0)
                prev_le, prev_c = le, c
            return prev_le

        if step_s is None:
            v = quant(groups[0])
            return None if v is None else round(v, 4)
        return [{"from": _iso(t0 + dt.timedelta(seconds=k * step_s)), "value": None if quant(g) is None else round(quant(g), 4)}
                for k, g in sorted(groups.items())]

    def metric_summary(self, experiment_id, service, metric, labels=None, t_from=None, t_to=None):
        """min/avg/max/last по gauge-метрике на интервале (для CPU, памяти, пула)."""
        w, p = self._metric_filter(experiment_id, service, metric, labels, t_from, t_to)
        rows = self._q('SELECT min(value) AS min, avg(value) AS avg, max(value) AS max, '
                       'arg_max(value, "timestamp") AS last, count(*) AS n FROM metrics WHERE %s' % w, p)
        return rows[0] if rows and rows[0]["n"] else None

    def check_metric_evidence(self, experiment_id, service, metric, timestamp, labels=None, value=None,
                              tolerance_s=1.5, rel_tol=0.05):
        """Проверка цитаты-метрики: серия (service, metric, labels) есть у ближайшего скрейпа в пределах tolerance_s.

        Одной тройки (service, metric, timestamp) недостаточно: на скрейп приходятся десятки серий,
        поэтому labels обязательны для метрик с лейблами. value (если задан) сверяется с относительной точностью rel_tol.
        """
        ts = _to_dt(timestamp)
        rows = self.get_metrics(experiment_id, service, metric, labels,
                                ts - dt.timedelta(seconds=tolerance_s), ts + dt.timedelta(seconds=tolerance_s), limit=50)
        if labels:
            rows = [r for r in rows if all(json.loads(r["labels"]).get(k) == str(v) for k, v in labels.items())]
        if not rows:
            return {"exists": False}
        res = {"exists": True, "matches": len(rows)}
        if value is not None:
            res["value_ok"] = any(abs(r["value"] - value) <= rel_tol * max(abs(value), 1e-9) for r in rows)
        return res

    def scrape_gaps(self, experiment_id, service, gap_s=3):
        """Пропуски скрейпов дольше gap_s секунд (признак crash или недоступности)."""
        rows = self._q("""
            WITH t AS (SELECT DISTINCT "timestamp" AS ts FROM metrics
                       WHERE experiment_id = ? AND service = ? AND metric = 'up'),
            g AS (SELECT lag(ts) OVER (ORDER BY ts) AS a, ts AS b FROM t)
            SELECT a, b, epoch(b) - epoch(a) AS gap_s FROM g WHERE epoch(b) - epoch(a) > ? ORDER BY a""",
                       [experiment_id, service, gap_s])
        return [{"from": _iso(r["a"]), "to": _iso(r["b"]), "gap_s": round(r["gap_s"], 1)} for r in rows]


class GroundTruthStore(Telemetry):
    """Только для evaluation runner: добавляет доступ к ground truth."""

    def get_ground_truth(self, experiment_id):
        rows = self._q("SELECT * FROM read_parquet(?) WHERE experiment_id = ?", [str(self._exp_path), experiment_id])
        if not rows:
            raise KeyError(experiment_id)
        r = self._clean(rows[0])
        r["fault_params"] = json.loads(r["fault_params"]) if isinstance(r.get("fault_params"), str) else r.get("fault_params")
        return r

    def all_ground_truth(self):
        return [self.get_ground_truth(e) for e in self.list_experiments()]

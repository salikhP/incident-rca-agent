"""Генератор мок-телеметрии в формате collector (см. SCHEMA.md).

Имитирует стенд Алижана: gateway -> orders -> inventory/payments, логи и метрики,
7 типов сбоев, каскады, crash с пропуском метрик и сбросом счётчиков.

Выход:
  <out>/raw/<EXP>/logs.jsonl       строки логов + experiment_id + record_id
  <out>/raw/<EXP>/metrics.jsonl    метрики в длинном формате
  <out>/private/ground_truth/<EXP>.json  фактические времена и ответ (только для evaluation)

Запуск:  python tools/mock_data.py --out data --rps 5
"""
import argparse
import datetime as dt
import json
import math
import pathlib
import random
from collections import defaultdict

SERVICES = ["gateway", "orders", "inventory", "payments"]
BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10]
POOL_MAX = 10
POOL_WAIT_MAX_MS = 500.0   # ожидание соединения дольше -> pool_timeout
DB_QUERY_TIMEOUT_MS = 1000.0
RETRY_PAUSE_MS = 100
RESTART_DELAY_S = 2.5

# (service, method, route) -> шаги: ("db", op, table) | ("call", target, method, route)
HANDLERS = {
    ("gateway", "GET", "/api/products/{product_id}"): [("call", "inventory", "GET", "/v1/products/{product_id}")],
    ("gateway", "POST", "/api/orders"): [("call", "orders", "POST", "/v1/orders")],
    ("gateway", "GET", "/api/orders/{order_id}"): [("call", "orders", "GET", "/v1/orders/{order_id}")],
    ("orders", "POST", "/v1/orders"): [
        ("db", "insert", "orders"),
        ("call", "inventory", "POST", "/v1/reservations"),
        ("call", "payments", "POST", "/v1/charges"),
        ("db", "update", "orders"),
    ],
    ("orders", "GET", "/v1/orders/{order_id}"): [("db", "select", "orders")],
    ("inventory", "GET", "/v1/products/{product_id}"): [("db", "select", "products")],
    ("inventory", "POST", "/v1/reservations"): [("db", "select", "products"), ("db", "update", "products")],
    ("payments", "POST", "/v1/charges"): [("db", "select", "accounts"), ("db", "insert", "charges")],
}

SCENARIOS = [
    dict(id="EXP-001", split="single", service="inventory", type="high_latency", params={"latency_ms": 1500}),
    dict(id="EXP-002", split="single", service="orders", type="db_pool_exhaustion", params={"held_conns": 9}),
    dict(id="EXP-003", split="single", service="payments", type="crash", params={}),
    dict(id="EXP-004", split="single", service="inventory", type="error_rate", params={"rate": 0.6, "status": 500}),
    dict(id="EXP-005", split="single", service="orders", type="cpu_hog", params={"cores": 1}),
    dict(id="EXP-006", split="cascade", service="payments", type="memory_leak", params={"rate_mb_per_s": 2, "max_mb": 150}),
    dict(id="EXP-007", split="single", service="inventory", type="db_slow", params={"latency_ms": 800}),
]


def iso(t):
    d = dt.datetime.fromtimestamp(t, tz=dt.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (d.microsecond // 1000)


class Experiment:
    def __init__(self, sc, t0, rps, warmup, fault, recovery, seed):
        self.sc = sc
        self.rng = random.Random(seed)
        self.t0 = t0
        self.rps = rps
        self.fault_start = t0 + warmup
        self.fault_end = self.fault_start + fault
        self.end = self.fault_end + recovery
        self.logs = defaultdict(list)  # service -> [(ts, dict)]

    # --- состояние сбоя -------------------------------------------------
    def fault(self, svc, t):
        sc = self.sc
        if sc["service"] == svc and self.fault_start <= t < self.fault_end:
            return sc["type"], sc["params"]
        return None, None

    def crashed(self, svc, t):
        return (self.sc["type"] == "crash" and self.sc["service"] == svc
                and self.fault_start <= t < self.fault_end + RESTART_DELAY_S)

    def leaked_mb(self, svc, t):
        if self.sc["type"] != "memory_leak" or self.sc["service"] != svc or t < self.fault_start:
            return 0.0
        p = self.sc["params"]
        return min(p["rate_mb_per_s"] * (min(t, self.fault_end) - self.fault_start), p.get("max_mb", 150))

    # --- логирование -----------------------------------------------------
    def log(self, svc, ts, level, event, rid, msg, **fields):
        row = {"ts": iso(ts), "level": level, "service": svc, "event": event, "request_id": rid, "msg": msg}
        row.update(fields)
        self.logs[svc].append((ts, row))

    # --- БД ----------------------------------------------------------------
    def db(self, svc, t, op, table, rid):
        rng = self.rng
        lat = rng.uniform(0.8, 4.0)
        wait = rng.uniform(0.0, 0.3)
        outcome, err = "ok", None
        ftype, p = self.fault(svc, t)
        if ftype == "db_slow":
            lat += p["latency_ms"] * rng.uniform(0.9, 1.1)
            if rng.random() < 0.35:
                wait += rng.uniform(50, 400)
        elif ftype == "db_pool_exhaustion":
            if rng.random() < 0.25:
                wait, outcome, err = POOL_WAIT_MAX_MS, "pool_timeout", "pool acquire timeout"
            else:
                wait += rng.uniform(100, 450)
        elif ftype == "cpu_hog":
            lat *= 3
        if outcome == "ok" and lat > DB_QUERY_TIMEOUT_MS:
            lat, outcome, err = DB_QUERY_TIMEOUT_MS, "timeout", "query timeout"
        if outcome == "ok" and rng.random() < 0.001:
            outcome, err = "error", "deadlock detected"
        total = lat + wait
        self.log(svc, t + total / 1000, "info" if outcome == "ok" else "error", "db_query", rid,
                 "db query done" if outcome == "ok" else "db query failed",
                 op=op, table=table, pool_wait_ms=round(wait, 1), latency_ms=round(lat, 1),
                 outcome=outcome, error=err)
        return total, outcome == "ok"

    # --- вызов зависимости ------------------------------------------------
    def call(self, caller, target, t, method, route, rid):
        # gateway -> orders: 5 с и без ретраев; остальные вызовы: 1 с на попытку, до 2 попыток
        if caller == "gateway" and target == "orders":
            timeout, max_attempts = 5000.0, 1
        else:
            timeout, max_attempts = 1000.0, 2
        elapsed = 0.0
        outcome, status = "ok", 200
        for attempt in range(1, max_attempts + 1):
            res = self.serve(target, t + elapsed / 1000, caller, method, route, rid)
            if res is None:
                outcome, status, lat = "conn_refused", 0, self.rng.uniform(0.5, 1.5)
                err = "connection refused"
            else:
                st, lat, _ = res
                if lat > timeout:
                    outcome, status, lat, err = "timeout", 0, timeout + self.rng.uniform(0, 3), "context deadline exceeded"
                elif st >= 500:
                    outcome, status, err = "http_error", st, "http status %d" % st
                else:
                    outcome, status, err = "ok", st, None
            retry = outcome != "ok" and attempt < max_attempts
            level = "info" if outcome == "ok" else ("warn" if retry else "error")
            self.log(caller, t + (elapsed + lat) / 1000, level, "upstream_call", rid,
                     "upstream call ok" if outcome == "ok" else "upstream call failed",
                     target=target, method=method, route=route, attempt=attempt, status=status,
                     latency_ms=round(lat, 1), outcome=outcome, error=err)
            elapsed += lat
            if not retry:
                break
            elapsed += RETRY_PAUSE_MS
        return outcome, status, elapsed

    # --- обработка входящего запроса ---------------------------------------
    def serve(self, svc, t, caller, method, route, rid):
        if self.crashed(svc, t):
            return None
        rng = self.rng
        elapsed = rng.uniform(2, 9)
        ftype, p = self.fault(svc, t)
        mult = 1.0 + self.leaked_mb(svc, t) / 120.0
        if ftype == "cpu_hog":
            mult *= rng.uniform(5, 9)
        elapsed *= mult
        if ftype == "high_latency" and rng.random() < p.get("probability", 1.0):
            elapsed += p["latency_ms"] + rng.uniform(0, p.get("jitter_ms", 0))
        status, code = 200 if method == "GET" or route != "/api/orders" else 201, None
        if method == "POST" and svc != "gateway":
            status = 200 if route != "/v1/orders" else 201
        if ftype == "error_rate" and rng.random() < p["rate"]:
            status, code = p.get("status", 500), "internal"
        else:
            for step in HANDLERS[(svc, method, route)]:
                if step[0] == "db":
                    ms, ok = self.db(svc, t + elapsed / 1000, step[1], step[2], rid)
                    elapsed += ms
                    if not ok:
                        status, code = 500, "internal"
                        break
                else:
                    outcome, st, ms = self.call(svc, step[1], t + elapsed / 1000, step[2], step[3], rid)
                    elapsed += ms
                    if outcome != "ok":
                        status, code = {"timeout": (504, "upstream_timeout"),
                                        "conn_refused": (503, "upstream_unavailable")}.get(
                            outcome, (502, "upstream_error"))
                        break
        self.log(svc, t + elapsed / 1000, "error" if status >= 500 else "info", "http_request", rid,
                 "request failed" if status >= 500 else "request done",
                 caller=caller, method=method, route=route, status=status,
                 latency_ms=round(elapsed, 1), error_code=code)
        return status, elapsed, code

    # --- нагрузка ----------------------------------------------------------
    def run_load(self):
        rng = self.rng
        kinds = [("GET", "/api/products/{product_id}")] * 10 + [("POST", "/api/orders")] * 7 + \
                [("GET", "/api/orders/{order_id}")] * 3
        t = self.t0
        while t < self.end:
            for _ in range(max(1, int(rng.gauss(self.rps, self.rps ** 0.5)))):
                ts = t + rng.random()
                method, route = rng.choice(kinds)
                rid = "%032x" % rng.getrandbits(128)
                rid = "%s-%s-7%s-%s-%s" % (rid[:8], rid[8:12], rid[13:16], rid[16:20], rid[20:])
                self.serve("gateway", ts, "client", method, route, rid)
            t += 1
        # lifecycle после рестарта (crash)
        if self.sc["type"] == "crash":
            svc = self.sc["service"]
            self.log(svc, self.fault_end + 0.4, "info", "lifecycle", None, "service starting",
                     phase="starting", version="0.1.0")
            self.log(svc, self.fault_end + RESTART_DELAY_S - 0.3, "info", "lifecycle", None, "service ready",
                     phase="ready", version="0.1.0")

    # --- вывод ---------------------------------------------------------------
    def sorted_logs(self, svc):
        return sorted(self.logs[svc], key=lambda x: x[0])

    def write_logs(self, path, exp_id):
        with open(path, "w") as f:
            for svc in SERVICES:
                for n, (_, row) in enumerate(self.sorted_logs(svc), 1):
                    out = dict(row)
                    out["experiment_id"] = exp_id
                    out["record_id"] = "%s:%s:%d" % (exp_id, svc, n)
                    f.write(json.dumps(out, ensure_ascii=False) + "\n")

    def metrics_rows(self, exp_id):
        rng = self.rng
        rows = []
        n_sec = int(math.ceil(self.end - self.t0))

        def add(ts, svc, metric, labels, value):
            rows.append({"experiment_id": exp_id, "timestamp": iso(ts), "service": svc, "metric": metric,
                         "labels": json.dumps(labels, sort_keys=True, separators=(",", ":")) if labels else "{}",
                         "value": value})

        for svc in SERVICES:
            logs = self.sorted_logs(svc)
            ptr = 0
            http_c, up_c, db_c = defaultdict(float), defaultdict(float), defaultdict(float)
            hist = defaultdict(lambda: {"b": [0] * len(BUCKETS), "sum": 0.0, "n": 0})
            wait_total = cpu_total = 0.0
            was_crashed = False
            for i in range(n_sec):
                ts = self.t0 + i + rng.uniform(0, 0.03)
                if self.crashed(svc, ts):
                    was_crashed = True
                    # скрейп не удался: метрик сервиса нет (пропуск, не нули), есть только up=0
                    add(ts, svc, "up", None, 0)
                    continue
                if was_crashed:  # процесс перезапущен: счётчики с нуля
                    http_c.clear(); up_c.clear(); db_c.clear(); hist.clear()
                    wait_total = cpu_total = 0.0
                    was_crashed = False
                while ptr < len(logs) and logs[ptr][0] <= ts:
                    _, r = logs[ptr]
                    ptr += 1
                    ev = r["event"]
                    if ev == "http_request":
                        http_c[(r["route"], r["method"], str(r["status"]))] += 1
                        h = hist[r["route"]]
                        sec = r["latency_ms"] / 1000
                        h["sum"] += sec
                        h["n"] += 1
                        for k, b in enumerate(BUCKETS):
                            if sec <= b:
                                h["b"][k] += 1
                    elif ev == "upstream_call":
                        up_c[(r["target"], r["outcome"])] += 1
                    elif ev == "db_query":
                        db_c[(r["op"], r["outcome"])] += 1
                        wait_total += r["pool_wait_ms"] / 1000
                for (route, m, st), v in http_c.items():
                    add(ts, svc, "http_requests_total", {"route": route, "method": m, "status": st}, v)
                for route, h in hist.items():
                    for k, b in enumerate(BUCKETS):
                        add(ts, svc, "http_request_duration_seconds_bucket", {"route": route, "le": str(b)}, h["b"][k])
                    add(ts, svc, "http_request_duration_seconds_bucket", {"route": route, "le": "+Inf"}, h["n"])
                    add(ts, svc, "http_request_duration_seconds_sum", {"route": route}, round(h["sum"], 4))
                    add(ts, svc, "http_request_duration_seconds_count", {"route": route}, h["n"])
                for (target, oc), v in up_c.items():
                    add(ts, svc, "upstream_requests_total", {"target": target, "outcome": oc}, v)
                for (op, oc), v in db_c.items():
                    add(ts, svc, "db_queries_total", {"op": op, "outcome": oc}, v)
                ftype, p = self.fault(svc, ts)
                acq = min(POOL_MAX, rng.randint(1, 3) + (p["held_conns"] if ftype == "db_pool_exhaustion" else 0)
                          + (4 if ftype == "db_slow" else 0))
                cpu = rng.uniform(4, 14) + (88 if ftype == "cpu_hog" else 0)
                mem = rng.uniform(52, 60) + self.leaked_mb(svc, ts)
                cpu_total += cpu / 100
                if svc != "gateway":  # у gateway нет своей БД
                    add(ts, svc, "db_pool_acquired_conns", None, acq)
                    add(ts, svc, "db_pool_idle_conns", None, POOL_MAX - acq)
                    add(ts, svc, "db_pool_max_conns", None, POOL_MAX)
                    add(ts, svc, "db_pool_acquire_wait_seconds_total", None, round(wait_total, 4))
                add(ts, svc, "http_inflight_requests", None,
                    rng.randint(0, 3) + (int(self.rps * 0.8) if ftype in ("high_latency", "cpu_hog", "db_slow") else 0))
                add(ts, svc, "go_goroutines", None, rng.randint(18, 40) + (8 if ftype == "cpu_hog" else 0))
                add(ts, svc, "process_cpu_seconds_total", None, round(cpu_total, 3))
                add(ts, svc, "process_resident_memory_bytes", None, int(mem * 1048576))
                add(ts, svc, "container_cpu_percent", None, round(cpu, 2))
                add(ts, svc, "container_memory_bytes", None, int((mem + 8) * 1048576))
                add(ts, svc, "up", None, 1)
        for i in range(n_sec):  # postgres: только docker stats
            ts = self.t0 + i + rng.uniform(0, 0.03)
            add(ts, "postgres", "container_cpu_percent", None, round(rng.uniform(3, 12), 2))
            add(ts, "postgres", "container_memory_bytes", None, int(rng.uniform(300, 320) * 1048576))
        rows.sort(key=lambda r: r["timestamp"])
        return rows

    def ground_truth(self):
        sc = self.sc
        victims = {"inventory": ["orders", "gateway"], "payments": ["orders", "gateway"],
                   "orders": ["gateway"], "gateway": []}[sc["service"]]
        return {
            "experiment_id": sc["id"], "split": sc["split"], "root_cause_service": sc["service"],
            "fault_type": sc["type"], "affected_services": victims, "fault_params": sc["params"],
            "warmup_start": iso(self.t0), "fault_start": iso(self.fault_start),
            "fault_end": iso(self.fault_end), "recovery_end": iso(self.end),
        }


def mark_evidence(sc, gt, logs_path, limit=20):
    """Как runner: record_id строк, оставленных самим сбоем (в окне сбоя, у корневого сервиса или про него)."""
    root, out = sc["service"], []
    with open(logs_path) as f:
        for line in f:
            r = json.loads(line)
            if not (gt["fault_start"] <= r["ts"] <= gt["fault_end"]):
                continue
            own = r["service"] == root and r["event"] in ("http_request", "db_query") and (
                r.get("outcome") not in (None, "ok") or (r.get("status") or 0) >= 500 or (r.get("latency_ms") or 0) > 500
                or (r.get("pool_wait_ms") or 0) > 200)
            about = r["service"] != root and r["event"] == "upstream_call" and r.get("target") == root \
                and r.get("outcome") != "ok"
            if own or about:
                out.append(r["record_id"])
    return out[:limit]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--rps", type=int, default=5)
    ap.add_argument("--warmup", type=int, default=20)
    ap.add_argument("--fault", type=int, default=30)
    ap.add_argument("--recovery", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    (out / "private" / "ground_truth").mkdir(parents=True, exist_ok=True)
    base = dt.datetime(2026, 12, 7, 10, 0, 0, tzinfo=dt.timezone.utc).timestamp()
    for i, sc in enumerate(SCENARIOS):
        e = Experiment(sc, base + i * 600, a.rps, a.warmup, a.fault, a.recovery, a.seed + i)
        e.run_load()
        d = out / "raw" / sc["id"]
        d.mkdir(parents=True, exist_ok=True)
        e.write_logs(d / "logs.jsonl", sc["id"])
        rows = e.metrics_rows(sc["id"])
        with open(d / "metrics.jsonl", "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        gt = e.ground_truth()
        gt["evidence_records"] = mark_evidence(sc, gt, d / "logs.jsonl")
        (out / "private" / "ground_truth" / (sc["id"] + ".json")).write_text(
            json.dumps(gt, indent=2, ensure_ascii=False))
        print("%s %-20s logs=%d metrics=%d" % (sc["id"], sc["type"], sum(len(v) for v in e.logs.values()), len(rows)))


if __name__ == "__main__":
    main()

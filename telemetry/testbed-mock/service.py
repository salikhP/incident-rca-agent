"""Мок-сервис для проверки collector: логи JSONL в stdout в формате контракта Testbed и /metrics.

Не заменяет стенд Алижана. Нужен, чтобы воспроизводимо проверять сбор данных:
kill/start контейнера, сброс счётчиков, пропуски метрик, мусор в stdout.
"""
import http.server
import json
import os
import random
import sys
import threading
import time
import uuid

SERVICE = os.environ.get("SERVICE", "orders")
PORT = int(os.environ.get("PORT", "8080"))
NOISE_LINE = os.environ.get("NOISE_LINE") == "1"
LOG_SLEEP = float(os.environ.get("LOG_SLEEP", "0.05"))
BOOT = uuid.uuid4().hex[:8]
LOCK = threading.Lock()
STATE = {"requests": 0, "errors": 0, "hist": [0] * 4, "sum": 0.0}


def now():
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def emit(**row):
    row.update({"ts": now(), "service": SERVICE})
    sys.stdout.write(json.dumps(row) + "\n")
    sys.stdout.flush()


def logger():
    emit(level="info", event="lifecycle", request_id=None, msg="boot=%s seq=0" % BOOT, phase="starting", version="mock")
    if NOISE_LINE:
        sys.stdout.write("panic: this is not json\n")
        sys.stdout.flush()
    emit(level="info", event="lifecycle", request_id=None, msg="boot=%s seq=0.5" % BOOT, phase="ready", version="mock")
    seq = 0
    while True:
        seq += 1
        lat = random.uniform(2, 30)
        status = 500 if random.random() < 0.05 else 200
        with LOCK:
            STATE["requests"] += 1
            STATE["errors"] += status == 500
            STATE["sum"] += lat / 1000
            for i, b in enumerate((0.01, 0.025, 0.05, 10)):
                if lat / 1000 <= b:
                    STATE["hist"][i] += 1
        kind = seq % 3
        rid = str(uuid.uuid4())
        msg = "boot=%s seq=%d" % (BOOT, seq)
        if kind == 0:
            emit(level="info" if status == 200 else "error", event="http_request", request_id=rid, msg=msg,
                 caller="client", method="GET", route="/api/products/{product_id}", status=status,
                 latency_ms=round(lat, 2), error_code=None if status == 200 else "internal")
        elif kind == 1:
            emit(level="info", event="db_query", request_id=rid, msg=msg, op="select", table="products",
                 pool_wait_ms=0.1, latency_ms=round(lat / 5, 2), outcome="ok", error=None)
        else:
            emit(level="info", event="upstream_call", request_id=rid, msg=msg, target="inventory", method="GET",
                 route="/v1/products/{product_id}", attempt=1, status=200, latency_ms=round(lat, 2),
                 outcome="ok", error=None)
        time.sleep(LOG_SLEEP)


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/metrics":
            with LOCK:
                s = dict(STATE)
                h = list(STATE["hist"])
            # лейблы нарочно в несортированном порядке: collector должен сортировать ключи
            lines = [
                "# HELP http_requests_total Total requests.",
                "# TYPE http_requests_total counter",
                'http_requests_total{status="200",route="/api/products/{product_id}",method="GET"} %d' % (s["requests"] - s["errors"]),
                'http_requests_total{status="500",route="/api/products/{product_id}",method="GET"} %d' % s["errors"],
                'http_request_duration_seconds_bucket{route="/api/products/{product_id}",le="0.01"} %d' % h[0],
                'http_request_duration_seconds_bucket{route="/api/products/{product_id}",le="0.025"} %d' % h[1],
                'http_request_duration_seconds_bucket{route="/api/products/{product_id}",le="0.05"} %d' % h[2],
                'http_request_duration_seconds_bucket{route="/api/products/{product_id}",le="+Inf"} %d' % s["requests"],
                'http_request_duration_seconds_sum{route="/api/products/{product_id}"} %.4f' % s["sum"],
                'http_request_duration_seconds_count{route="/api/products/{product_id}"} %d' % s["requests"],
                "http_inflight_requests 1",
                "go_goroutines %d" % random.randint(10, 20),
                "go_memstats_alloc_bytes %d" % random.randint(1_000_000, 2_000_000),  # не из контракта: должна отфильтроваться
                "process_resident_memory_bytes %d" % random.randint(50_000_000, 60_000_000),
                'http_tricky_label{path="a\\"b}c",z="1"} 1',
            ]
            body = ("\n".join(lines) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/health/"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
        else:
            self.send_response(404)
            self.end_headers()


if __name__ == "__main__":
    threading.Thread(target=logger, daemon=True).start()
    http.server.ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()

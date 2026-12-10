"""Tools the model may call. Thin wrappers over rca_telemetry.Telemetry.

The agent sees only what these functions return: no ground truth, no raw SQL.
Every result is compact JSON, capped in size so one call cannot flood the
context. Times default to the incident window and are clamped to it.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Callable

SERVICES = ("gateway", "orders", "inventory", "payments")
ALL_SERVICES = SERVICES + ("postgres",)  # postgres: container CPU / memory only
FAULT_TYPES = ("high_latency", "error_rate", "db_slow", "db_pool_exhaustion",
               "cpu_hog", "memory_leak", "crash")

MAX_RESULT_CHARS = 12000   # ~3-4k tokens per tool result
MAX_LOG_LINES = 50
MAX_POINTS = 40
LOG_FILTERS = ("level", "event", "outcome", "contains", "min_status", "request_id")
GAUGES_IN_OVERVIEW = ("container_cpu_percent", "container_memory_bytes", "process_resident_memory_bytes",
                      "db_pool_acquired_conns", "go_goroutines", "http_inflight_requests")


class ToolError(ValueError):
    """Bad arguments from the model; returned to it as an error result."""


def parse_ts(x: str) -> dt.datetime:
    return dt.datetime.fromisoformat(x.replace("Z", "+00:00")).replace(tzinfo=None)


def iso(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (d.microsecond // 1000)


def _r(x: Any) -> Any:
    if isinstance(x, float):
        return round(x) if abs(x) >= 1e4 else round(x, 4)
    return x


class Toolbox:
    """Tools for one incident. `telemetry` is rca_telemetry.Telemetry."""

    def __init__(self, telemetry: Any, incident_id: str, window: dict[str, str] | None = None):
        self.t = telemetry
        self.exp = incident_id
        self.window = window or telemetry.get_window(incident_id)
        self.w_from, self.w_to = parse_ts(self.window["from"]), parse_ts(self.window["to"])
        dur = (self.w_to - self.w_from).total_seconds()
        # The window starts 20-28 s before the fault (final data: convert
        # --window-before 20,28), so its first 15 s are always normal operation,
        # the same reference as B1/B2. Short (mock) windows: take a quarter instead.
        self.baseline_s = min(15.0, 0.25 * dur)
        self.calls = 0
        self._handlers: dict[str, Callable[..., Any]] = {
            "get_incident_window": self.get_incident_window,
            "service_overview": self.service_overview,
            "count_logs": self.count_logs,
            "search_logs": self.search_logs,
            "get_log_record": self.get_log_record,
            "metric_series": self.metric_series,
        }

    # ------------------------------------------------------------ dispatch
    def run(self, name: str, args: dict[str, Any] | None) -> tuple[str, bool]:
        """(result text, is_error). Never raises on bad model input."""
        self.calls += 1
        fn = self._handlers.get(name)
        if fn is None:
            return f"error: unknown tool {name!r}; available: {', '.join(self._handlers)}", True
        try:
            out = fn(**(args or {}))
        except ToolError as e:
            return f"error: {e}", True
        except TypeError as e:  # unexpected or missing argument
            return f"error: bad arguments: {e}", True
        text = json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f" ...[truncated at {MAX_RESULT_CHARS} chars: narrow the query]"
        return text, False

    # ------------------------------------------------------------ helpers
    def _time(self, x: Any, default: dt.datetime) -> dt.datetime:
        """ISO string or seconds from window start; clamped to the window."""
        if x is None or x == "":
            d = default
        elif isinstance(x, (int, float)):
            d = self.w_from + dt.timedelta(seconds=float(x))
        else:
            try:
                d = parse_ts(str(x))
            except ValueError:
                raise ToolError(f"bad time {x!r}: use ISO like {self.window['from']} "
                                f"or a number of seconds from the window start")
        return min(max(d, self.w_from), self.w_to)

    def _range(self, t_from: Any, t_to: Any) -> tuple[str, str]:
        a, b = self._time(t_from, self.w_from), self._time(t_to, self.w_to)
        if a > b:
            raise ToolError("t_from is after t_to")
        return iso(a), iso(b)

    @staticmethod
    def _service(s: Any, required: bool = False, allow_postgres: bool = False) -> str | None:
        if s in (None, "") and not required:
            return None
        ok = ALL_SERVICES if allow_postgres else SERVICES
        if s not in ok:
            raise ToolError(f"unknown service {s!r}; one of {', '.join(ok)}")
        return s

    def _offset(self, ts: str) -> float:
        return round((parse_ts(ts) - self.w_from).total_seconds(), 1)

    def _split(self) -> tuple[str, str, str]:
        mid = self.w_from + dt.timedelta(seconds=self.baseline_s)
        return iso(self.w_from), iso(mid), iso(self.w_to)

    def _gauge(self, svc: str, metric: str, a: str, mid: str, b: str) -> dict[str, Any] | None:
        base = self.t.metric_summary(self.exp, svc, metric, t_from=a, t_to=mid)
        rest = self.t.metric_summary(self.exp, svc, metric, t_from=mid, t_to=b)
        if not base and not rest:
            return None
        return {"baseline_avg": _r(base["avg"]) if base else None,
                "rest_max": _r(rest["max"]) if rest else None,
                "last": _r(rest["last"]) if rest else None}

    # ------------------------------------------------------------ tools
    def get_incident_window(self) -> dict[str, Any]:
        return {
            "incident_id": self.exp,
            "window": self.window,
            "duration_s": round((self.w_to - self.w_from).total_seconds(), 1),
            "baseline_s": round(self.baseline_s, 1),
            "note": "the fault starts inside the window, after the baseline part; exact bounds are unknown",
            "metrics": {s: self.t.list_metrics(self.exp, s) for s in self.t.services(self.exp)},
        }

    def service_overview(self) -> dict[str, Any]:
        """Per service: baseline (first baseline_s of the window) vs the rest."""
        a, mid, b = self._split()
        out: dict[str, Any] = {"baseline": [a, mid], "rest": [mid, b], "services": {}}
        for svc in SERVICES:
            out["services"][svc] = self._overview_one(svc, a, mid, b)
        pg = self._gauge("postgres", "container_cpu_percent", a, mid, b)
        if pg:
            out["postgres_container_cpu_percent"] = pg
        return out

    def _overview_one(self, svc: str, a: str, mid: str, b: str) -> dict[str, Any]:
        t, exp = self.t, self.exp
        o: dict[str, Any] = {}
        for part, (x, y) in (("baseline", (a, mid)), ("rest", (mid, b))):
            rows = t.count_logs(exp, service=svc, t_from=x, t_to=y, group_by=("level",))
            o[f"logs_{part}"] = {r["level"]: r["n"] for r in rows}
        rows = t.count_logs(exp, service=svc, t_from=mid, t_to=b,
                            group_by=("event", "outcome", "error_code", "target", "status"))
        o["problems_rest"] = [{k: v for k, v in r.items() if v is not None} for r in rows
                              if r.get("outcome") not in (None, "ok") or r.get("error_code")
                              or (r.get("status") or 0) >= 400][:12]
        first = None
        for level in ("error", "warn"):
            got = t.get_logs(exp, service=svc, level=level, t_from=a, t_to=b, limit=1)
            if got and (first is None or got[0]["ts"] < first):
                first = got[0]["ts"]
        o["first_warn_or_error"] = None if first is None else {"ts": first, "offset_s": self._offset(first)}
        ups = t.get_metrics(exp, svc, "up", t_from=a, t_to=b, limit=5000)
        o["up_zero_samples"] = sum(1 for r in ups if r["value"] == 0)
        gaps = [g for g in t.scrape_gaps(exp, svc, gap_s=3) if g["to"] >= a and g["from"] <= b]
        if gaps:
            o["scrape_gaps"] = gaps[:5]
        for name, metric in (("http_p95_s", "http_request_duration_seconds"),
                             ("db_query_p95_s", "db_query_duration_seconds"),
                             ("upstream_p95_s", "upstream_request_duration_seconds")):
            base = t.get_quantile(exp, svc, metric, 0.95, t_from=a, t_to=mid)
            series = t.get_quantile(exp, svc, metric, 0.95, t_from=mid, t_to=b, step_s=5) or []
            vals = [p["value"] for p in series if p["value"] is not None]
            if base is not None or vals:
                o[name] = {"baseline": base, "rest_max": max(vals) if vals else None}
        for m in GAUGES_IN_OVERVIEW:
            g = self._gauge(svc, m, a, mid, b)
            if g:
                o[m] = g
        mx = t.metric_summary(exp, svc, "db_pool_max_conns", t_from=a, t_to=b)
        if mx:
            o["db_pool_max_conns"] = _r(mx["max"])
        cpu = t.get_rate(exp, svc, "process_cpu_seconds_total", t_from=a, t_to=b)
        if cpu:
            base = [r["rate"] for r in cpu if r["timestamp"] <= mid]
            rest = [r["rate"] for r in cpu if r["timestamp"] > mid]
            o["process_cpu_cores"] = {"baseline_avg": _r(sum(base) / len(base)) if base else None,
                                      "rest_max": _r(max(rest)) if rest else None}
        wait = t.get_rate(exp, svc, "db_pool_acquire_wait_seconds_total", t_from=mid, t_to=b)
        if wait:
            o["db_pool_wait_s_per_s_rest_max"] = _r(max(r["rate"] for r in wait))
        return o

    def count_logs(self, service: str | None = None, group_by: list[str] | None = None,
                   t_from: Any = None, t_to: Any = None) -> list[dict[str, Any]]:
        a, b = self._range(t_from, t_to)
        allowed = ("service", "event", "level", "outcome", "route", "error_code", "target", "status")
        g = tuple(group_by or ("service", "level"))
        bad = [x for x in g if x not in allowed]
        if bad:
            raise ToolError(f"cannot group by {bad}; allowed: {', '.join(allowed)}")
        rows = self.t.count_logs(self.exp, service=self._service(service), t_from=a, t_to=b, group_by=g)
        return [{k: v for k, v in r.items() if v is not None} for r in rows[:60]]

    def search_logs(self, service: str | None = None, level: str | None = None, event: str | None = None,
                    outcome: str | None = None, contains: str | None = None, min_status: int | None = None,
                    request_id: str | None = None, t_from: Any = None, t_to: Any = None,
                    limit: int = 20, show_request_id: bool = False) -> dict[str, Any]:
        a, b = self._range(t_from, t_to)
        limit = max(1, min(int(limit or 20), MAX_LOG_LINES))
        rows = self.t.get_logs(self.exp, service=self._service(service), t_from=a, t_to=b, level=level,
                               event=event, request_id=request_id, contains=contains, outcome=outcome,
                               min_status=min_status, limit=limit + 1)
        more = len(rows) > limit
        lines, size = [], 0
        for r in rows[:limit]:
            r = {k: v for k, v in r.items() if k != "experiment_id"}
            if not (show_request_id or request_id):
                r.pop("request_id", None)
            size += len(json.dumps(r, ensure_ascii=False, separators=(",", ":"))) + 1
            if size > MAX_RESULT_CHARS - 200:   # drop whole lines, never cut one in half
                more = True
                break
            lines.append(r)
        return {"n": len(lines), "more_available": more, "lines": lines}

    def get_log_record(self, record_id: str) -> dict[str, Any]:
        if not isinstance(record_id, str) or not record_id.startswith(self.exp + ":"):
            raise ToolError(f"record_id must look like {self.exp}:<service>:<n>")
        r = self.t.get_record(record_id)
        if r is None:
            raise ToolError(f"no record {record_id}")
        return {k: v for k, v in r.items() if k != "experiment_id"}

    def metric_series(self, service: str, metric: str, agg: str = "auto", labels: dict[str, Any] | None = None,
                      step_s: float = 5, t_from: Any = None, t_to: Any = None) -> dict[str, Any]:
        """Time series of one metric, bucketed by step_s.

        agg: gauge (raw samples, max per bucket; values and timestamps are real
        samples you can cite), rate (counter per second), p50/p95/p99 (from a
        histogram, seconds), auto (decided by the metric name)."""
        svc = self._service(service, required=True, allow_postgres=True)
        a, b = self._range(t_from, t_to)
        step = max(1.0, float(step_s or 5))
        span = (parse_ts(b) - parse_ts(a)).total_seconds()
        step = max(step, span / MAX_POINTS)
        if labels is not None and not isinstance(labels, dict):
            raise ToolError("labels must be an object like {\"status\": \"500\"}")
        known = self.t.list_metrics(self.exp, svc)
        base = metric[:-len("_bucket")] if metric.endswith("_bucket") else metric
        if agg == "auto":
            if base + "_bucket" in known:
                agg = "p95"
            elif base.endswith("_total"):
                agg = "rate"
            else:
                agg = "gauge"
        out: dict[str, Any] = {"service": svc, "metric": metric, "agg": agg, "step_s": round(step, 1),
                               "labels": labels or {}}
        if agg in ("p50", "p95", "p99"):
            if base + "_bucket" not in known:
                raise ToolError(f"{svc} has no histogram {base}; metrics: {', '.join(known)}")
            q = {"p50": 0.5, "p95": 0.95, "p99": 0.99}[agg]
            pts = self.t.get_quantile(self.exp, svc, base, q, labels=labels, t_from=a, t_to=b, step_s=step) or []
            out["points"] = [[p["from"], p["value"]] for p in pts]
            out["unit"] = "seconds"
            return out
        if metric not in known:
            raise ToolError(f"{svc} has no metric {metric!r}; metrics: {', '.join(known)}")
        if agg == "rate":
            pts = self.t.get_rate(self.exp, svc, metric, labels=labels, t_from=a, t_to=b)
            out["points"] = self._bucket([(p["timestamp"], p["rate"]) for p in pts], a, step, "avg")
            out["note"] = "derived per-second rate (sum over matching series), not a raw sample"
            return out
        if agg != "gauge":
            raise ToolError("agg must be auto, gauge, rate, p50, p95 or p99")
        rows = self.t.get_metrics(self.exp, svc, metric, labels=labels, t_from=a, t_to=b, limit=20000)
        series: dict[str, list[tuple[str, float]]] = {}
        for r in rows:
            series.setdefault(r["labels"], []).append((r["timestamp"], r["value"]))
        if len(series) > 6:
            out["note"] = f"{len(series)} series match; showing the 6 with the highest max, filter by labels"
            keep = sorted(series, key=lambda k: max(v for _, v in series[k]), reverse=True)[:6]
            series = {k: series[k] for k in keep}
        out["series"] = [{"labels": json.loads(k), "points": self._bucket(v, a, step, "max")}
                         for k, v in series.items()]
        return out

    def _bucket(self, pts: list[tuple[str, float]], start: str, step: float, how: str) -> list[list[Any]]:
        """[[timestamp, value]] per bucket. For max, keeps the real sample's timestamp."""
        t0 = parse_ts(start)
        buckets: dict[int, list[tuple[str, float]]] = {}
        for ts, v in pts:
            if v is None:
                continue
            buckets.setdefault(int((parse_ts(ts) - t0).total_seconds() // step), []).append((ts, v))
        out = []
        for _, items in sorted(buckets.items()):
            if how == "max":
                ts, v = max(items, key=lambda x: x[1])
            else:
                ts, v = items[0][0], sum(x[1] for x in items) / len(items)
            out.append([ts, _r(float(v))])
        return out


# --------------------------------------------------------------- schemas
# JSON Schema for each tool, provider-neutral. providers.py converts them.

_TIME = {"type": ["string", "number"],
         "description": "ISO time (UTC) or seconds from the window start; default: window bound"}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "get_incident_window",
        "description": "Incident window (from/to), baseline length and the list of metrics per service.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "service_overview",
        "description": (
            "Start here. For each of the 4 services compares the baseline part of the window with the rest: "
            "log levels, own problems (error_code, upstream outcome by target, db outcome), first warn/error time, "
            "up=0 samples and scrape gaps, p95 of http / db / upstream latency, CPU, memory, DB pool, goroutines."),
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "count_logs",
        "description": "Count log lines grouped by fields. Cheap; use it before reading lines.",
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": list(SERVICES)},
                "group_by": {"type": "array", "items": {"type": "string", "enum": [
                    "service", "event", "level", "outcome", "route", "error_code", "target", "status"]},
                    "description": "default [service, level]"},
                "t_from": _TIME, "t_to": _TIME,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_logs",
        "description": (
            "Read log lines (earliest first) with filters. Each line has record_id, ts, level, service, event, msg "
            "and event fields (status, latency_ms, error_code, target, attempt, outcome, error, op, table, "
            "pool_wait_ms, phase). At most 50 lines; narrow by time or filters if more_available."),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": list(SERVICES)},
                "level": {"type": "string", "enum": ["debug", "info", "warn", "error"]},
                "event": {"type": "string", "enum": ["http_request", "upstream_call", "db_query", "lifecycle"]},
                "outcome": {"type": "string", "description":
                            "upstream_call: ok, http_error, timeout, conn_refused, conn_reset; "
                            "db_query: ok, error, timeout, pool_timeout"},
                "contains": {"type": "string", "description": "substring of msg / error / error_code / route / target"},
                "min_status": {"type": "integer"},
                "request_id": {"type": "string", "description": "follow one request across services"},
                "t_from": _TIME, "t_to": _TIME,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LOG_LINES, "description": "default 20"},
                "show_request_id": {"type": "boolean", "description": "include request_id in lines (default false)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_log_record",
        "description": "One full log record by record_id (all fields), e.g. to copy an exact quote.",
        "parameters": {
            "type": "object",
            "properties": {"record_id": {"type": "string"}},
            "required": ["record_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "metric_series",
        "description": (
            "Time series of one metric for one service, bucketed by step_s (at most 40 points). "
            "agg: gauge = raw samples (max per bucket, real timestamp and value, citable), rate = counter per "
            "second, p50/p95/p99 = latency quantile from a histogram (pass the name without _bucket), "
            "auto = by name. Useful metrics: up, container_cpu_percent, container_memory_bytes, "
            "process_resident_memory_bytes, process_cpu_seconds_total, db_pool_acquired_conns, db_pool_max_conns, "
            "db_pool_acquire_wait_seconds_total, db_queries_total, db_query_duration_seconds, "
            "http_requests_total, http_request_duration_seconds, upstream_requests_total, "
            "upstream_request_duration_seconds, go_goroutines, http_inflight_requests. "
            "service may also be postgres (container metrics only)."),
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": list(ALL_SERVICES)},
                "metric": {"type": "string"},
                "agg": {"type": "string", "enum": ["auto", "gauge", "rate", "p50", "p95", "p99"]},
                "labels": {"type": "object", "description": "exact label filter, e.g. {\"status\": \"503\"}",
                           "additionalProperties": {"type": "string"}},
                "step_s": {"type": "number", "description": "bucket size, default 5"},
                "t_from": _TIME, "t_to": _TIME,
            },
            "required": ["service", "metric"],
            "additionalProperties": False,
        },
    },
]

"""Per-service features from telemetry, read only through Telemetry's public
API (no ground truth). Used by B1; B3 and the agent may reuse them.

The first `reference_s` seconds of the window are treated as normal operation
(the window starts 20-28 s before the anomaly); the rest is checked for the
anomaly. Metric names follow telemetry/SCHEMA.md.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from typing import Any

BIG = 10_000_000  # row limit for get_metrics; telemetry is per incident


def _parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _iso(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (d.microsecond // 1000)


def split_window(window: dict[str, str], reference_s: float) -> tuple[str, str, str]:
    start = _parse(window["from"])
    return window["from"], _iso(start + dt.timedelta(seconds=reference_s)), window["to"]


def _counter_increments(rows: list[dict], t_from: str) -> list[tuple[dict, float]]:
    """Per-series increments of a cumulative counter after t_from (restarts -> value)."""
    prev: dict[str, float] = {}
    out = []
    for r in rows:
        lab, v = r["labels"], r["value"]
        pv = prev.get(lab)
        prev[lab] = v
        if pv is None or r["timestamp"] < t_from:
            continue
        out.append((json.loads(lab), v - pv if v >= pv else v))
    return out


def service_features(tel: Any, exp: str, svc: str, window: dict[str, str],
                     reference_s: float = 15, step_s: float = 5, gap_s: float = 3) -> dict[str, float]:
    w_from, split, w_to = split_window(window, reference_s)
    f: dict[str, float] = {}

    # crash: scrapes missing (no rows at all, not zeros)
    gaps = [g["gap_s"] for g in tel.scrape_gaps(exp, svc, gap_s)
            if g["to"] >= w_from and g["from"] <= w_to]
    f["scrape_gap_s"] = max(gaps, default=0.0)
    # crash: failed scrapes are written as up=0
    up = tel.get_metrics(exp, svc, "up", t_from=split, t_to=w_to, limit=BIG)
    f["up_zero_count"] = float(sum(1 for r in up if r["value"] == 0))

    # latency: p95 per step vs p95 of the reference part
    ref = tel.get_quantile(exp, svc, "http_request_duration_seconds", 0.95, t_from=w_from, t_to=split)
    series = tel.get_quantile(exp, svc, "http_request_duration_seconds", 0.95,
                              t_from=split, t_to=w_to, step_s=step_s) or []
    peak = max((x["value"] for x in series if x["value"] is not None), default=None)
    f["p95_ratio"] = peak / ref if peak is not None and ref else 0.0

    # errors: share of 5xx responses after the reference part
    inc = _counter_increments(
        tel.get_metrics(exp, svc, "http_requests_total", t_from=w_from, t_to=w_to, limit=BIG), split)
    total = sum(v for _, v in inc)
    f["error_ratio"] = (sum(v for lab, v in inc if str(lab.get("status", "")).startswith("5")) / total
                        if total else 0.0)

    # container CPU (percent of one core) and memory growth
    cpu = tel.metric_summary(exp, svc, "container_cpu_percent", t_from=split, t_to=w_to)
    f["cpu_max_percent"] = cpu["max"] if cpu else 0.0
    mem_ref = tel.metric_summary(exp, svc, "container_memory_bytes", t_from=w_from, t_to=split)
    mem = tel.metric_summary(exp, svc, "container_memory_bytes", t_from=split, t_to=w_to)
    f["memory_growth"] = mem["max"] / mem_ref["avg"] if mem and mem_ref and mem_ref["avg"] else 0.0

    # DB pool (gateway has none)
    acq = tel.metric_summary(exp, svc, "db_pool_acquired_conns", t_from=split, t_to=w_to)
    mx = tel.metric_summary(exp, svc, "db_pool_max_conns", t_from=split, t_to=w_to)
    f["pool_util_max"] = acq["max"] / mx["max"] if acq and mx and mx["max"] else 0.0
    wait = tel.get_rate(exp, svc, "db_pool_acquire_wait_seconds_total", t_from=split, t_to=w_to)
    f["pool_wait_rate_max"] = max((x["rate"] for x in wait), default=0.0)
    return f


FEATURE_NAMES = ("scrape_gap_s", "up_zero_count", "p95_ratio", "error_ratio", "cpu_max_percent",
                 "memory_growth", "pool_util_max", "pool_wait_rate_max")


def _second(ts: str, t0: dt.datetime) -> int:
    return int((_parse(ts) - t0).total_seconds())


def per_second_frame(tel: Any, exp: str, window: dict[str, str], services) -> "pandas.DataFrame":
    """Per-second series for BARO: `<service>_latency` (mean request latency, s),
    `<service>_error` (5xx responses per second), `<service>_cpu`, `<service>_mem`.
    Seconds without data (crash) stay empty and are forward-filled by BARO's
    preprocessing. Column `time` = seconds from the window start."""
    import pandas as pd

    t0 = _parse(window["from"])
    n = _second(window["to"], t0) + 1
    cols: dict[str, list] = {}

    def counter_per_second(metric: str, keep=lambda lab: True) -> list:
        rows = tel.get_metrics(exp, svc, metric, t_from=window["from"], t_to=window["to"], limit=BIG)
        out = [None] * n
        prev: dict[str, float] = {}
        for r in rows:
            lab, v = r["labels"], r["value"]
            pv = prev.get(lab)
            prev[lab] = v
            if pv is None or not keep(json.loads(lab)):
                continue
            i = _second(r["timestamp"], t0)
            if 0 <= i < n:
                out[i] = (out[i] or 0.0) + (v - pv if v >= pv else v)
        return out

    def gauge_per_second(metric: str) -> list:
        out = [None] * n
        for r in tel.get_metrics(exp, svc, metric, t_from=window["from"], t_to=window["to"], limit=BIG):
            i = _second(r["timestamp"], t0)
            if 0 <= i < n:
                out[i] = r["value"]
        return out

    for svc in services:
        s = counter_per_second("http_request_duration_seconds_sum")
        c = counter_per_second("http_request_duration_seconds_count")
        cols[f"{svc}_latency"] = [a / b if a is not None and b else None for a, b in zip(s, c)]
        cols[f"{svc}_error"] = counter_per_second(
            "http_requests_total", lambda lab: str(lab.get("status", "")).startswith("5"))
        cols[f"{svc}_cpu"] = gauge_per_second("container_cpu_percent")
        cols[f"{svc}_mem"] = gauge_per_second("container_memory_bytes")

    df = pd.DataFrame(cols, dtype="float64")
    df = df.ffill().fillna(0.0)
    df.insert(0, "time", range(n))
    return df

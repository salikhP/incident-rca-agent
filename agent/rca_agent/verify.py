"""Check the agent's evidence before it is returned.

Same rules as the evaluator (part5_eval/rca_eval/evidence.py), except that the
agent does not know the true fault window, so "in window" means the incident
window from get_window. Checks go through Telemetry only:
- log:    check_quote(record_id, service, t_from, t_to) + exact, case-sensitive
          quote in one field value (as the evaluator does);
- metric: check_metric_evidence(service, metric, timestamp, labels, value).

Safe repairs taken from the data itself, never invented: the log item's
service and timestamp are copied from the record; a metric value that does not
match the sample is dropped (the series still proves the point); a tight
window (+-1.5 s, the store's tolerance) is added so both evidence formats
(timestamp and window) verify.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from .tools import iso, parse_ts

METRIC_TOLERANCE_S = 1.5


# A quote that only matches these fields proves nothing about the fault.
_ID_FIELDS = {"record_id", "experiment_id", "request_id", "ts", "service"}


def quote_in_record(record: dict[str, Any], quote: str) -> bool:
    """Exact, case-sensitive substring of a meaningful field (the evaluator
    accepts any field; we are stricter so quotes carry information)."""
    return any(quote in str(v) for k, v in record.items() if v is not None and k not in _ID_FIELDS)


def check_evidence(telemetry: Any, exp: str, ev: dict[str, Any], window: dict[str, str]
                   ) -> tuple[dict[str, Any] | None, str]:
    """(repaired item, "ok") or (None, reason)."""
    src = ev.get("source")
    if src == "log":
        return _check_log(telemetry, exp, ev, window)
    if src == "metric":
        return _check_metric(telemetry, exp, ev, window)
    return None, f"unknown source {src!r}"


def _check_log(t: Any, exp: str, ev: dict[str, Any], window: dict[str, str]) -> tuple[dict | None, str]:
    rid, quote = ev.get("record_id"), ev.get("quote")
    if not rid or not str(rid).startswith(exp + ":"):
        return None, f"record_id must belong to {exp}"
    if not quote or len(str(quote).strip()) < 3:
        return None, "quote must be at least 3 characters of the record's text"
    r = t.check_quote(rid, t_from=window["from"], t_to=window["to"])
    if not r.get("exists"):
        return None, f"record {rid} not found"
    if r.get("in_window") is False:
        return None, "record is outside the incident window"
    rec = t.get_record(rid)
    if not quote_in_record(rec, quote):
        return None, (f"quote {quote!r} is not an exact (case-sensitive) substring of any field of {rid}; "
                      f"msg={rec.get('msg')!r}")
    fixed = {"source": "log", "record_id": rid, "service": rec["service"], "timestamp": rec["ts"],
             "quote": quote}
    return fixed, "ok"


def _check_metric(t: Any, exp: str, ev: dict[str, Any], window: dict[str, str]) -> tuple[dict | None, str]:
    svc, metric, ts = ev.get("service"), ev.get("metric"), ev.get("timestamp")
    labels = ev.get("labels") or None
    if not metric or not ts:
        return None, "a metric item needs metric and timestamp"
    try:
        when = parse_ts(ts)
    except ValueError:
        return None, f"bad timestamp {ts!r}"
    if not (parse_ts(window["from"]) <= when <= parse_ts(window["to"])):
        return None, "timestamp is outside the incident window"
    if metric not in t.list_metrics(exp, svc):
        return None, f"{svc} has no metric {metric!r} (cite raw names, e.g. http_requests_total, not a rate)"
    if labels is not None:
        labels = {str(k): str(v) for k, v in labels.items()}
    value = ev.get("value")
    r = t.check_metric_evidence(exp, svc, metric, ts, labels=labels,
                                value=float(value) if isinstance(value, (int, float)) else None,
                                tolerance_s=METRIC_TOLERANCE_S)
    if not r.get("exists"):
        return None, (f"no sample of {svc}/{metric} labels={labels or {}} within {METRIC_TOLERANCE_S}s of {ts}; "
                      f"cite a timestamp returned by metric_series")
    fixed: dict[str, Any] = {"source": "metric", "record_id": None, "service": svc, "metric": metric,
                             "labels": labels, "timestamp": ts}
    if isinstance(value, (int, float)) and r.get("value_ok") is not False:
        fixed["value"] = value
    d = dt.timedelta(seconds=METRIC_TOLERANCE_S)
    fixed["window"] = {"from": iso(when - d), "to": iso(when + d)}
    return fixed, "ok" if r.get("value_ok") is not False else "ok (value dropped: no sample matches it)"


def verify_all(telemetry: Any, exp: str, evidence: list[dict[str, Any]], window: dict[str, str]
               ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """(valid repaired items, [{index, item, reason}] invalid, notes)."""
    good, bad, notes = [], [], []
    seen = set()
    for i, ev in enumerate(evidence):
        try:
            fixed, why = check_evidence(telemetry, exp, ev, window)
        except Exception as e:  # malformed item must not crash the agent
            fixed, why = None, f"check failed: {type(e).__name__}: {e}"
        if fixed is None:
            bad.append({"index": i, "item": ev, "reason": why})
            continue
        key = (fixed.get("record_id"), fixed.get("metric"), fixed.get("timestamp"), str(fixed.get("labels")))
        if key in seen:
            continue
        seen.add(key)
        good.append(fixed)
        if why != "ok":
            notes.append(f"evidence[{i}]: {why}")
    return good, bad, notes

"""Evidence precision / recall (proposal: "the record exists, is inside the
anomaly window and comes from that service").

Checks go through Daulet's Telemetry API:
- log evidence:    check_quote(record_id, service, quote, t_from, t_to)
- metric evidence: check_metric_evidence(experiment, service, metric, timestamp, labels, value)
The anomaly window is the actual fault time from ground truth
(fault_start .. fault_end + grace_s), so only the runner can check it.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from .contracts import Evidence, GroundTruth

DEFAULT_GRACE_S = 30.0  # effects linger a little after the fault is removed


def _parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _iso(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (d.microsecond // 1000)


def anomaly_window(gt: GroundTruth, grace_s: float = DEFAULT_GRACE_S) -> tuple[str, str] | None:
    if not gt.fault_start or not gt.fault_end:
        return None
    return gt.fault_start, _iso(_parse(gt.fault_end) + dt.timedelta(seconds=grace_s))


def quote_in_record(record: dict[str, Any], quote: str) -> bool:
    """Exact, case-sensitive: the quote is a substring of the log message or of
    one field value (e.g. "pool_timeout", "acquire connection: timeout")."""
    return any(quote in str(v) for v in record.values() if v is not None)


def _window_bounds(w: dict[str, str]) -> tuple[str, str] | None:
    a = w.get("from", w.get("start"))
    b = w.get("to", w.get("end"))
    return (a, b) if a and b else None


def check_item(store: Any, exp: str, ev: Evidence, window: tuple[str, str] | None) -> dict[str, Any]:
    """{'valid': bool, 'reason': str} for one evidence item."""
    t_from, t_to = window or (None, None)
    if ev.source == "log":
        if not ev.record_id:
            return {"valid": False, "reason": "no record_id"}
        if not ev.record_id.startswith(f"{exp}:"):
            return {"valid": False, "reason": "record from another experiment"}
        r = store.check_quote(ev.record_id, service=ev.service, t_from=t_from, t_to=t_to)
        for key, reason in (("exists", "record not found"), ("service_ok", "wrong service"),
                            ("in_window", "outside anomaly window")):
            if r.get(key) is False:
                return {"valid": False, "reason": reason}
        if ev.quote and not quote_in_record(store.get_record(ev.record_id), ev.quote):
            return {"valid": False, "reason": "quote not in record"}
        return {"valid": True, "reason": "ok"}

    if ev.source == "metric":
        if not ev.metric:
            return {"valid": False, "reason": "no metric name"}
        if ev.window:
            return _check_metric_window(store, exp, ev, window)
        if not ev.timestamp:
            return {"valid": False, "reason": "no window or timestamp"}
        if window and not (_parse(t_from) <= _parse(ev.timestamp) <= _parse(t_to)):
            return {"valid": False, "reason": "outside anomaly window"}
        r = store.check_metric_evidence(exp, ev.service, ev.metric, ev.timestamp,
                                        labels=ev.labels or None, value=ev.value)
        if not r.get("exists"):
            return {"valid": False, "reason": "metric sample not found"}
        if r.get("value_ok") is False:
            return {"valid": False, "reason": "value does not match"}
        return {"valid": True, "reason": "ok"}

    return {"valid": False, "reason": f"unknown source {ev.source!r}"}


def _check_metric_window(store: Any, exp: str, ev: Evidence,
                         anomaly: tuple[str, str] | None, rel_tol: float = 0.05) -> dict[str, Any]:
    """Metric cited over a window: the series has samples there and the window
    overlaps the anomaly. If value is given, some sample matches it (5 %)."""
    w = _window_bounds(ev.window or {})
    if w is None:
        return {"valid": False, "reason": "window needs from and to"}
    a, b = _parse(w[0]), _parse(w[1])
    if a > b:
        return {"valid": False, "reason": "window from is after to"}
    if anomaly and (b < _parse(anomaly[0]) or a > _parse(anomaly[1])):
        return {"valid": False, "reason": "outside anomaly window"}
    rows = store.get_metrics(exp, ev.service, ev.metric, ev.labels or None, w[0], w[1], limit=1000)
    if ev.labels:
        import json
        rows = [r for r in rows if all(json.loads(r["labels"]).get(k) == str(v)
                                       for k, v in ev.labels.items())]
    if not rows:
        return {"valid": False, "reason": "metric sample not found"}
    if ev.value is not None and not any(
            abs(r["value"] - ev.value) <= rel_tol * max(abs(ev.value), 1e-9) for r in rows):
        return {"valid": False, "reason": "value does not match"}
    return {"valid": True, "reason": "ok"}


def score_evidence(store: Any, exp: str, evidence: list[Evidence], gt: GroundTruth,
                   grace_s: float = DEFAULT_GRACE_S) -> dict[str, Any]:
    """Per-incident evidence result. precision = valid / cited.

    With labeled reference records (gt.evidence_records):
    - hit = 1 if at least one validly cited record is in the reference set, else 0.
      Averaged over incidents this is the main `evidence_recall`: a method cites
      a handful of lines while the reference has hundreds.
    - recall_records = reference records cited validly / all reference records
      (the classic definition; close to 0 by construction)."""
    window = anomaly_window(gt, grace_s)
    checks = [check_item(store, exp, ev, window) for ev in evidence]
    n_valid = sum(c["valid"] for c in checks)
    out: dict[str, Any] = {
        "n_cited": len(evidence),
        "n_valid": n_valid,
        "precision": n_valid / len(evidence) if evidence else None,
        "recall": None,
        "checks": checks,
    }
    if gt.evidence_records or gt.metric_evidence:
        cited_ok = {ev.record_id for ev, c in zip(evidence, checks) if c["valid"] and ev.record_id}
        log_hits = len(cited_ok & set(gt.evidence_records))
        metric_hits = 0
        for ref in gt.metric_evidence:
            for ev, check in zip(evidence, checks):
                if not check["valid"] or ev.source != "metric" or ev.service != ref["service"] or ev.metric != ref["metric"]:
                    continue
                if (ev.labels or {}) != ref.get("labels", {}):
                    continue
                stamp = _parse(ref["timestamp"])
                bounds = _window_bounds(ev.window) if ev.window else None
                matches = bounds and _parse(bounds[0]) <= stamp <= _parse(bounds[1])
                if matches or (ev.timestamp and _parse(ev.timestamp) == stamp):
                    metric_hits += 1
                    break
        hit = log_hits + metric_hits
        n_reference = len(gt.evidence_records) + len(gt.metric_evidence)
        out.update(n_reference=n_reference, n_reference_hit=hit,
                   hit=1 if hit else 0, recall=1.0 if hit else 0.0,
                   recall_records=hit / n_reference)
    return out

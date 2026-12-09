"""Contract 1 v1.0 (part5_eval/rca_eval/contracts.py): the agent's answer.

The model submits its diagnosis through the `submit_diagnosis` tool, whose
arguments follow SUBMIT_SCHEMA. `check_submission` validates them and returns
readable errors that go back to the model; `build_response` turns an accepted
submission into the contract JSON.
"""
from __future__ import annotations

from typing import Any

from .tools import FAULT_TYPES, SERVICES

SCHEMA_VERSION = "1.0"
STATUSES = ("ok", "parse_error", "timeout", "budget_exceeded")
MAX_EVIDENCE = 6

_EVIDENCE = {
    "type": "object",
    "properties": {
        "source": {"type": "string", "enum": ["log", "metric"]},
        "service": {"type": "string", "enum": list(SERVICES)},
        "record_id": {"type": ["string", "null"], "description": "log: e.g. EXP-001:orders:123; metric: null"},
        "timestamp": {"type": "string", "description": "log: the line's ts; metric: timestamp of a real sample"},
        "quote": {"type": "string", "description": "log only: exact, case-sensitive substring of one field value"},
        "metric": {"type": "string", "description": "metric only: metric name as stored"},
        "labels": {"type": ["object", "null"], "additionalProperties": {"type": "string"}},
        "value": {"type": ["number", "null"], "description": "metric only: the sample's value (optional)"},
    },
    "required": ["source", "service", "timestamp"],
    "additionalProperties": False,
}

SUBMIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "root_cause_service": {"type": "string", "enum": list(SERVICES)},
        "service_ranking": {"type": "array", "items": {"type": "string", "enum": list(SERVICES)},
                            "description": "all 4 services, most likely root cause first"},
        "fault_type": {"type": "string", "enum": list(FAULT_TYPES)},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "affected_services": {"type": "array", "items": {"type": "string", "enum": list(SERVICES)},
                              "description": "victims: services with symptoms caused by the root cause"},
        "evidence": {"type": "array", "items": _EVIDENCE, "maxItems": MAX_EVIDENCE},
        "next_check": {"type": "string", "description": "one concrete thing an engineer should check next"},
        "reasoning": {"type": "string", "description": "2-4 sentences: why this service and fault type"},
    },
    "required": ["root_cause_service", "service_ranking", "fault_type", "confidence", "evidence", "next_check"],
    "additionalProperties": False,
}

SUBMIT_SPEC = {
    "name": "submit_diagnosis",
    "description": (
        "Submit the final diagnosis. Call it exactly once, when you are done. Evidence is checked automatically: "
        "log items need record_id + an exact quote from that record; metric items need metric, labels and the "
        "timestamp (and optionally value) of a real sample you saw. Invalid items are sent back to you to fix."),
    "parameters": SUBMIT_SCHEMA,
}


def check_submission(d: Any) -> list[str]:
    """Problems that the model must fix; [] = acceptable. Lenient where the
    fix is mechanical (ranking order, missing services): see normalize()."""
    if not isinstance(d, dict):
        return ["arguments must be a JSON object"]
    errs = []
    root = d.get("root_cause_service")
    if root not in SERVICES:
        errs.append(f"root_cause_service must be one of {list(SERVICES)}, got {root!r}")
    ft = d.get("fault_type")
    if ft not in FAULT_TYPES:
        errs.append(f"fault_type must be one of {list(FAULT_TYPES)}, got {ft!r}")
    rk = d.get("service_ranking")
    if not isinstance(rk, list) or any(s not in SERVICES for s in rk):
        errs.append(f"service_ranking must be a list of services from {list(SERVICES)}")
    c = d.get("confidence")
    if c is not None and not (isinstance(c, (int, float)) and 0 <= c <= 1):
        errs.append("confidence must be a number from 0 to 1")
    ev = d.get("evidence")
    if ev is not None and not isinstance(ev, list):
        errs.append("evidence must be a list")
    for i, e in enumerate(ev or []):
        if not isinstance(e, dict):
            errs.append(f"evidence[{i}] must be an object")
            continue
        src = e.get("source")
        if src == "log":
            if not e.get("record_id") or not e.get("quote"):
                errs.append(f"evidence[{i}]: a log item needs record_id and quote")
        elif src == "metric":
            if not e.get("metric") or not e.get("timestamp"):
                errs.append(f"evidence[{i}]: a metric item needs metric and timestamp")
        else:
            errs.append(f"evidence[{i}]: source must be log or metric")
    return errs


def normalize(d: dict[str, Any]) -> dict[str, Any]:
    """Mechanical fixes: ranking = root first, all 4 services once."""
    root = d["root_cause_service"]
    ranking = [root]
    for s in list(d.get("service_ranking") or []) + list(SERVICES):
        if s in SERVICES and s not in ranking:
            ranking.append(s)
    affected = [s for s in (d.get("affected_services") or []) if s in SERVICES and s != root]
    conf = d.get("confidence")
    return {
        "root_cause_service": root,
        "service_ranking": ranking,
        "fault_type": d["fault_type"],
        "confidence": None if conf is None else round(float(conf), 3),
        "affected_services": list(dict.fromkeys(affected)),
        "evidence": list(d.get("evidence") or [])[:MAX_EVIDENCE],
        "next_check": d.get("next_check"),
        "reasoning": d.get("reasoning"),
    }


def build_response(incident_id: str, status: str, usage: dict[str, Any],
                   answer: dict[str, Any] | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Contract 1 JSON. A non-ok status carries no diagnosis (it is a miss)."""
    assert status in STATUSES, status
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "incident_id": incident_id, "status": status,
                           "root_cause_service": None, "service_ranking": [], "fault_type": None,
                           "evidence": []}
    if status == "ok" and answer:
        out.update({k: answer[k] for k in ("root_cause_service", "service_ranking", "fault_type",
                                           "confidence", "affected_services", "evidence", "next_check")})
    out["usage"] = usage
    out["details"] = details or {}
    return out

"""All data formats shared with the rest of the team live here.

Contract 1 (method answer) is ours. Ground truth and telemetry come from
Daulet's `rca_telemetry` package (telemetry/SCHEMA.md). If a field name or a
list of allowed values changes, edit it in this file only.
"""
from __future__ import annotations

import json

from dataclasses import asdict, dataclass, field
from typing import Any

# --- Allowed values -------------------------------------------------------

# Postgres has only container CPU/memory and faults are not injected into it.
SERVICES: tuple[str, ...] = ("gateway", "orders", "payments", "inventory")

FAULT_TYPES: tuple[str, ...] = (
    "high_latency",
    "error_rate",
    "db_slow",
    "cpu_hog",
    "crash",
    "memory_leak",
    "db_pool_exhaustion",
)

SPLITS: tuple[str, ...] = ("tuning", "single", "cascade")

# Who calls whom: gateway -> orders, inventory; orders -> payments, inventory.
# UPSTREAM[s] = services whose requests pass through s (its potential victims).
UPSTREAM: dict[str, tuple[str, ...]] = {
    "gateway": (),
    "orders": ("gateway",),
    "payments": ("orders", "gateway"),
    "inventory": ("orders", "gateway"),
}
# Depth in the call graph; deeper = further downstream.
DEPTH: dict[str, int] = {s: len(UPSTREAM[s]) for s in SERVICES}


class ContractError(ValueError):
    """A record does not match the agreed contract."""


# --- What a method sees ----------------------------------------------------

@dataclass(frozen=True)
class Incident:
    """Everything a method gets. No ground truth, no split, no fault times.

    telemetry: rca_telemetry.Telemetry (logs + metrics only), shared by all
               incidents of a dataset; query it with experiment_id = id.
    window:    {"from", "to"} from Telemetry.get_window: anomaly with a random
               margin, so the bounds do not reveal when the fault started.
    """

    id: str
    window: dict[str, str] | None = None
    telemetry: Any = None


# --- Ground truth (runner only) -------------------------------------------

@dataclass(frozen=True)
class GroundTruth:
    root_cause_service: str
    fault_type: str
    affected_services: tuple[str, ...] = ()
    # Actual fault times (from the fault injector), for checking evidence.
    fault_start: str | None = None
    fault_end: str | None = None
    # record_ids of reference evidence, if the team decides to label them.
    # Empty = not labeled, so evidence recall cannot be computed.
    evidence_records: tuple[str, ...] = ()
    metric_evidence: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class LabeledIncident:
    """Incident plus what only the runner may see."""

    incident: Incident
    split: str
    ground_truth: GroundTruth


def ground_truth_from_store(row: dict[str, Any]) -> tuple[str, GroundTruth]:
    """Map one GroundTruthStore.get_ground_truth() row to (split, GroundTruth)."""
    exp = row.get("experiment_id", "?")
    for key in ("split", "root_cause_service", "fault_type"):
        if key not in row:
            raise ContractError(f"{exp}: ground truth has no '{key}'")
    if row["split"] not in SPLITS:
        raise ContractError(f"{exp}: unknown split {row['split']!r}")
    gt = GroundTruth(
        root_cause_service=row["root_cause_service"],
        fault_type=row["fault_type"],
        affected_services=tuple(row.get("affected_services") or ()),
        fault_start=row.get("fault_start"),
        fault_end=row.get("fault_end"),
        evidence_records=_as_tuple(row.get("evidence_records")),
        metric_evidence=_as_metric_refs(row.get("metric_evidence")),
    )
    _check_service(gt.root_cause_service, exp)
    _check_fault_type(gt.fault_type, exp)
    return row["split"], gt


def _as_metric_refs(value: Any) -> tuple[dict[str, Any], ...]:
    """metric_evidence may come as a list of dicts or as a JSON string (older
    rca_telemetry returns the Parquet JSON column as text). Non-dict items are dropped."""
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else []
    return tuple(v for v in (value or []) if isinstance(v, dict))


def _as_tuple(value: Any) -> tuple[str, ...]:
    """evidence_records may come as a list, a JSON string (Parquet column) or None."""
    if value is None:
        return ()
    if isinstance(value, str):
        import json
        value = json.loads(value) if value.strip().startswith("[") else [value]
    return tuple(str(v) for v in value)


# --- Contract 1: method response -------------------------------------------
# Version 1.0 follows Fazil's review (2026-12-09).

SCHEMA_VERSION = "1.0"

# ok = a normal answer. Anything else is a broken answer: it is kept in the
# results and counted as a miss (wrong top-1/top-3/fault type).
STATUSES: tuple[str, ...] = ("ok", "parse_error", "timeout", "budget_exceeded")

EVIDENCE_SOURCES: tuple[str, ...] = ("log", "metric")


@dataclass
class Evidence:
    """One cited fact.

    source="log":    record_id ("EXP-001:orders:123") + service + timestamp + quote.
                     quote must be an exact (case-sensitive) substring of that log
                     record (its msg or one of its fields) so it can be checked
                     automatically.
    source="metric": record_id is null (metrics have none). service + metric
                     (+ labels) + window {"from", "to"}: the series must exist in
                     that window and the window must overlap the anomaly. A single
                     timestamp instead of window also works. value is optional and
                     is checked to 5 %.
    """

    source: str
    service: str
    timestamp: str | None = None
    record_id: str | None = None
    quote: str | None = None
    metric: str | None = None
    labels: dict[str, str] | None = None
    value: float | None = None
    window: dict[str, str] | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    # Seconds the method spent. If the method leaves it empty, the runner
    # fills in its own wall-clock measurement.
    latency_s: float | None = None
    tool_calls: int = 0
    model: str | None = None


@dataclass
class MethodResponse:
    incident_id: str
    method: str
    # Can be None only when status is not "ok".
    root_cause_service: str | None
    fault_type: str | None  # optional: B3 (BARO) does not predict a fault type
    # Required: all 4 services, most suspicious first; [0] = root_cause_service.
    service_ranking: list[str] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    # Free text, optional, not scored.
    next_check: str | None = None
    usage: Usage = field(default_factory=Usage)
    status: str = "ok"
    schema_version: str = SCHEMA_VERSION
    confidence: float | None = None              # optional, 0..1
    affected_services: list[str] | None = None   # optional, for cascades
    # Method-specific debugging info (e.g. which B1 rules fired). Not scored.
    details: dict[str, Any] = field(default_factory=dict)
    # Wall-clock time measured by the runner for every method the same way.
    latency_ms: float | None = None

    def validate(self) -> None:
        where = self.incident_id
        if self.status not in STATUSES:
            raise ContractError(f"{where}: unknown status {self.status!r}; allowed {STATUSES}")
        if self.status != "ok":
            return  # a broken answer is scored as a miss, nothing else to check
        if self.root_cause_service is None:
            raise ContractError(f"{where}: status ok but no root_cause_service")
        _check_service(self.root_cause_service, where)
        if self.fault_type is not None:
            _check_fault_type(self.fault_type, where)
        if sorted(self.service_ranking) != sorted(SERVICES):
            raise ContractError(
                f"{where}: service_ranking must list all {len(SERVICES)} services once, "
                f"got {self.service_ranking}")
        if self.service_ranking[0] != self.root_cause_service:
            raise ContractError(f"{where}: service_ranking[0] must equal root_cause_service")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ContractError(f"{where}: confidence must be between 0 and 1")
        for s in self.affected_services or ():
            _check_service(s, where)
        for e in self.evidence:
            if e.source not in EVIDENCE_SOURCES:
                raise ContractError(f"{where}: unknown evidence source {e.source!r}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any], method: str = "agent") -> "MethodResponse":
        """Build from JSON (e.g. the agent's output). Unknown keys are ignored;
        `method` is used when the JSON has no method name."""
        d = {k: v for k, v in d.items() if k in _fields(cls)}
        d["evidence"] = [Evidence(**{k: v for k, v in e.items() if k in _fields(Evidence)})
                         for e in d.get("evidence") or []]
        u = d.get("usage") or {}
        d["usage"] = Usage(**{k: v for k, v in u.items() if k in _fields(Usage)})
        d.setdefault("method", method)
        d.setdefault("root_cause_service", None)
        d.setdefault("fault_type", None)
        return cls(**d)


def _fields(cls: type) -> set[str]:
    from dataclasses import fields
    return {f.name for f in fields(cls)}


def _check_service(value: str, where: str) -> None:
    if value not in SERVICES:
        raise ContractError(f"{where}: unknown service {value!r}")


def _check_fault_type(value: str, where: str) -> None:
    if value not in FAULT_TYPES:
        raise ContractError(f"{where}: unknown fault type {value!r}")

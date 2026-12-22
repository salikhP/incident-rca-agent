"""B1: threshold rules on metrics. Log text is not read (proposal constraint).

Rules and thresholds live in rules/b1_rules.yaml, so they can be tuned
without touching this code.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from ..contracts import DEPTH, FAULT_TYPES, SERVICES, Incident, MethodResponse
from .base import Method
from .features import FEATURE_NAMES, service_features

STRATEGIES = ("downstream", "strongest")


@dataclass(frozen=True)
class Rule:
    name: str
    fault_type: str
    feature: str
    threshold: float

    def __post_init__(self) -> None:
        if self.fault_type not in FAULT_TYPES:
            raise ValueError(f"rule {self.name}: unknown fault type {self.fault_type!r}")
        if self.feature not in FEATURE_NAMES:
            raise ValueError(f"rule {self.name}: unknown feature {self.feature!r}")
        if self.threshold <= 0:
            raise ValueError(f"rule {self.name}: threshold must be > 0")

    def score(self, features: dict[str, float]) -> float:
        """>= 1.0 means the rule fires; larger = stronger."""
        return features.get(self.feature, 0.0) / self.threshold


class RuleBaseline(Method):
    name = "rules"

    def __init__(self, rules_path: str | Path = "rules/b1_rules.yaml",
                 culprit: str | None = None) -> None:
        doc = yaml.safe_load(Path(rules_path).read_text())
        self.rules = [Rule(**r) for r in doc["rules"]]
        self.reference_s = float(doc.get("reference_s", 15))
        self.step_s = float(doc.get("step_s", 5))
        self.culprit = culprit or doc.get("culprit", "downstream")
        if self.culprit not in STRATEGIES:
            raise ValueError(f"culprit must be one of {STRATEGIES}")

    def diagnose(self, incident: Incident) -> MethodResponse:
        if incident.telemetry is None or incident.window is None:
            raise ValueError(f"{incident.id}: no telemetry, B1 needs metrics")

        feats = self.features(incident)
        ranking, rule, fired = self.decide(feats)
        return MethodResponse(
            incident_id=incident.id,
            method=self.name,
            root_cause_service=ranking[0],
            service_ranking=ranking,
            fault_type=rule.fault_type,
            details={
                "culprit_strategy": self.culprit,
                "fallback": not fired,
                "fired": [{"service": s, "rule": r.name, "score": round(sc, 3)}
                          for s, (r, sc) in fired.items()],
                "features": {s: {k: round(v, 4) for k, v in f.items()} for s, f in feats.items()},
            },
        )

    def features(self, incident: Incident) -> dict[str, dict[str, float]]:
        return {s: service_features(incident.telemetry, incident.id, s, incident.window,
                                    self.reference_s, self.step_s) for s in SERVICES}

    def decide(self, feats: dict[str, dict[str, float]]
               ) -> tuple[list[str], Rule, dict[str, tuple[Rule, float]]]:
        """Rules over precomputed features -> (ranking, rule, fired). Split out
        so threshold tuning (rca_eval.tune_rules) can reuse features."""
        fired: dict[str, tuple[Rule, float]] = {}   # first fired rule per service
        best: dict[str, tuple[Rule, float]] = {}    # strongest signal per service
        for svc in SERVICES:
            for rule in self.rules:
                sc = rule.score(feats[svc])
                if svc not in best or sc > best[svc][1]:
                    best[svc] = (rule, sc)
                if sc >= 1.0 and svc not in fired:
                    fired[svc] = (rule, sc)

        by_best = lambda s: best[s][1]  # noqa: E731
        if fired:
            ranked = sorted(fired, key=lambda s: self._key(s, fired[s][1]), reverse=True)
            ranking = ranked + sorted((s for s in SERVICES if s not in fired), key=by_best, reverse=True)
            rule = fired[ranking[0]][0]
        else:
            # Nothing crossed a threshold: take the closest signal.
            ranking = sorted(SERVICES, key=by_best, reverse=True)
            rule = best[ranking[0]][0]
        return ranking, rule, fired

    def _key(self, service: str, score: float) -> tuple:
        if self.culprit == "downstream":
            return (DEPTH[service], score)
        return (score,)

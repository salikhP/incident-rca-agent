"""Tune B1 rule thresholds on the tuning split only, write a new rules file.

    python -m rca_eval.tune_rules --config config.yaml --mode real
    -> rules/b1_rules_tuned.yaml  (then point the rules method at it)

How: features are computed once per tuning incident, then each threshold is
moved over candidate values (the feature values seen in tuning, slightly
below them, and the current value) one rule at a time, a few passes, keeping
the value with the best (top-1, fault-type accuracy). Ties keep the current
value. The culprit strategy (downstream / strongest) is tried both ways.
Single and cascade incidents are never looked at here.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from .data_source import load_incidents
from .methods.rule_baseline import RuleBaseline, STRATEGIES

TUNING_SPLIT = "tuning"


def _score(b1: RuleBaseline, data: list[tuple[dict, Any]]) -> tuple[float, float]:
    top1 = ft = 0
    for feats, gt in data:
        ranking, rule, _ = b1.decide(feats)
        top1 += ranking[0] == gt.root_cause_service
        ft += rule.fault_type == gt.fault_type
    n = len(data) or 1
    return top1 / n, ft / n


def _candidates(values: list[float], current: float) -> list[float]:
    out = {current}
    for v in values:
        if v > 0:
            out |= {v, v * 0.9}
    return sorted(x for x in out if x > 0)


def tune(b1: RuleBaseline, data: list[tuple[dict, Any]], passes: int = 3) -> tuple[RuleBaseline, dict]:
    start = _score(b1, data)
    orig = list(b1.rules)
    best_overall = (start, b1.culprit, orig)
    for culprit in STRATEGIES:
        b1.culprit, b1.rules = culprit, list(orig)
        best = _score(b1, data)
        for _ in range(passes):
            changed = False
            for i, rule in enumerate(b1.rules):
                seen = [f.get(rule.feature, 0.0) for feats, _ in data for f in feats.values()]
                for th in _candidates(seen, rule.threshold):
                    trial = list(b1.rules)
                    trial[i] = replace(rule, threshold=th)
                    old, b1.rules = b1.rules, trial
                    sc = _score(b1, data)
                    if sc > best:
                        best, changed, rule = sc, True, trial[i]
                    else:
                        b1.rules = old
            if not changed:
                break
        if best > best_overall[0]:
            best_overall = (best, culprit, list(b1.rules))
    b1.culprit, b1.rules = best_overall[1], best_overall[2]
    return b1, {"n": len(data), "before": {"top1": start[0], "fault_acc": start[1]},
                "after": {"top1": best_overall[0][0], "fault_acc": best_overall[0][1]}}


def write_rules(b1: RuleBaseline, src: Path, out: Path, summary: dict) -> None:
    doc = yaml.safe_load(src.read_text())
    doc["culprit"] = b1.culprit
    doc["rules"] = [{"name": r.name, "fault_type": r.fault_type, "feature": r.feature,
                     "threshold": float(f"{r.threshold:.4g}")} for r in b1.rules]
    head = (f"# B1 thresholds tuned by rca_eval.tune_rules on {summary['n']} tuning incidents only.\n"
            f"# Tuning top-1 {summary['before']['top1']:.3f} -> {summary['after']['top1']:.3f}, "
            f"fault type {summary['before']['fault_acc']:.3f} -> {summary['after']['fault_acc']:.3f}.\n"
            f"# Source: {src.name}. Do not tune on single/cascade.\n\n")
    out.write_text(head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))


def main(argv: list[str] | None = None) -> Path:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--mode", choices=["mock", "real"])
    p.add_argument("--rules", default="rules/b1_rules.yaml", help="start from these rules")
    p.add_argument("--out", default="rules/b1_rules_tuned.yaml")
    a = p.parse_args(argv)
    cfg_path = Path(a.config)
    base = cfg_path.parent
    config = yaml.safe_load(cfg_path.read_text())
    if a.mode:
        config["data"]["mode"] = a.mode
    config["data"]["splits"] = [TUNING_SPLIT]
    items = load_incidents(config, base)
    if not items:
        raise SystemExit("no tuning incidents found (split 'tuning')")
    src = base / a.rules
    b1 = RuleBaseline(src)
    print(f"computing features for {len(items)} tuning incidents ...", flush=True)
    data = [(b1.features(it.incident), it.ground_truth) for it in items]
    b1, summary = tune(b1, data)
    out = base / a.out
    write_rules(b1, src, out, summary)
    print(f"tuning top-1 {summary['before']['top1']:.3f} -> {summary['after']['top1']:.3f}, "
          f"fault type {summary['before']['fault_acc']:.3f} -> {summary['after']['fault_acc']:.3f}")
    print(f"culprit: {b1.culprit}")
    for r in b1.rules:
        print(f"  {r.name:<16} {r.feature:<20} >= {r.threshold:.4g}")
    print(f"written: {out}")
    return out


if __name__ == "__main__":
    main()

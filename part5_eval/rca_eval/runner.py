"""Evaluation runner: load incidents, run methods, compare with ground truth,
write results.

    python -m rca_eval.runner --config config.yaml
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .contracts import LabeledIncident, MethodResponse
from .data_source import load_incidents, open_stores
from .evidence import DEFAULT_GRACE_S, score_evidence
from .methods import REGISTRY, Method
from .metrics import summarize_by


def selected_specs(config: dict[str, Any], only: list[str] | None = None) -> list[dict[str, Any]]:
    """Enabled method specs from config. `only` (names from config) also turns on
    methods that are disabled there, e.g. --methods agent."""
    out = []
    for spec in config["methods"]:
        label = (spec.get("params") or {}).get("label", spec["name"])
        if only is not None:
            if spec["name"] in only or label in only:
                out.append(spec)
        elif spec.get("enabled", True) is not False:
            out.append(spec)
    return out


def needs_openai_key(specs: list[dict[str, Any]]) -> list[str]:
    """Names of selected methods that will call OpenAI (B2 provider openai, agent
    with a non-dry profile)."""
    names = []
    for spec in specs:
        params = spec.get("params") or {}
        if spec["name"] == "llm" and params.get("provider", "anthropic") == "openai":
            names.append("llm")
        if spec["name"] in ("agent", "multi_agent") and params.get("profile", "gpt-mini") != "dry":
            names.append(params.get("label", spec["name"]))
    return names


def build_methods(config: dict[str, Any], base_dir: str | Path = ".",
                  only: list[str] | None = None) -> list[Method]:
    methods = []
    for spec in selected_specs(config, only):
        cls = REGISTRY.get(spec["name"])
        if cls is None:
            raise ValueError(f"unknown method {spec['name']!r}; known: {sorted(REGISTRY)}")
        params = dict(spec.get("params") or {})
        # Params ending in _path are relative to the config file.
        for k, v in params.items():
            if k.endswith("_path") and v is not None:
                params[k] = str(Path(base_dir) / v)
        methods.append(cls(**params))
    return methods


def run_one(method: Method, item: LabeledIncident) -> tuple[MethodResponse | None, str | None]:
    """Run a method on one incident. Ground truth never reaches the method.

    A method may return a broken answer itself (status parse_error / timeout /
    budget_exceeded); that is not an error of the run, it is scored as a miss."""
    t0 = time.perf_counter()
    try:
        resp = method.diagnose(item.incident)
        elapsed = time.perf_counter() - t0
        resp.latency_ms = elapsed * 1000.0
        if resp.usage.latency_s is None:
            resp.usage.latency_s = elapsed
        resp.validate()
        return resp, None
    except Exception as e:  # one broken incident must not stop the whole run
        return None, f"{type(e).__name__}: {e}"


def score(method: Method, item: LabeledIncident,
          resp: MethodResponse | None, error: str | None,
          store: Any = None, grace_s: float = DEFAULT_GRACE_S) -> dict[str, Any]:
    """Compare one answer with ground truth. `store` (GroundTruthStore) is
    needed only to check cited evidence."""
    gt = item.ground_truth
    row: dict[str, Any] = {
        "incident_id": item.incident.id,
        "split": item.split,
        "method": method.name,
        "gt_root_cause_service": gt.root_cause_service,
        "gt_fault_type": gt.fault_type,
        "error": error,
        # "exception" = the method crashed or broke the contract (not a contract status).
        "status": resp.status if resp else "exception",
        "response": resp.to_dict() if resp else None,
    }
    usage = None if resp is None else {
        "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
        "cost_usd": resp.usage.cost_usd, "tool_calls": resp.usage.tool_calls,
        "latency_s": resp.usage.latency_s, "model": resp.usage.model}
    if resp is None or resp.status != "ok":
        # A crashed or broken answer counts as a wrong answer for top-1/top-3 and
        # fault type. A broken answer still cost time and money, so keep those.
        row.update(top1_correct=False, top3_correct=False, fault_type_correct=False,
                   latency_ms=resp.latency_ms if resp else None, usage=usage,
                   blamed_victim=False, evidence=None)
        return row
    ranking = resp.service_ranking
    row.update(
        top1_correct=resp.root_cause_service == gt.root_cause_service,
        top3_correct=gt.root_cause_service in ranking[:3],
        fault_type_correct=(None if resp.fault_type is None
                            else resp.fault_type == gt.fault_type),
        latency_ms=resp.latency_ms,
        usage=usage,
        # For the "blamed the victim instead of the culprit" analysis.
        blamed_victim=resp.root_cause_service in gt.affected_services,
        evidence=(score_evidence(store, item.incident.id, resp.evidence, gt, grace_s)
                  if store is not None and (resp.evidence or gt.evidence_records or gt.metric_evidence) else None),
    )
    return row


# Methods that cost money. Their answers are saved one file per incident, so
# a stopped run (Ctrl+C, network) resumes without paying twice.
PAID_METHODS = {"llm", "agent", "multi_agent"}


def run_cached(method: Method, item: LabeledIncident, cache_dir: Path | None
               ) -> tuple[MethodResponse | None, str | None, bool]:
    """run_one with a per-incident cache for paid methods. Crashes are not cached."""
    f = None
    if cache_dir is not None and (method.name in PAID_METHODS or type(method).name in PAID_METHODS):
        f = cache_dir / method.name / f"{item.incident.id}.json"
        if f.is_file():
            resp = MethodResponse.from_dict(json.loads(f.read_text(encoding="utf-8")), method=method.name)
            return resp, None, True
    resp, err = run_one(method, item)
    if f is not None and resp is not None:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(resp.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return resp, err, False


def _progress(i: int, n: int, method: Method, item: LabeledIncident,
              resp: MethodResponse | None, err: str | None, cached: bool) -> None:
    if resp is None:
        what = f"ERROR {err}"
    else:
        what = (f"{resp.status:<15} {str(resp.root_cause_service):<10} "
                f"${resp.usage.cost_usd or 0:.4f} {(resp.latency_ms or 0) / 1000:.1f}s")
    print(f"[{method.name}] {i}/{n} {item.incident.id} ({item.split}) {what}"
          f"{'  (из кэша)' if cached else ''}", flush=True)


def evaluate(config: dict[str, Any], base_dir: str | Path = ".", incidents: list[str] | None = None,
             methods: list[str] | None = None, cache_dir: str | Path | None = None,
             progress: bool = False) -> tuple[list[dict], dict]:
    stores = open_stores(config, base_dir)
    items = load_incidents(config, base_dir, stores=stores)
    if incidents:
        items = [it for it in items if it.incident.id in set(incidents)]
    grace_s = (config.get("evidence") or {}).get("grace_s", DEFAULT_GRACE_S)
    cache = Path(cache_dir) if cache_dir else None
    rows = []
    for m in build_methods(config, base_dir, only=methods):
        for i, it in enumerate(items, 1):
            resp, err, cached = run_cached(m, it, cache)
            if progress and (m.name in PAID_METHODS or type(m).name in PAID_METHODS):
                _progress(i, len(items), m, it, resp, err, cached)
            elif progress and i == len(items):
                print(f"[{m.name}] готово: {len(items)} инцидентов", flush=True)
            rows.append(score(m, it, resp, err, store=stores[0], grace_s=grace_s))
    return rows, summarize_by(rows)


def write_results(rows: list[dict], metrics: dict, config: dict[str, Any],
                  out_root: str | Path) -> Path:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = Path(out_root) / f"{config['data']['mode']}_{run_id}"
    out.mkdir(parents=True, exist_ok=False)
    with open(out / "responses.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (out / "metrics.json").write_text(json.dumps(
        {"data_mode": config["data"]["mode"], "metrics": metrics},
        indent=2, ensure_ascii=False))
    (out / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    return out


def print_table(metrics: dict) -> None:
    fmt = lambda x: "-" if x is None else f"{x:.3f}"  # noqa: E731
    print(f"{'method':<12}{'split':<10}{'n':>4}{'top1':>8}{'top3':>7}{'fault_acc':>11}"
          f"{'ev_prec':>9}{'ev_rec':>8}{'lat_p50_ms':>12}{'cost_usd':>10}")
    for m, by in metrics.items():
        for s, v in by.items():
            lat = None if v["latency_ms"] is None else v["latency_ms"]["p50"]
            print(f"{m:<12}{s:<10}{v['n']:>4}{v['top1']:>8.3f}{v['top3']:>7.3f}"
                  f"{fmt(v['fault_type_accuracy']):>11}{fmt(v['evidence_precision']):>9}"
                  f"{fmt(v['evidence_recall']):>8}{fmt(lat):>12}{v['cost_usd']['total']:>10.4f}")


def main(argv: list[str] | None = None) -> Path:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--mode", choices=["mock", "real"],
                   help="override data.mode from the config")
    p.add_argument("--no-report", action="store_true",
                   help="skip CSV tables and PNG charts (results/<run>/report/)")
    p.add_argument("--splits", nargs="+", help="only these splits, e.g. single cascade")
    p.add_argument("--incidents", nargs="+", help="only these incidents, e.g. EXP-031 EXP-140")
    p.add_argument("--methods", nargs="+",
                   help="only these methods (by name in config), also if disabled there")
    p.add_argument("--rules", help="rules file for B1, e.g. rules/b1_rules_tuned.yaml")
    p.add_argument("--no-cache", action="store_true",
                   help="ask paid methods (llm, agent) again instead of reusing results/cache/")
    a = p.parse_args(argv)
    cfg_path = Path(a.config)
    config = yaml.safe_load(cfg_path.read_text())
    if a.mode:
        config["data"]["mode"] = a.mode
    if a.splits:
        config["data"]["splits"] = a.splits
    if a.rules:
        for spec in config["methods"]:
            if spec["name"] == "rules":
                spec.setdefault("params", {})["rules_path"] = a.rules
    paid = needs_openai_key(selected_specs(config, a.methods))
    if paid and not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit(f"Нет ключа OpenAI, а методы {', '.join(paid)} его требуют.\n"
                         "Выполните в этом же окне терминала: export OPENAI_API_KEY='sk-...'\n"
                         "или запустите без них: --methods random rules baro")
    base = cfg_path.parent
    cache = None if a.no_cache else base / config.get("output_dir", "results") / "cache" / config["data"]["mode"]
    rows, metrics = evaluate(config, base, incidents=a.incidents, methods=a.methods,
                             cache_dir=cache, progress=True)
    out = write_results(rows, metrics, config, base / config.get("output_dir", "results"))
    print_table(metrics)
    if not a.no_report:
        from .report import make_report
        print(f"report: {make_report(out)}")
    if config["data"]["mode"] == "mock":
        print("\nMOCK DATA: these numbers check the pipeline only, not for slides.")
    print(f"results: {out}")
    return out


if __name__ == "__main__":
    main()

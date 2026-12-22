"""Final-run helpers: B1 threshold tuning, runner filters and the cache for paid methods."""
import json
from dataclasses import replace

import pytest

from rca_eval.methods.llm_baseline import OpenAIClient, make_client
from rca_eval.methods.rule_baseline import RuleBaseline
from rca_eval.runner import build_methods, evaluate
from rca_eval.tune_rules import tune, write_rules

from conftest import ROOT


def test_tune_never_gets_worse_and_writes_valid_rules(mock_items, tmp_path):
    b1 = RuleBaseline(ROOT / "rules" / "b1_rules.yaml")
    # Spoil one threshold so there is something to fix.
    b1.rules = [replace(r, threshold=r.threshold * 50) if r.name == "errors_5xx" else r for r in b1.rules]
    data = [(b1.features(it.incident), it.ground_truth) for it in mock_items]
    b1, summary = tune(b1, data)
    assert summary["after"]["top1"] >= summary["before"]["top1"]
    assert (summary["after"]["top1"], summary["after"]["fault_acc"]) >= \
           (summary["before"]["top1"], summary["before"]["fault_acc"])
    out = tmp_path / "tuned.yaml"
    write_rules(b1, ROOT / "rules" / "b1_rules.yaml", out, summary)
    again = RuleBaseline(out)  # loads and validates
    assert [r.name for r in again.rules] == [r.name for r in b1.rules]
    assert "tuning incidents only" in out.read_text()


def test_methods_filter_turns_on_disabled(mock_config):
    cfg = dict(mock_config, methods=mock_config["methods"] + [
        {"name": "llm", "enabled": False, "params": {"provider": "mock"}}])
    assert [m.name for m in build_methods(cfg)] == ["random", "rules"]
    assert [m.name for m in build_methods(cfg, only=["llm"])] == ["llm"]


def test_incident_filter_and_cache(mock_config, mock_items, tmp_path):
    cfg = dict(mock_config, methods=[{"name": "llm", "params": {"provider": "mock"}}])
    ids = [it.incident.id for it in mock_items[:2]]
    rows, _ = evaluate(cfg, incidents=ids, cache_dir=tmp_path)
    assert [r["incident_id"] for r in rows] == ids
    files = sorted(p.name for p in (tmp_path / "llm").iterdir())
    assert files == sorted(f"{i}.json" for i in ids)
    # Second run reads the cache: change a cached answer and see it come back.
    f = tmp_path / "llm" / f"{ids[0]}.json"
    d = json.loads(f.read_text())
    d["next_check"] = "from cache"
    f.write_text(json.dumps(d))
    rows2, _ = evaluate(cfg, incidents=ids, cache_dir=tmp_path)
    assert rows2[0]["response"]["next_check"] == "from cache"
    assert rows2[0]["top1_correct"] == rows[0]["top1_correct"]


def test_free_methods_are_not_cached(mock_config, mock_items, tmp_path):
    evaluate(mock_config, incidents=[mock_items[0].incident.id], cache_dir=tmp_path)
    assert not any(tmp_path.iterdir())


def test_openai_provider_registered():
    pytest.importorskip("openai")
    import os
    old = os.environ.get("OPENAI_API_KEY")
    os.environ.setdefault("OPENAI_API_KEY", "sk-test-not-used")
    try:
        c = make_client("openai", model="gpt-5.4-mini", max_tokens=100, effort="low", fallbacks=False)
    finally:
        if old is None:
            os.environ.pop("OPENAI_API_KEY", None)
    assert isinstance(c, OpenAIClient) and c.model == "gpt-5.4-mini" and c.effort == "low"


def test_metric_evidence_as_json_string():
    from rca_eval.contracts import ground_truth_from_store
    ref = {"service": "orders", "metric": "db_pool_acquired_conns", "timestamp": "2026-12-10T00:00:00.000Z",
           "labels": {}, "value": 10}
    row = {"experiment_id": "EXP-1", "split": "cascade", "root_cause_service": "orders",
           "fault_type": "db_pool_exhaustion", "metric_evidence": json.dumps([ref])}
    _, gt = ground_truth_from_store(row)
    assert gt.metric_evidence == (ref,)
    row["metric_evidence"] = [ref]
    assert ground_truth_from_store(row)[1].metric_evidence == (ref,)

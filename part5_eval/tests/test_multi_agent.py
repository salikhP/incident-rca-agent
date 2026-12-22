"""multi_agent in the evaluation: selection, key check, cache folder."""
from rca_eval.runner import PAID_METHODS, build_methods, evaluate, needs_openai_key, selected_specs

CFG = {"methods": [{"name": "agent", "enabled": False, "params": {"profile": "dry"}},
                   {"name": "multi_agent", "enabled": False, "params": {"profile": "dry"}}]}


def test_agent_and_multi_agent_are_selected_separately():
    assert [m.name for m in build_methods(CFG, only=["agent"])] == ["agent"]
    assert [m.name for m in build_methods(CFG, only=["multi_agent"])] == ["multi_agent"]


def test_multi_agent_is_paid_and_needs_key():
    specs = selected_specs({"methods": [{"name": "multi_agent"}]})
    assert needs_openai_key(specs) == ["multi_agent"] and "multi_agent" in PAID_METHODS


def test_dry_run_through_runner(mock_config, tmp_path):
    cfg = {**mock_config, "methods": CFG["methods"]}
    rows, _ = evaluate(cfg, incidents=["EXP-002"], methods=["multi_agent"], cache_dir=tmp_path)
    assert rows[0]["status"] == "ok" and rows[0]["method"] == "multi_agent"
    assert (tmp_path / "multi_agent" / "EXP-002.json").is_file()

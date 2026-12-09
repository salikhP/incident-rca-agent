"""Agent loop, tools, evidence checks and providers, without network.

Needs the mock telemetry DB: cd telemetry && python tools/mock_data.py --out data
&& python -m rca_telemetry.convert --data data. Tests skip without it.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "telemetry"), str(ROOT / "part5_eval")]

from rca_agent import AgentConfig, RCAAgent  # noqa: E402
from rca_agent.agent import UsageMeter  # noqa: E402
from rca_agent.providers import (OpenAIConversation, ScriptedProvider,  # noqa: E402
                                 ToolCall, ToolResult, Turn, ProviderTimeout)
from rca_agent.tools import Toolbox  # noqa: E402

DATA = ROOT / "telemetry" / "data"
pytestmark = pytest.mark.skipif(not (DATA / "telemetry.duckdb").is_file(), reason="no mock telemetry DB")
EXP = "EXP-002"  # orders, db_pool_exhaustion


@pytest.fixture(scope="module")
def tel():
    from rca_telemetry import GroundTruthStore
    return GroundTruthStore(str(DATA))  # a superset of Telemetry; the agent only uses Telemetry methods


def _pool_timeout_line(tel):
    w = tel.get_window(EXP)
    return tel.get_logs(EXP, service="orders", outcome="pool_timeout", t_from=w["from"], t_to=w["to"], limit=1)[0]


def _pool_sample(tel):
    w = tel.get_window(EXP)
    rows = tel.get_metrics(EXP, "orders", "db_pool_acquired_conns", t_from=w["from"], t_to=w["to"], limit=5000)
    return max(rows, key=lambda r: r["value"])


def _submit(evidence, root="orders", ft="db_pool_exhaustion", cid="s"):
    return Turn(stop="tool_use", input_tokens=1000, output_tokens=100, tool_calls=[ToolCall(cid, "submit_diagnosis", {
        "root_cause_service": root, "service_ranking": [root, "gateway"], "fault_type": ft,
        "confidence": 0.9, "affected_services": ["gateway"], "evidence": evidence,
        "next_check": "check who holds orders DB connections", "reasoning": "pool pinned at max"})])


def _run(tel, turns, **cfg):
    agent = RCAAgent(tel, AgentConfig(provider="scripted", model="scripted",
                                      price_per_mtok={"input": 1.0, "output": 10.0}, **cfg),
                     provider=ScriptedProvider(turns))
    return agent.diagnose(EXP)


def test_happy_path_contract_and_evaluator_accepts_evidence(tel):
    line, sample = _pool_timeout_line(tel), _pool_sample(tel)
    resp = _run(tel, [
        Turn(stop="tool_use", input_tokens=500, output_tokens=50,
             tool_calls=[ToolCall("a", "service_overview", {}),
                         ToolCall("b", "search_logs", {"service": "orders", "outcome": "pool_timeout", "limit": 2})]),
        _submit([
            {"source": "log", "service": "orders", "record_id": line["record_id"], "timestamp": line["ts"],
             "quote": "pool acquire timeout"},
            {"source": "metric", "service": "orders", "metric": "db_pool_acquired_conns", "labels": None,
             "timestamp": sample["timestamp"], "value": sample["value"]},
        ]),
    ])
    assert resp["status"] == "ok" and resp["schema_version"] == "1.0"
    assert resp["root_cause_service"] == "orders" and resp["service_ranking"][0] == "orders"
    assert sorted(resp["service_ranking"]) == sorted(["gateway", "orders", "inventory", "payments"])
    assert resp["affected_services"] == ["gateway"]
    assert len(resp["evidence"]) == 2 and resp["evidence"][1]["window"]
    u = resp["usage"]
    assert u["tool_calls"] == 2 and u["input_tokens"] == 1500 and u["output_tokens"] == 150
    assert u["cost_usd"] == pytest.approx((1500 * 1 + 150 * 10) / 1e6)

    # Same answer through Madi's contract and evidence checker with the true fault window.
    from rca_eval.contracts import MethodResponse, ground_truth_from_store
    from rca_eval.evidence import score_evidence
    mr = MethodResponse.from_dict(resp)
    mr.validate()
    _, gt = ground_truth_from_store(tel.get_ground_truth(EXP))
    sc = score_evidence(tel, EXP, mr.evidence, gt)
    assert sc["precision"] == 1.0, sc["checks"]


def test_invalid_evidence_goes_back_then_fixed(tel):
    line = _pool_timeout_line(tel)
    bad = {"source": "log", "service": "orders", "record_id": line["record_id"], "timestamp": line["ts"],
           "quote": "POOL ACQUIRE TIMEOUT"}   # wrong case: not an exact substring
    good = dict(bad, quote="pool acquire timeout")
    seen = {}

    def second(log):
        seen["feedback"] = log[-1][1][0]
        return _submit([good], cid="s2")

    resp = _run(tel, [_submit([bad]), second])
    assert seen["feedback"].is_error and "evidence[0]" in seen["feedback"].content
    assert resp["status"] == "ok" and resp["evidence"][0]["quote"] == "pool acquire timeout"
    assert [s.get("submit") for s in resp["details"]["trace"]] == ["bad_evidence", "accepted"]


def test_invalid_evidence_dropped_after_repair_budget(tel):
    fake = {"source": "log", "service": "orders", "record_id": f"{EXP}:orders:999999", "timestamp": "x",
            "quote": "made up"}
    resp = _run(tel, [_submit([fake]), _submit([fake], cid="s2")])
    assert resp["status"] == "ok" and resp["evidence"] == []
    assert "not found" in resp["details"]["evidence_dropped"][0]["reason"]


def test_log_service_and_timestamp_repaired_from_record(tel):
    line = _pool_timeout_line(tel)
    ev = {"source": "log", "service": "gateway", "record_id": line["record_id"], "timestamp": "2000-01-01T00:00:00Z",
          "quote": "pool_timeout"}
    resp = _run(tel, [_submit([ev])])
    assert resp["evidence"][0]["service"] == "orders" and resp["evidence"][0]["timestamp"] == line["ts"]


def test_quote_matching_only_ids_is_rejected(tel):
    line = _pool_timeout_line(tel)
    ev = {"source": "log", "service": "orders", "record_id": line["record_id"], "timestamp": line["ts"],
          "quote": EXP}
    resp = _run(tel, [_submit([ev]), _submit([ev], cid="s2")])
    assert resp["evidence"] == []


def test_bad_schema_is_sent_back(tel):
    resp = _run(tel, [_submit([], root="database"), _submit([], cid="s2")])
    assert resp["status"] == "ok"
    assert resp["details"]["trace"][0]["submit"] == "invalid"


def test_text_only_answers_become_parse_error(tel):
    resp = _run(tel, [Turn(text="It is orders."), Turn(text="orders"), Turn(text="really orders")])
    assert resp["status"] == "parse_error" and resp["root_cause_service"] is None
    assert resp["usage"]["model"] == "scripted"


def test_turn_budget_exceeded(tel):
    loop = [Turn(stop="tool_use", tool_calls=[ToolCall(f"c{i}", "count_logs", {})]) for i in range(10)]
    resp = _run(tel, loop, max_turns=3)
    assert resp["status"] == "budget_exceeded" and resp["usage"]["tool_calls"] == 3


def test_token_budget_exceeded(tel):
    big = Turn(stop="tool_use", input_tokens=10_000, tool_calls=[ToolCall("c", "count_logs", {})])
    resp = _run(tel, [big, big], max_total_tokens=5_000)
    assert resp["status"] == "budget_exceeded"


def test_timeout(tel):
    def slow(log):
        raise ProviderTimeout("request timed out")
    assert _run(tel, [slow])["status"] == "timeout"
    assert _run(tel, [_submit([])], max_time_s=0)["status"] == "timeout"


def test_tool_errors_do_not_crash(tel):
    tb = Toolbox(tel, EXP)
    for name, args in [("search_logs", {"service": "db"}), ("metric_series", {"service": "orders", "metric": "nope"}),
                       ("nope", {}), ("search_logs", {"t_from": "yesterday"}), ("count_logs", {"group_by": ["msg"]}),
                       ("get_log_record", {"record_id": "EXP-999:x:1"}), ("search_logs", {"bogus": 1})]:
        text, err = tb.run(name, args)
        assert err and text.startswith("error"), (name, text)


def test_tools_clamp_to_window_and_cap_size(tel):
    tb = Toolbox(tel, EXP)
    out = json.loads(tb.run("search_logs", {"limit": 500, "t_from": "1999-01-01T00:00:00Z"})[0])
    assert 20 < out["n"] <= 50 and out["more_available"]
    assert all(tb.window["from"] <= ln["ts"] <= tb.window["to"] for ln in out["lines"])
    for name in ("service_overview", "get_incident_window"):
        text, err = tb.run(name, {})
        assert not err and len(text) <= 12100 and json.loads(text)


def test_cache_pricing():
    m = UsageMeter({"input": 4.0, "output": 20.0, "cache_write": 5.0, "cache_read": 0.2})
    m.add(Turn(input_tokens=1000, cache_write_tokens=2000, cache_read_tokens=10_000, output_tokens=500))
    assert m.total_input == 13_000
    assert m.cost == pytest.approx((1000 * 4 + 2000 * 5 + 10_000 * 0.2 + 500 * 20) / 1e6)


# ------------------------------------------------------------ provider with a fake SDK client

def test_openai_conversation_shapes():
    reasoning = NS(type="reasoning", id="rs1", encrypted_content="enc")
    fc = NS(type="function_call", call_id="call1", name="submit_diagnosis", arguments='{"root_cause_service": "orders"')
    r = NS(output=[reasoning, fc], status="completed", incomplete_details=None, model="gpt-5.4-mini",
           usage=NS(input_tokens=1000, output_tokens=50, input_tokens_details=NS(cached_tokens=600),
                    output_tokens_details=NS(reasoning_tokens=30)))
    calls = []
    client = NS(responses=NS(create=lambda **kw: calls.append(kw) or r))
    p = NS(openai=NS(APITimeoutError=TimeoutError), client=client, model="gpt-5.4-mini", effort="medium",
           max_tokens=16000)
    conv = OpenAIConversation(p, "sys", [{"name": "x", "description": "d", "parameters": {}}], "go")
    t = conv.step(60)
    assert t.stop == "tool_use" and t.input_tokens == 400 and t.cache_read_tokens == 600 and t.output_tokens == 50
    assert t.reasoning_tokens == 30
    assert t.tool_calls[0].args is None                       # broken JSON -> agent replies with an error
    kw = calls[0]
    assert kw["reasoning"] == {"effort": "medium"} and kw["store"] is False and kw["instructions"] == "sys"
    assert kw["include"] == ["reasoning.encrypted_content"] and kw["tools"][0]["name"] == "x"
    assert conv.items[1] is reasoning and conv.items[2] is fc  # output items passed back unchanged
    conv.add_tool_results([ToolResult("call1", "bad", True)])
    assert conv.items[-1] == {"type": "function_call_output", "call_id": "call1", "output": "ERROR: bad"}

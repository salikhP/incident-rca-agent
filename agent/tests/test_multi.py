"""Multi-agent team without network: isolation, messages, limits, contract."""
from __future__ import annotations

import json
import threading

import pytest
from test_agent import DATA, EXP, _pool_timeout_line, _submit, tel  # noqa: F401

from rca_agent import AgentConfig, MultiAgentRCA
from rca_agent.multi_dry import role_of
from rca_agent.providers import ProviderTimeout, ScriptedConversation, ToolCall, Turn
from rca_agent.service_tools import ServiceToolbox
from rca_agent.tools import SERVICES

pytestmark = pytest.mark.skipif(not (DATA / "telemetry.duckdb").is_file(), reason="no mock telemetry DB")


def call(name, args, cid="c", **kw):
    return Turn(stop="tool_use", input_tokens=100, output_tokens=10, tool_calls=[ToolCall(cid, name, args)], **kw)


def report(state="healthy", **kw):
    return call("report", {"state": state, "confidence": 0.8, "summary": f"{state} summary", **kw})


class Team:
    """Scripted provider with separate turns for every role."""

    def __init__(self, **turns):
        self.turns = {**{s: [report()] for s in SERVICES}, **turns}
        self.convs, self.tools, self.lock = {}, {}, threading.Lock()

    def start(self, system, tools, user):
        role = role_of(tools)
        with self.lock:
            self.convs[role] = ScriptedConversation(self.turns[role], user)
            self.tools[role] = [t["name"] for t in tools]
        return self.convs[role]


def run(tel, team, **cfg):  # noqa: F811
    return MultiAgentRCA(tel, AgentConfig(provider="scripted", model="scripted",
                                          price_per_mtok={"input": 1.0, "output": 10.0}, **cfg),
                         provider=team).diagnose(EXP)


def test_service_agent_sees_only_its_service(tel):  # noqa: F811
    tb = ServiceToolbox(tel, EXP, "gateway")
    foreign = _pool_timeout_line(tel)
    for name, args in [("search_logs", {"service": "orders"}), ("count_logs", {"service": "orders"}),
                       ("get_log_record", {"record_id": foreign["record_id"]}),
                       ("metric_series", {"service": "orders", "metric": "up"}),
                       ("metric_series", {"service": "postgres", "metric": "container_cpu_percent"})]:
        text, err = tb.run(name, args)
        assert err and "only see" in text, (name, text)
    assert list(json.loads(tb.run("service_overview", {})[0])["services"]) == ["gateway"]
    assert list(json.loads(tb.run("get_incident_window", {})[0])["metrics"]) == ["gateway"]
    rows = json.loads(tb.run("count_logs", {"group_by": ["service"]})[0])
    assert [r["service"] for r in rows] == ["gateway"]
    # Following a request does not lead into another service.
    rid = tel.get_record(foreign["record_id"])["request_id"]
    lines = json.loads(tb.run("search_logs", {"request_id": rid})[0])["lines"]
    assert all(x["service"] == "gateway" for x in lines)
    assert not tb.run("metric_series", {"metric": "up"})[1]


def test_complaint_reaches_blamed_agent_and_coordinator(tel):  # noqa: F811
    line = _pool_timeout_line(tel)
    ev = {"source": "log", "service": "orders", "record_id": line["record_id"], "timestamp": line["ts"],
          "quote": "pool acquire timeout"}
    seen = {}

    def orders_reply(log):
        seen["complaint"] = log[-1][1]
        return call("reply", {"own_fault": True, "fault_type": "db_pool_exhaustion", "explanation": "pool is full"})

    def decide(log):
        seen["coordinator"] = log[0][1]
        return _submit([ev])

    team = Team(gateway=[report("victim", blames=["orders"])],
                orders=[report("own_fault", fault_type="db_pool_exhaustion", evidence=[ev]), orders_reply],
                coordinator=[decide])
    resp = run(tel, team)
    assert resp["status"] == "ok" and resp["root_cause_service"] == "orders" and len(resp["evidence"]) == 1
    assert "from gateway: victim summary" in seen["complaint"]
    assert "pool is full" in seen["coordinator"]
    assert team.tools["coordinator"] == ["ask_agent", "submit_diagnosis"]   # no telemetry
    kinds = [(m["kind"], m["from"], m["to"]) for m in resp["details"]["messages"]]
    assert kinds[4:] == [("complaint", "gateway", "orders"), ("reply", "orders", "gateway")]
    # 4 reports + reply + decision; usage covers the whole team.
    assert resp["usage"]["input_tokens"] == 5 * 100 + 1000 and set(resp["details"]["cost_by_agent"]) == {
        *SERVICES, "coordinator"}
    from rca_eval.contracts import MethodResponse
    MethodResponse.from_dict(resp).validate()


def test_coordinator_questions_are_answered_and_limited(tel):  # noqa: F811
    ask = lambda i: call("ask_agent", {"service": "payments", "question": f"q{i}?"}, cid=f"a{i}")  # noqa: E731
    ans = call("reply", {"own_fault": False, "explanation": "all normal"})
    seen = {}

    def last(log):
        seen["refused"] = log[-1][1][0]
        return _submit([])

    team = Team(payments=[report(), ans, ans, ans], coordinator=[ask(0), ask(1), ask(2), ask(3), last])
    resp = run(tel, team)
    assert resp["status"] == "ok"
    assert [m["content"] for m in resp["details"]["messages"] if m["kind"] == "question"] == ["q0?", "q1?", "q2?"]
    assert seen["refused"].is_error and "no questions left" in seen["refused"].content


def test_failed_agent_becomes_no_report(tel):  # noqa: F811
    def slow(log):
        raise ProviderTimeout("slow")
    resp = run(tel, Team(inventory=[slow], payments=[Turn(text="hm")] * 6, coordinator=[_submit([])]))
    got = {m["from"]: m["content"] for m in resp["details"]["messages"]}
    assert resp["status"] == "ok"
    assert got["inventory"]["state"] == "no_report" and got["inventory"]["error"] == "timeout"
    assert got["payments"]["state"] == "no_report"


def test_bad_reports_are_sent_back(tel):  # noqa: F811
    line = _pool_timeout_line(tel)
    foreign = {"source": "log", "service": "gateway", "record_id": line["record_id"], "timestamp": line["ts"],
               "quote": "pool acquire timeout"}
    team = Team(gateway=[report("victim", blames=["payments"]), report("healthy", evidence=[foreign]),
                         report("healthy", evidence=[foreign])],   # second time it is dropped
                orders=[report("own_fault"), report("own_fault", fault_type="db_slow")],
                coordinator=[_submit([])])
    resp = run(tel, team)
    got = {m["from"]: m["content"] for m in resp["details"]["messages"]}
    assert got["gateway"]["state"] == "healthy" and got["gateway"]["evidence"] == []
    assert got["orders"]["fault_type"] == "db_slow"


def test_team_budget_and_timeout(tel):  # noqa: F811
    assert run(tel, Team(coordinator=[_submit([])]), max_total_tokens=300)["status"] == "budget_exceeded"
    assert run(tel, Team(coordinator=[_submit([])]), max_time_s=0)["status"] == "timeout"
    assert run(tel, Team(coordinator=[Turn(text="orders")] * 3))["status"] == "parse_error"


def test_api_error_is_raised_not_hidden(tel):  # noqa: F811
    def broken(log):
        raise RuntimeError("401")
    with pytest.raises(RuntimeError):
        run(tel, Team(orders=[broken], coordinator=[_submit([])]))


def test_dry_profile_runs_on_all_mock_incidents(tel):  # noqa: F811
    team = MultiAgentRCA(tel, AgentConfig(provider="scripted", model="scripted"))
    for exp in tel.list_experiments():
        assert team.diagnose(exp)["status"] == "ok"


def test_report_rejected_on_the_last_turn_is_not_lost(tel):  # noqa: F811
    """Bad evidence is dropped, a message with errors gets extra turns."""
    fake = {"source": "log", "service": "orders", "record_id": f"{EXP}:orders:999999", "timestamp": "x", "quote": "made up"}
    look = [call("count_logs", {}) for _ in range(7)]
    team = Team(orders=look + [report("own_fault", fault_type="db_slow", evidence=[fake])],
                gateway=look + [report("own_fault"), report("own_fault", fault_type="crash")],
                coordinator=[_submit([])])
    got = {m["from"]: m["content"] for m in run(tel, team)["details"]["messages"]}
    assert got["orders"]["fault_type"] == "db_slow" and got["orders"]["evidence"] == []
    assert got["gateway"]["fault_type"] == "crash"


def test_baseline_evidence_is_sent_back(tel):  # noqa: F811
    w = tel.get_window(EXP)
    first = tel.get_metrics(EXP, "orders", "db_pool_acquired_conns", t_from=w["from"], t_to=w["to"], limit=1)[0]
    ev = {"source": "metric", "service": "orders", "metric": "db_pool_acquired_conns", "timestamp": first["timestamp"]}
    seen = {}

    def second(log):
        seen["feedback"] = log[-1][1][0]
        return report("own_fault", fault_type="db_slow")

    run(tel, Team(orders=[report("own_fault", fault_type="db_slow", evidence=[ev]), second],
                  coordinator=[_submit([])]))
    assert seen["feedback"].is_error and "this is the baseline" in seen["feedback"].content


def test_reports_carry_measurements_made_by_code(tel):  # noqa: F811
    seen = {}

    def decide(log):
        seen["reports"] = json.loads(log[0][1].split("\n", 1)[1])["reports"]
        return _submit([])

    run(tel, Team(payments=[Turn(text="hm")] * 12, coordinator=[decide]))
    got = {r["service"]: r["measurements"] for r in seen["reports"]}
    assert got["orders"]["db_pool_acquired_conns"]["rest_max"] == got["orders"]["db_pool_max_conns"]
    assert "http_p95_s" in got["payments"]      # also when the agent itself sent no report

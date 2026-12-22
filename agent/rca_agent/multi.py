"""Multi-agent RCA: one agent per service plus a coordinator.

1. Reports.   Four service agents investigate in parallel, each only its own
              service (service_tools.py), and send `report`.
2. Complaints. If a report blames a callee, the complaint is passed to that
              service's agent, which checks its data and answers with `reply`.
3. Decision.  The coordinator has no telemetry tools. It reads all messages and a few
              key numbers that code attaches to every report, may ask
              agents up to `questions` times and submits the diagnosis in the
              same contract as the single agent (same schema, same evidence check).

Messages go through this code, so their number is bounded; they are all kept
in details.messages. One budget (AgentConfig: tokens, cost, time) covers the
whole team. Service agents stop at SERVICE_SHARE of it, so that the coordinator
can still answer. A service agent that fails becomes "no_report"; the run goes on.
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from . import multi_prompts as mp
from . import prompts
from .agent import AgentConfig, RCAAgent, UsageMeter
from .contract import SUBMIT_SCHEMA, SUBMIT_SPEC, build_response
from .providers import Provider, ProviderTimeout, ToolResult, Turn
from .service_tools import CALLEES, ServiceToolbox
from .tools import FAULT_TYPES, SERVICES, Toolbox, parse_ts
from .verify import verify_all

SERVICE_SHARE = 0.75
STATES = ("healthy", "victim", "own_fault")
MAX_AGENT_EVIDENCE = 4
FIX_TURNS = 2                  # extra model calls when a message was rejected on the last turn


@dataclass
class TeamLimits:
    report_turns: int = 8          # model calls of a service agent before its report
    reply_turns: int = 3           # model calls per reply
    coordinator_turns: int = 6
    questions: int = 3             # coordinator -> agent, whole incident
    tool_calls_per_agent: int = 12


# ------------------------------------------------------------------ messages

_FAULT = {"type": ["string", "null"], "enum": list(FAULT_TYPES) + [None],
          "description": "required if the service itself is broken, else null"}
_EVIDENCE = dict(SUBMIT_SCHEMA["properties"]["evidence"], maxItems=MAX_AGENT_EVIDENCE)


def report_spec(service: str) -> dict[str, Any]:
    props: dict[str, Any] = {
        "state": {"type": "string", "enum": list(STATES)},
        "fault_type": _FAULT,
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "first_anomaly_s": {"type": ["number", "null"], "description": "seconds from the window start"},
        "summary": {"type": "string", "description": "2-4 sentences with numbers, baseline -> anomaly"},
        "evidence": _EVIDENCE,
    }
    if CALLEES[service]:
        props["blames"] = {"type": "array", "items": {"type": "string", "enum": list(CALLEES[service])},
                           "description": "services you call that caused your symptoms; empty if none"}
    return {"name": "report", "description": f"Send the report about {service} to the team. Call it once.",
            "parameters": {"type": "object", "properties": props,
                           "required": ["state", "confidence", "summary"], "additionalProperties": False}}


REPLY_SPEC = {
    "name": "reply",
    "description": "Answer a message from another agent or the coordinator. Only after such a message.",
    "parameters": {"type": "object", "properties": {
        "own_fault": {"type": "boolean", "description": "true if your service itself is broken"},
        "fault_type": _FAULT,
        "explanation": {"type": "string", "description": "2-4 sentences with numbers"},
        "evidence": _EVIDENCE,
    }, "required": ["own_fault", "explanation"], "additionalProperties": False},
}

ASK_SPEC = {
    "name": "ask_agent",
    "description": "Ask the agent of one service a question. It checks its telemetry and replies.",
    "parameters": {"type": "object", "properties": {
        "service": {"type": "string", "enum": list(SERVICES)},
        "question": {"type": "string"},
    }, "required": ["service", "question"], "additionalProperties": False},
}


def check_message(kind: str, service: str, d: dict[str, Any]) -> list[str]:
    errs = []
    broken = d.get("state") == "own_fault" if kind == "report" else d.get("own_fault") is True
    if kind == "report":
        if d.get("state") not in STATES:
            errs.append(f"state must be one of {list(STATES)}")
        blames = d.get("blames") or []
        if not isinstance(blames, list) or any(b not in CALLEES[service] for b in blames):
            errs.append(f"blames may only contain services you call: {list(CALLEES[service])}")
        if not d.get("summary"):
            errs.append("summary is required")
    else:
        if not isinstance(d.get("own_fault"), bool):
            errs.append("own_fault must be true or false")
        if not d.get("explanation"):
            errs.append("explanation is required")
    ft = d.get("fault_type")
    if ft is not None and ft not in FAULT_TYPES:
        errs.append(f"fault_type must be one of {list(FAULT_TYPES)} or null")
    elif broken and ft is None:
        errs.append("fault_type is required when your service itself is broken")
    ev = d.get("evidence")
    if ev is not None and (not isinstance(ev, list) or any(not isinstance(e, dict) for e in ev)):
        errs.append("evidence must be a list of objects")
    return errs


# ------------------------------------------------------------------ shared budget

class Budget:
    """Usage of the whole team. Thread-safe."""

    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg
        self.t0 = time.monotonic()
        self.total = UsageMeter(cfg.price())
        self.by_agent: dict[str, UsageMeter] = {}
        self._lock = threading.Lock()

    def add(self, who: str, turn: Turn) -> None:
        with self._lock:
            self.total.add(turn)
            self.by_agent.setdefault(who, UsageMeter(self.total.price)).add(turn)

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def time_left(self, share: float = 1.0) -> float:
        return self.cfg.max_time_s * share - self.elapsed()

    def overspent(self, share: float = 1.0) -> bool:
        m = self.total
        return (m.total_input + m.output > self.cfg.max_total_tokens * share
                or m.cost > self.cfg.max_cost_usd * share)


# ------------------------------------------------------------------ service agent

class ServiceAgent:
    """One conversation about one service: a report, then any number of replies."""

    def __init__(self, provider: Provider, tb: ServiceToolbox, budget: Budget, limits: TeamLimits,
                 repair_rounds: int) -> None:
        self.tb, self.budget, self.limits = tb, budget, limits
        self.service = tb.service
        self.repair_rounds = repair_rounds
        self.trace: list[dict[str, Any]] = []
        self.conv = provider.start(
            mp.service_system(self.service), tb.specs() + [report_spec(self.service), REPLY_SPEC],
            mp.service_first_message(self.service, tb.exp, tb.window, tb.baseline_s, limits.report_turns))

    def report(self) -> dict[str, Any]:
        got, why = self._run("report", self.limits.report_turns)
        return {"service": self.service, **(got if got is not None else {"state": "no_report", "error": why}),
                "measurements": self.tb.measurements()}

    def reply(self, message: str, share: float = SERVICE_SHARE) -> dict[str, Any]:
        self.conv.add_user(message)
        got, why = self._run("reply", self.limits.reply_turns, share)
        return {"service": self.service, **(got if got is not None else {"error": f"no reply: {why}"})}

    def _run(self, finish: str, max_turns: int, share: float = SERVICE_SHARE) -> tuple[dict[str, Any] | None, str]:
        """Model turns until the `finish` message is accepted: (message, "") or (None, reason)."""
        repairs = 0
        rejected = False               # the message came, but has errors to fix
        for turn_no in range(max_turns + FIX_TURNS):
            if turn_no >= max_turns and not rejected:
                break
            left = self.budget.time_left(share)
            if left <= 0:
                return None, "timeout"
            if self.budget.overspent(share):
                return None, "team budget spent"
            try:
                turn = self.conv.step(left)
            except ProviderTimeout:
                return None, "timeout"
            self.budget.add(self.service, turn)
            self.trace.append({"for": finish, "turn": turn_no, "stop": turn.stop,
                               "tools": [c.name for c in turn.tool_calls]})
            if turn.stop == "refusal":
                return None, "model declined the request"
            if not turn.tool_calls:
                self.conv.add_user(f"Use a tool; finish by calling `{finish}`.")
                continue
            accepted: dict[str, Any] | None = None
            results = []
            for c in turn.tool_calls:
                if c.args is None:
                    results.append(ToolResult(c.id, "error: arguments are not valid JSON", True))
                elif c.name == finish and accepted is None:
                    # Late in the run a message with bad evidence is taken without that evidence:
                    # losing the whole message would be worse.
                    can_fix = repairs < self.repair_rounds and turn_no < max_turns - 1
                    msg, err, bad_ev = self._accept(finish, c.args, can_fix)
                    rejected = msg is None
                    repairs += bad_ev
                    accepted = msg
                    results.append(ToolResult(c.id, err or "received", bool(err)))
                elif c.name in ("report", "reply"):
                    results.append(ToolResult(c.id, f"error: now call `{finish}`, once", True))
                elif self.tb.calls >= self.limits.tool_calls_per_agent:
                    results.append(ToolResult(c.id, f"error: tool call budget spent; call `{finish}` now", True))
                else:
                    text, is_err = self.tb.run(c.name, c.args)
                    results.append(ToolResult(c.id, text, is_err))
            last = turn_no >= max_turns - 2 and accepted is None
            self.conv.add_tool_results(results, f"This is your last turn: call `{finish}` now." if last else None)
            if accepted is not None:
                return accepted, ""
        return None, "turn limit"

    def _accept(self, kind: str, d: dict[str, Any], may_repair: bool) -> tuple[dict[str, Any] | None, str, bool]:
        """(message or None, error for the model, was it about evidence)."""
        errs = check_message(kind, self.service, d)
        if errs:
            return None, f"error: fix and call `{kind}` again:\n- " + "\n- ".join(errs), False
        with self.tb.lock:
            good, bad, _ = verify_all(self.tb.t, self.tb.exp, (d.get("evidence") or [])[:MAX_AGENT_EVIDENCE],
                                      self.tb.window)
        if d.get("state") == "healthy":
            good, bad = [], []         # samples of normal operation prove no fault
        why = [f"evidence[{b['index']}]: {b['reason']}" for b in bad]
        kept = []
        for e in good:
            what = e.get("record_id") or e.get("metric")
            offset = (parse_ts(e["timestamp"]) - self.tb.w_from).total_seconds()
            if e["service"] != self.service:
                why.append(f"{what}: not from {self.service}")
            elif offset < self.tb.baseline_s:
                why.append(f"{what} at {e['timestamp']}: this is the baseline, cite a moment of the anomaly")
            else:
                kept.append(e)
        if why and may_repair:
            return None, (f"error: some evidence failed automatic checks. Fix or remove it and call `{kind}` again "
                          "with the full message:\n- " + "\n- ".join(why)), True
        keys = (("state", "fault_type", "confidence", "first_anomaly_s", "blames", "summary") if kind == "report"
                else ("own_fault", "fault_type", "explanation"))
        msg = {k: d[k] for k in keys if d.get(k) is not None}
        msg["evidence"] = [{k: v for k, v in e.items() if v is not None and k != "window"} for e in kept]
        return msg, "", False


# ------------------------------------------------------------------ team

class MultiAgentRCA(RCAAgent):
    """Same interface as RCAAgent: diagnose(incident_id, window) -> contract-1 JSON."""

    def __init__(self, telemetry: Any, config: AgentConfig | None = None, provider: Provider | None = None,
                 limits: TeamLimits | None = None):
        config = config or AgentConfig()
        if provider is None and config.provider == "scripted":
            from .multi_dry import DryTeamProvider
            provider = DryTeamProvider()
        super().__init__(telemetry, config, provider)
        self.limits = limits or TeamLimits()

    def diagnose(self, incident_id: str, window: dict[str, str] | None = None) -> dict[str, Any]:
        budget = Budget(self.cfg)
        if not budget.total.price:
            print(f"warning: no price for model {self.cfg.model!r}; cost_usd will be 0 (set price_per_mtok)")
        base = Toolbox(self.t, incident_id, window)   # window and evidence checks only, no model sees it
        lock = threading.RLock()
        agents = {s: ServiceAgent(self.provider, ServiceToolbox(self.t, incident_id, s, base.window, lock),
                                  budget, self.limits, self.cfg.evidence_repair_rounds) for s in SERVICES}
        messages: list[dict[str, Any]] = []
        details: dict[str, Any] = {"architecture": "multi", "provider": self.cfg.provider, "messages": messages}

        reports = _parallel({s: a.report for s, a in agents.items()})
        for s in SERVICES:
            messages.append({"kind": "report", "from": s, "to": "coordinator", "content": reports[s]})
        exchanges = self._complaints(agents, reports, messages)
        status, answer = self._decide(base, agents, budget, reports, exchanges, messages, details)

        details["trace"] = {**{s: a.trace for s, a in agents.items()}, "coordinator": details.pop("_trace")}
        details["cost_by_agent"] = {w: round(m.cost, 6) for w, m in budget.by_agent.items()}
        details["turns"] = budget.total.turns
        m = budget.total
        details["tokens"] = {"input_uncached": m.input, "cache_write": m.cache_write, "cache_read": m.cache_read,
                             "output": m.output, "reasoning": m.reasoning}
        if answer is not None:
            details["reasoning"] = answer.pop("reasoning", None)
        usage = m.as_usage(budget.elapsed(), sum(a.tb.calls for a in agents.values()), self.cfg.model)
        return build_response(incident_id, status, usage, answer, details)

    def _complaints(self, agents: dict[str, ServiceAgent], reports: dict[str, dict[str, Any]],
                    messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pass every complaint to the blamed service and collect the replies."""
        blamed: dict[str, list[dict[str, Any]]] = {}
        for s in SERVICES:
            for target in dict.fromkeys(reports[s].get("blames") or []):
                blamed.setdefault(target, []).append({"from": s, "summary": reports[s]["summary"]})
                messages.append({"kind": "complaint", "from": s, "to": target, "content": reports[s]["summary"]})
        jobs: dict[str, Callable[[], dict[str, Any]]] = {}
        for target, cs in blamed.items():
            text = mp.complaint_message(cs, self.limits.reply_turns)
            jobs[target] = lambda a=agents[target], t=text: a.reply(t)
        replies = _parallel(jobs)
        out = []
        for target, cs in blamed.items():
            by = [c["from"] for c in cs]
            messages.append({"kind": "reply", "from": target, "to": ", ".join(by), "content": replies[target]})
            out.append({"blamed": target, "by": by, "reply": replies[target]})
        return out

    def _decide(self, base: Toolbox, agents: dict[str, ServiceAgent], budget: Budget,
                reports: dict[str, dict[str, Any]], exchanges: list[dict[str, Any]],
                messages: list[dict[str, Any]], details: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        lim = self.limits
        trace: list[dict[str, Any]] = []
        details["_trace"] = trace
        conv = self.provider.start(mp.COORDINATOR_SYSTEM, [ASK_SPEC, SUBMIT_SPEC], mp.coordinator_first_message(
            base.exp, base.window, [reports[s] for s in SERVICES], exchanges, lim.coordinator_turns, lim.questions))
        asked = repairs = nudges = 0
        for turn_no in range(lim.coordinator_turns):
            left = budget.time_left()
            if left <= 0:
                return "timeout", None
            if budget.overspent():
                details["error"] = "token or cost limit"
                return "budget_exceeded", None
            try:
                turn = conv.step(left)
            except ProviderTimeout as e:
                details["error"] = str(e)
                return "timeout", None
            budget.add("coordinator", turn)
            step: dict[str, Any] = {"turn": turn_no, "stop": turn.stop, "tools": [c.name for c in turn.tool_calls]}
            trace.append(step)
            if budget.time_left() <= 0:
                return "timeout", None
            if budget.overspent():
                details["error"] = "token or cost limit"
                return "budget_exceeded", None
            if turn.stop == "refusal":
                details["error"] = "model declined the request"
                return "parse_error", None
            if not turn.tool_calls:
                if nudges >= 2:
                    details["error"] = "no submit_diagnosis call"
                    return "parse_error", None
                nudges += 1
                conv.add_user(prompts.nudge_submit())
                continue
            answer = None
            results = []
            for c in turn.tool_calls:
                if c.name == "submit_diagnosis":
                    res, accepted, kind = self._submit(c, base, repairs < self.cfg.evidence_repair_rounds, details)
                    step["submit"] = kind
                    repairs += kind == "bad_evidence"
                    answer = accepted if accepted is not None else answer
                    results.append(res)
                elif c.name != "ask_agent":
                    results.append(ToolResult(c.id, "error: only ask_agent and submit_diagnosis exist", True))
                elif not isinstance(c.args, dict) or c.args.get("service") not in SERVICES or not c.args.get("question"):
                    results.append(ToolResult(c.id, f"error: need service (one of {list(SERVICES)}) and question", True))
                elif asked >= lim.questions:
                    results.append(ToolResult(c.id, "error: no questions left; call submit_diagnosis", True))
                else:
                    asked += 1
                    svc, q = c.args["service"], str(c.args["question"])
                    messages.append({"kind": "question", "from": "coordinator", "to": svc, "content": q})
                    rep = agents[svc].reply(mp.question_message(q, lim.reply_turns), share=0.9)
                    messages.append({"kind": "reply", "from": svc, "to": "coordinator", "content": rep})
                    results.append(ToolResult(c.id, json.dumps(rep, ensure_ascii=False)))
            if answer is not None:
                return "ok", answer
            conv.add_tool_results(results, prompts.last_turn_note() if turn_no == lim.coordinator_turns - 2 else None)
        return "budget_exceeded", None


def _parallel(jobs: dict[str, Callable[[], Any]]) -> dict[str, Any]:
    """Run all jobs in threads. An API error in one of them is raised after the
    others finish: the runner records it and does not cache the incident."""
    if not jobs:
        return {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futures = {k: ex.submit(f) for k, f in jobs.items()}
    return {k: f.result() for k, f in futures.items()}


def format_messages(resp: dict[str, Any]) -> str:
    """The team's conversation as readable text."""
    out = []
    for m in resp["details"].get("messages", []):
        c = m["content"]
        if isinstance(c, dict):
            state = c.get("state") or ("own_fault" if c.get("own_fault") else "not my fault")
            text = c.get("summary") or c.get("explanation") or c.get("error") or ""
            c = f"[{state}{', ' + c['fault_type'] if c.get('fault_type') else ''}] {text}"
        out.append(f"{m['from']} -> {m['to']} ({m['kind']}): {c}")
    return "\n".join(out)

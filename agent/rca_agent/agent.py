"""The agent loop: model asks for a tool, we run it on Telemetry, send the
result back, until the model submits a diagnosis or a limit is hit.

No framework: one provider SDK call per step (see providers.py).

Limits (AgentConfig): model turns, tool calls, total tokens, cost, wall time.
- time over            -> status "timeout"
- turns / tokens / cost over -> status "budget_exceeded" (also when the turns run
                         out without an accepted answer)
- tool calls over      -> further calls are refused, the model is told to submit
- refusal or no submit call -> status "parse_error"
The run never raises because of the model; API errors after the SDK's own
retries propagate to the caller (the evaluation runner records them).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from . import prompts
from .contract import SUBMIT_SPEC, build_response, check_submission, normalize
from .providers import Provider, ProviderTimeout, ToolResult, Turn, make_provider
from .tools import TOOL_SPECS, Toolbox
from .verify import verify_all

# USD per 1M tokens (developers.openai.com/api/docs/models/gpt-5.4-mini, checked 2026-12-10).
# OpenAI caches prompts automatically; cached input is billed at cache_read, no write premium.
PRICES: dict[str, dict[str, float]] = {
    "gpt-5.4-mini": {"input": 0.75, "cache_read": 0.075, "output": 4.50},
}


@dataclass
class AgentConfig:
    provider: str = "openai"
    model: str = "gpt-5.4-mini"
    effort: str | None = "low"
    max_tokens: int = 16000            # per model reply
    max_turns: int = 14                # model calls
    max_tool_calls: int = 40
    max_total_tokens: int = 400_000    # input (incl. cached) + output, whole incident
    max_cost_usd: float = 1.0
    max_time_s: float = 300.0
    evidence_repair_rounds: int = 1    # times the model may fix invalid evidence
    price_per_mtok: dict[str, float] | None = None   # overrides PRICES[model]
    provider_kwargs: dict[str, Any] = field(default_factory=dict)

    def price(self) -> dict[str, float]:
        p = dict(self.price_per_mtok or PRICES.get(self.model) or {})
        if "input" in p:
            p.setdefault("cache_write", p["input"])
            p.setdefault("cache_read", 0.1 * p["input"])
        return p


class UsageMeter:
    def __init__(self, price: dict[str, float]) -> None:
        self.price = price
        self.input = self.cache_write = self.cache_read = self.output = self.reasoning = 0
        self.turns = 0
        self.model: str | None = None

    def add(self, t: Turn) -> None:
        self.turns += 1
        self.input += t.input_tokens
        self.cache_write += t.cache_write_tokens
        self.cache_read += t.cache_read_tokens
        self.output += t.output_tokens
        self.reasoning += t.reasoning_tokens
        self.model = t.model or self.model

    @property
    def total_input(self) -> int:
        return self.input + self.cache_write + self.cache_read

    @property
    def cost(self) -> float:
        p = self.price
        return (self.input * p.get("input", 0) + self.cache_write * p.get("cache_write", 0)
                + self.cache_read * p.get("cache_read", 0) + self.output * p.get("output", 0)) / 1e6

    def as_usage(self, latency_s: float, tool_calls: int, model: str) -> dict[str, Any]:
        return {"input_tokens": self.total_input, "output_tokens": self.output,
                "cost_usd": round(self.cost, 6), "latency_s": round(latency_s, 3),
                "tool_calls": tool_calls, "model": self.model or model}


class RCAAgent:
    def __init__(self, telemetry: Any, config: AgentConfig | None = None, provider: Provider | None = None):
        self.t = telemetry
        self.cfg = config or AgentConfig()
        self.provider = provider or make_provider(
            self.cfg.provider, model=self.cfg.model, effort=self.cfg.effort,
            max_tokens=self.cfg.max_tokens, **self.cfg.provider_kwargs)

    def diagnose(self, incident_id: str, window: dict[str, str] | None = None) -> dict[str, Any]:
        cfg = self.cfg
        t0 = time.monotonic()
        tb = Toolbox(self.t, incident_id, window)
        meter = UsageMeter(cfg.price())
        if not meter.price:
            print(f"warning: no price for model {cfg.model!r}; cost_usd will be 0 (set price_per_mtok)")
        trace: list[dict[str, Any]] = []
        details: dict[str, Any] = {"trace": trace, "provider": cfg.provider}
        conv = self.provider.start(prompts.SYSTEM_PROMPT, TOOL_SPECS + [SUBMIT_SPEC],
                                   prompts.first_message(incident_id, tb.window, tb.baseline_s, cfg.max_turns))
        answer: dict[str, Any] | None = None
        status = "budget_exceeded"
        repairs = nudges = 0

        for turn_no in range(cfg.max_turns):
            left = cfg.max_time_s - (time.monotonic() - t0)
            if left <= 0:
                status = "timeout"
                break
            try:
                turn = conv.step(left)
            except ProviderTimeout as e:
                status, details["error"] = "timeout", str(e)
                break
            meter.add(turn)
            step: dict[str, Any] = {"turn": turn_no, "stop": turn.stop,
                                    "tools": [c.name for c in turn.tool_calls]}
            trace.append(step)
            if time.monotonic() - t0 > cfg.max_time_s:
                status = "timeout"
                break
            if meter.total_input + meter.output > cfg.max_total_tokens or meter.cost > cfg.max_cost_usd:
                status, details["error"] = "budget_exceeded", "token or cost limit"
                break
            if turn.stop == "refusal":
                status, details["error"] = "parse_error", "model declined the request"
                break

            if not turn.tool_calls:
                # Plain text: either cut off or the model forgot the tool.
                if nudges >= 2:
                    status, details["error"] = "parse_error", "no submit_diagnosis call"
                    break
                nudges += 1
                conv.add_user("Your reply was cut off. Be brief and call a tool." if turn.stop == "max_tokens"
                              else prompts.nudge_submit())
                continue

            results: list[ToolResult] = []
            for call in turn.tool_calls:
                if call.name == "submit_diagnosis":
                    res, accepted, kind = self._submit(call, tb, repairs < cfg.evidence_repair_rounds, details)
                    step["submit"] = kind
                    if accepted is not None:
                        answer = accepted
                    if kind == "bad_evidence":
                        repairs += 1
                    results.append(res)
                elif tb.calls >= cfg.max_tool_calls:
                    results.append(ToolResult(call.id, "error: tool call budget spent; submit now", True))
                elif call.args is None:
                    results.append(ToolResult(call.id, "error: arguments are not valid JSON", True))
                else:
                    text, err = tb.run(call.name, call.args)
                    results.append(ToolResult(call.id, text, err))
            if answer is not None:
                status = "ok"
                break
            note = prompts.last_turn_note() if turn_no == cfg.max_turns - 2 else None
            conv.add_tool_results(results, note)

        latency = time.monotonic() - t0
        usage = meter.as_usage(latency, tb.calls, cfg.model)
        details["turns"] = meter.turns
        details["tokens"] = {"input_uncached": meter.input, "cache_write": meter.cache_write,
                             "cache_read": meter.cache_read, "output": meter.output,
                             "reasoning": meter.reasoning,   # part of output, billed as output
                             "reasoning_cost_usd": round(meter.reasoning * meter.price.get("output", 0) / 1e6, 6)}
        if answer is not None:
            details["reasoning"] = answer.pop("reasoning", None)
        return build_response(incident_id, status, usage, answer, details)

    def _submit(self, call: Any, tb: Toolbox, may_repair: bool, details: dict[str, Any]
                ) -> tuple[ToolResult, dict[str, Any] | None, str]:
        """(tool result for the model, accepted answer or None, accepted | invalid | bad_evidence)."""
        if call.args is None:
            return (ToolResult(call.id, "error: arguments are not valid JSON; call submit_diagnosis again", True),
                    None, "invalid")
        errs = check_submission(call.args)
        if errs:
            return (ToolResult(call.id, "error: fix and call submit_diagnosis again:\n- " + "\n- ".join(errs),
                               True), None, "invalid")
        ans = normalize(call.args)
        good, bad, notes = verify_all(self.t, tb.exp, ans["evidence"], tb.window)
        if bad and may_repair:
            lines = [f"evidence[{b['index']}]: {b['reason']}" for b in bad]
            return ToolResult(call.id, (
                "error: some evidence failed automatic checks. Fix these items (look the record or sample up "
                "again) or remove them, then call submit_diagnosis again with the full answer:\n- "
                + "\n- ".join(lines)), True), None, "bad_evidence"
        ans["evidence"] = good
        details["evidence_dropped"] = [{"item": b["item"], "reason": b["reason"]} for b in bad]
        details["evidence_notes"] = notes
        return ToolResult(call.id, "accepted"), ans, "accepted"

"""LLM providers behind one small interface, so the agent loop is provider-neutral.

A provider opens a Conversation; the loop calls:
    turn = conv.step(timeout_s)          # one model call
    conv.add_tool_results(results, note) # answer every tool call of that turn
    conv.add_user(text)                  # plain nudge when the model sent no tool call
Each conversation keeps its own provider-native message list.

Providers:
- openai: Responses API with function calling and reasoning (`pip install openai`, OPENAI_API_KEY).
- scripted: no network. Replays fixed turns (tests) or runs a simple heuristic
  investigation (dry runs of the whole pipeline).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any] | None      # None if the arguments were not valid JSON
    raw: str = ""


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: str = "end"                 # end | tool_use | max_tokens | refusal
    input_tokens: int = 0             # uncached input
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0            # includes reasoning_tokens
    reasoning_tokens: int = 0
    model: str | None = None


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


class ProviderTimeout(RuntimeError):
    pass


class Conversation(Protocol):
    def step(self, timeout_s: float) -> Turn: ...
    def add_tool_results(self, results: list[ToolResult], note: str | None = None) -> None: ...
    def add_user(self, text: str) -> None: ...


class Provider(Protocol):
    model: str
    def start(self, system: str, tools: list[dict[str, Any]], user: str) -> Conversation: ...


# ------------------------------------------------------------------ OpenAI

class OpenAIProvider:
    def __init__(self, model: str = "gpt-5.4-mini", effort: str | None = "medium",
                 max_tokens: int = 16000, **_: Any) -> None:
        import openai
        self.openai = openai
        self.client = openai.OpenAI()  # OPENAI_API_KEY
        self.model, self.effort, self.max_tokens = model, effort, max_tokens

    def start(self, system: str, tools: list[dict[str, Any]], user: str) -> "OpenAIConversation":
        return OpenAIConversation(self, system, tools, user)


class OpenAIConversation:
    """Responses API (/v1/responses): gpt-5.4-mini allows function tools with
    reasoning only there, not in Chat Completions. Stateless (store=False): we
    keep the item list ourselves and pass encrypted reasoning back each turn."""

    def __init__(self, p: OpenAIProvider, system: str, tools: list[dict[str, Any]], user: str) -> None:
        self.p = p
        self.instructions = system
        self.tools = [{"type": "function", "name": t["name"], "description": t["description"],
                       "parameters": t["parameters"], "strict": False} for t in tools]
        self.items: list[Any] = [{"role": "user", "content": user}]

    def step(self, timeout_s: float) -> Turn:
        o = self.p.openai
        kw: dict[str, Any] = dict(model=self.p.model, instructions=self.instructions, input=self.items,
                                  tools=self.tools, max_output_tokens=self.p.max_tokens, store=False,
                                  include=["reasoning.encrypted_content"], timeout=max(5.0, timeout_s))
        if self.p.effort:
            kw["reasoning"] = {"effort": self.p.effort}
        try:
            r = self.p.client.responses.create(**kw)
        except o.APITimeoutError as e:
            raise ProviderTimeout(str(e)) from e
        self.items += r.output   # reasoning, messages and function calls, unchanged
        u = r.usage
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
        turn = Turn(input_tokens=(u.input_tokens or 0) - cached, cache_read_tokens=cached,
                    output_tokens=u.output_tokens or 0, model=getattr(r, "model", None) or self.p.model,
                    reasoning_tokens=getattr(getattr(u, "output_tokens_details", None), "reasoning_tokens", 0) or 0)
        texts = []
        for it in r.output:
            if it.type == "message":
                texts += [c.text for c in it.content if getattr(c, "type", "") == "output_text"]
            elif it.type == "function_call":
                try:
                    args = json.loads(it.arguments or "{}")
                    args = args if isinstance(args, dict) else None
                except json.JSONDecodeError:
                    args = None
                turn.tool_calls.append(ToolCall(it.call_id, it.name, args, it.arguments or ""))
        turn.text = "".join(texts)
        reason = getattr(getattr(r, "incomplete_details", None), "reason", None)
        if r.status == "incomplete" and reason == "content_filter":
            turn.stop = "refusal"
        elif r.status == "incomplete":
            turn.stop = "max_tokens"
        else:
            turn.stop = "tool_use" if turn.tool_calls else "end"
        return turn

    def add_tool_results(self, results: list[ToolResult], note: str | None = None) -> None:
        for x in results:
            self.items.append({"type": "function_call_output", "call_id": x.call_id,
                               "output": ("ERROR: " if x.is_error else "") + x.content})
        if note:
            self.items.append({"role": "user", "content": note})

    def add_user(self, text: str) -> None:
        self.items.append({"role": "user", "content": text})


# ------------------------------------------------------------------ scripted (offline)

class ScriptedProvider:
    """No network.

    turns: list of Turn, or callables (conversation_log) -> Turn, replayed in order (tests).
    Without turns it runs `heuristic_policy`: overview -> error logs of the
    suspect -> submit. Only for dry runs of the pipeline; its accuracy means nothing.
    """

    model = "scripted"

    def __init__(self, turns: list[Turn | Callable[[list[Any]], Turn]] | None = None, **_: Any) -> None:
        self.turns = turns

    def start(self, system: str, tools: list[dict[str, Any]], user: str) -> "ScriptedConversation":
        return ScriptedConversation(self.turns, user)


class ScriptedConversation:
    def __init__(self, turns: list[Any] | None, user: str) -> None:
        self.turns = list(turns) if turns is not None else None
        self.log: list[Any] = [("user", user)]   # what the model would have seen
        self.i = 0

    def step(self, timeout_s: float) -> Turn:
        if self.turns is None:
            t = heuristic_policy(self.log, self.i)
        elif self.i < len(self.turns):
            t = self.turns[self.i]
            t = t(self.log) if callable(t) else t
        else:
            t = Turn(text="(script exhausted)")
        self.i += 1
        t.model = t.model or "scripted"
        self.log.append(("assistant", t))
        return t

    def add_tool_results(self, results: list[ToolResult], note: str | None = None) -> None:
        self.log.append(("tool_results", results, note))

    def add_user(self, text: str) -> None:
        self.log.append(("user", text))


def _usage(t: Turn, n_in: int = 3000, n_out: int = 300) -> Turn:
    t.input_tokens, t.output_tokens = n_in, n_out
    return t


def heuristic_policy(log: list[Any], i: int) -> Turn:
    """Offline stand-in for a model: deepest service with own problems wins."""
    if i == 0:
        return _usage(Turn(stop="tool_use", tool_calls=[ToolCall("c0", "service_overview", {})]))
    overview = json.loads(log[2][1][0].content)
    depth = {"gateway": 0, "orders": 1, "inventory": 2, "payments": 2}
    scores: dict[str, float] = {}
    for svc, o in overview["services"].items():
        own = sum(p.get("n", 0) for p in o.get("problems_rest", [])
                  if p.get("error_code") == "internal" or p.get("event") == "db_query")
        down = sum(p.get("n", 0) for p in o.get("problems_rest", []) if p.get("event") == "upstream_call")
        scores[svc] = own + 3 * o.get("up_zero_samples", 0) + depth[svc] * 0.1
        for p in o.get("problems_rest", []):   # a callee that refuses connections is down
            if p.get("outcome") in ("conn_refused", "conn_reset") and p.get("target"):
                scores[p["target"]] = scores.get(p["target"], 0) + p["n"]
        scores[svc] -= 0.01 * down
    ranking = sorted(scores, key=scores.get, reverse=True)
    root = ranking[0]
    if i == 1:
        return _usage(Turn(stop="tool_use", tool_calls=[
            ToolCall("c1", "search_logs", {"service": root, "level": "error", "limit": 3})]))
    lines = json.loads(log[-1][1][0].content).get("lines", []) if log[-1][0] == "tool_results" else []
    o = overview["services"][root]
    kinds = {p.get("outcome") for p in o.get("problems_rest", [])}
    if o.get("up_zero_samples"):
        ft = "crash"
    elif "pool_timeout" in kinds:
        ft = "db_pool_exhaustion"
    elif any(p.get("error_code") == "internal" for p in o.get("problems_rest", [])):
        ft = "error_rate"
    else:
        ft = "high_latency"
    ev = [{"source": "log", "record_id": ln["record_id"], "service": root, "timestamp": ln["ts"],
           "quote": ln.get("error") or ln.get("msg")} for ln in lines[:2]]
    args = {"root_cause_service": root, "service_ranking": ranking, "fault_type": ft, "confidence": 0.5,
            "evidence": ev, "next_check": f"inspect {root}"}
    return _usage(Turn(stop="tool_use", tool_calls=[ToolCall("c2", "submit_diagnosis", args)]))


def make_provider(name: str, **kw: Any) -> Provider:
    if name == "openai":
        return OpenAIProvider(**kw)
    if name in ("scripted", "mock"):
        return ScriptedProvider(**kw)
    raise ValueError(f"unknown provider {name!r}; known: openai, scripted")

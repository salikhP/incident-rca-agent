"""B2: an LLM without tools.

One call per incident. The model gets a compact text summary of the incident
window (per-service metric features, log counts and a few warn/error log lines
with their record_id) and must answer in the contract-1 format. Unlike the
agent, it cannot query telemetry itself: everything it sees is in the prompt.

Provider and model come from config.yaml. Providers:
- "openai": OpenAI Responses API (`pip install openai`, OPENAI_API_KEY); the
  same model and reasoning effort as Fazil's agent (agent/config.yaml).
- "anthropic": Claude through the official SDK (`pip install anthropic`).
  Credentials: `ant auth login`, or the ANTHROPIC_API_KEY environment variable.
- "mock": no network, deterministic answer; for tests and dry runs.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from ..contracts import FAULT_TYPES, SERVICES, Evidence, Incident, MethodResponse, Usage
from .base import Method
from .features import service_features

# ----------------------------------------------------------------- prompt

SYSTEM_PROMPT = f"""You are an SRE diagnosing an incident in a small microservice system.

Call graph: gateway -> orders -> payments, orders -> inventory; orders, payments and
inventory use PostgreSQL. A fault in one service often shows up as errors or latency in
the services that call it, so the service with the loudest symptoms is not always the cause.

Exactly one of these services is the root cause: {", ".join(SERVICES)}.
Fault types: {", ".join(FAULT_TYPES)}.

You only get the summary below; you cannot query anything else. Answer with:
- root_cause_service and a ranking of all four services, most likely first;
- fault_type;
- evidence: up to 5 log lines copied from the summary (record_id, service, timestamp,
  and a quote: an exact, case-sensitive substring of that line's message, copied
  character for character) that support your answer;
- next_check: one concrete thing an engineer should check next."""

FEATURE_HELP = {
    "up_zero_count": "failed scrapes (up=0)",
    "scrape_gap_s": "longest gap without a successful scrape, s",
    "p95_ratio": "peak p95 latency / normal p95",
    "error_ratio": "share of 5xx responses",
    "cpu_max_percent": "max container CPU, %",
    "memory_growth": "max container memory / normal",
    "pool_util_max": "max DB pool used / pool size",
    "pool_wait_rate_max": "max DB pool wait, s per s",
}

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "root_cause_service": {"type": "string", "enum": list(SERVICES)},
        "service_ranking": {"type": "array", "items": {"type": "string", "enum": list(SERVICES)}},
        "fault_type": {"type": "string", "enum": list(FAULT_TYPES)},
        "evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "record_id": {"type": "string"},
                    "service": {"type": "string", "enum": list(SERVICES)},
                    "timestamp": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["record_id", "service", "timestamp", "quote"],
                "additionalProperties": False,
            },
        },
        "next_check": {"type": "string"},
    },
    "required": ["root_cause_service", "service_ranking", "fault_type", "evidence", "next_check"],
    "additionalProperties": False,
}


def build_prompt(incident: Incident, max_log_lines_per_service: int = 5,
                 reference_s: float = 15) -> str:
    """Text the model sees. Built only from Telemetry (no ground truth)."""
    tel, exp, w = incident.telemetry, incident.id, incident.window
    parts = [f"Incident {exp}. Window {w['from']} .. {w['to']} (UTC). "
             f"The first {reference_s:.0f} s of the window are normal operation."]

    parts.append("\nMetric features per service (anomaly part of the window vs normal):")
    for svc in SERVICES:
        f = service_features(tel, exp, svc, w, reference_s)
        vals = "; ".join(f"{FEATURE_HELP[k]} = {v:.3g}" for k, v in f.items() if k in FEATURE_HELP)
        parts.append(f"- {svc}: {vals}")

    parts.append("\nLog lines per service and level in the window:")
    for row in tel.count_logs(exp, t_from=w["from"], t_to=w["to"], group_by=("service", "level")):
        parts.append(f"- {row['service']} {row['level']}: {row['n']}")

    parts.append("\nSample of warn/error log lines (earliest first):")
    for svc in SERVICES:
        lines = []
        for level in ("error", "warn"):
            lines += tel.get_logs(exp, service=svc, level=level, t_from=w["from"], t_to=w["to"],
                                  limit=max_log_lines_per_service)
        lines = sorted(lines, key=lambda r: r["ts"])[:max_log_lines_per_service]
        for r in lines:
            extra = {k: r[k] for k in ("event", "route", "status", "target", "outcome", "error",
                                       "error_code", "latency_ms", "pool_wait_ms") if k in r}
            parts.append(f"[{r['record_id']}] {r['ts']} {svc} {r['level']}: {r.get('msg', '')} "
                         f"{json.dumps(extra, ensure_ascii=False)}")
    return "\n".join(parts)


# ----------------------------------------------------------------- clients

@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    model: str | None = None  # the model that actually answered (a fallback may differ)


class LLMFailure(RuntimeError):
    """The call ended without a usable answer; `status` is a contract status
    (timeout, budget_exceeded). Tokens already spent are kept for cost."""

    def __init__(self, status: str, message: str, input_tokens: int = 0,
                 output_tokens: int = 0) -> None:
        super().__init__(message)
        self.status, self.input_tokens, self.output_tokens = status, input_tokens, output_tokens


class LLMClient(Protocol):
    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion: ...


class AnthropicClient:
    """Claude via the official SDK, JSON answer enforced with structured outputs."""

    def __init__(self, model: str, max_tokens: int = 8000, effort: str | None = "medium",
                 fallbacks: bool = True) -> None:
        try:
            import anthropic
        except ImportError as e:
            raise ImportError("B2 with provider 'anthropic' needs: pip install anthropic") from e
        self.client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or `ant auth login`
        self.model, self.max_tokens, self.effort, self.fallbacks = model, max_tokens, effort, fallbacks

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self.effort:
            output_config["effort"] = self.effort
        kwargs: dict[str, Any] = dict(model=self.model, max_tokens=self.max_tokens, system=system,
                                      messages=[{"role": "user", "content": user}],
                                      output_config=output_config)
        import anthropic
        try:
            if self.fallbacks:
                # If a safety classifier declines, the API retries on a fallback model.
                response = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                response = self.client.messages.create(**kwargs)
        except anthropic.APITimeoutError as e:
            raise LLMFailure("timeout", str(e)) from e
        u = response.usage
        if response.stop_reason == "refusal":
            raise RuntimeError(f"model refused: {getattr(response, 'stop_details', None)}")
        if response.stop_reason == "max_tokens":
            raise LLMFailure("budget_exceeded", "answer cut off by max_tokens",
                             u.input_tokens, u.output_tokens)
        text = next(b.text for b in response.content if b.type == "text")
        return Completion(text, u.input_tokens, u.output_tokens, getattr(response, "model", self.model))


class OpenAIClient:
    """OpenAI via the official SDK and the Responses API (same as Fazil's agent),
    JSON answer enforced with a strict json_schema. Key: OPENAI_API_KEY."""

    def __init__(self, model: str, max_tokens: int = 8000, effort: str | None = "low",
                 fallbacks: bool = False) -> None:
        try:
            import openai
        except ImportError as e:
            raise ImportError("B2 with provider 'openai' needs: pip install openai") from e
        self.openai = openai
        self.client = openai.OpenAI()  # OPENAI_API_KEY
        self.model, self.max_tokens, self.effort = model, max_tokens, effort

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        kw: dict[str, Any] = dict(
            model=self.model, instructions=system, input=[{"role": "user", "content": user}],
            max_output_tokens=self.max_tokens, store=False,
            text={"format": {"type": "json_schema", "name": "rca_answer", "schema": schema,
                             "strict": True}})
        if self.effort:
            kw["reasoning"] = {"effort": self.effort}
        try:
            r = self.client.responses.create(**kw)
        except self.openai.APITimeoutError as e:
            raise LLMFailure("timeout", str(e)) from e
        u = r.usage
        tin, tout = (u.input_tokens or 0) if u else 0, (u.output_tokens or 0) if u else 0
        reason = getattr(getattr(r, "incomplete_details", None), "reason", None)
        if r.status == "incomplete" and reason == "content_filter":
            raise RuntimeError("model refused (content_filter)")
        if r.status == "incomplete":
            raise LLMFailure("budget_exceeded", f"answer cut off: {reason}", tin, tout)
        return Completion(r.output_text or "", tin, tout, getattr(r, "model", None) or self.model)


class MockClient:
    """No network. Blames the service with the most error/warn lines in the prompt
    and cites the first of its lines. Only for tests and dry runs."""

    def __init__(self, input_tokens: int = 1500, output_tokens: int = 300) -> None:
        self.input_tokens, self.output_tokens = input_tokens, output_tokens
        self.last_user_prompt: str | None = None

    def complete(self, system: str, user: str, schema: dict[str, Any]) -> Completion:
        self.last_user_prompt = user
        lines = [ln for ln in user.splitlines() if ln.startswith("[")]
        by_svc: dict[str, list[str]] = {s: [] for s in SERVICES}
        for ln in lines:
            svc = ln.split("] ", 1)[1].split(" ")[1]
            if svc in by_svc:
                by_svc[svc].append(ln)
        ranking = sorted(SERVICES, key=lambda s: len(by_svc[s]), reverse=True)
        evidence = []
        if by_svc[ranking[0]]:
            ln = by_svc[ranking[0]][0]
            rid, rest = ln[1:].split("] ", 1)
            ts, svc = rest.split(" ")[:2]
            evidence.append({"record_id": rid, "service": svc, "timestamp": ts,
                             "quote": rest.split(": ", 1)[1].split(" {")[0][:60]})
        answer = {"root_cause_service": ranking[0], "service_ranking": ranking,
                  "fault_type": "error_rate", "evidence": evidence,
                  "next_check": f"check recent deploys and logs of {ranking[0]}"}
        return Completion(json.dumps(answer), self.input_tokens, self.output_tokens, "mock")


def make_client(provider: str, **kw: Any) -> LLMClient:
    if provider == "anthropic":
        return AnthropicClient(**kw)
    if provider == "openai":
        return OpenAIClient(**kw)
    if provider == "mock":
        return MockClient()
    raise ValueError(f"unknown LLM provider {provider!r}; known: openai, anthropic, mock")


# ----------------------------------------------------------------- method

class LLMBaseline(Method):
    name = "llm"

    def __init__(self, provider: str = "anthropic", model: str = "claude-opus-5-5",
                 effort: str | None = "medium", max_tokens: int = 8000, fallbacks: bool = True,
                 price_per_mtok: dict[str, float] | None = None,
                 max_log_lines_per_service: int = 5, reference_s: float = 15,
                 client: LLMClient | None = None) -> None:
        if client is None:
            kw = {} if provider == "mock" else dict(model=model, max_tokens=max_tokens,
                                                    effort=effort, fallbacks=fallbacks)
            client = make_client(provider, **kw)
        self.client = client
        self.model = model if provider != "mock" else "mock"
        # USD per 1M tokens, from config (prices change; keep them in one place).
        self.price = price_per_mtok or {"input": 0.0, "output": 0.0}
        self.max_log_lines = max_log_lines_per_service
        self.reference_s = reference_s

    def diagnose(self, incident: Incident) -> MethodResponse:
        if incident.telemetry is None or incident.window is None:
            raise ValueError(f"{incident.id}: no telemetry, B2 needs a summary of it")
        prompt = build_prompt(incident, self.max_log_lines, self.reference_s)
        try:
            out = self.client.complete(SYSTEM_PROMPT, prompt, RESPONSE_SCHEMA)
        except LLMFailure as e:
            return self._broken(incident, e.status, str(e),
                                Completion("", e.input_tokens, e.output_tokens), prompt)
        try:
            data = json.loads(out.text)
            root = data["root_cause_service"]
            if root not in SERVICES:
                raise ValueError(f"unknown service {root!r}")
        except (ValueError, KeyError, TypeError) as e:
            return self._broken(incident, "parse_error", f"{type(e).__name__}: {e}", out, prompt)

        ranking = [root] + [s for s in data.get("service_ranking", []) if s != root and s in SERVICES]
        ranking += [s for s in SERVICES if s not in ranking]
        return MethodResponse(
            incident_id=incident.id,
            method=self.name,
            root_cause_service=root,
            service_ranking=ranking,
            fault_type=data.get("fault_type"),
            evidence=[Evidence(source="log", service=e["service"], timestamp=e["timestamp"],
                               record_id=e["record_id"], quote=e.get("quote"))
                      for e in data.get("evidence", [])],
            next_check=data.get("next_check"),
            usage=self._usage(out),
            details={"prompt_chars": len(prompt)},
        )

    def _usage(self, out: Completion) -> Usage:
        cost = (out.input_tokens * self.price.get("input", 0.0)
                + out.output_tokens * self.price.get("output", 0.0)) / 1e6
        return Usage(input_tokens=out.input_tokens, output_tokens=out.output_tokens,
                     cost_usd=round(cost, 6), tool_calls=0, model=out.model or self.model)

    def _broken(self, incident: Incident, status: str, why: str, out: Completion,
                prompt: str) -> MethodResponse:
        """A broken answer: kept and counted as a miss, its cost still counts."""
        return MethodResponse(incident_id=incident.id, method=self.name, root_cause_service=None,
                              fault_type=None, status=status, usage=self._usage(out),
                              details={"error": why, "prompt_chars": len(prompt)})


__all__ = ["LLMBaseline", "LLMFailure", "MockClient", "AnthropicClient", "OpenAIClient", "build_prompt"]

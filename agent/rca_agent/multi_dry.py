"""Offline stand-in for the models of the multi-agent team (profile dry).

Simple heuristics over the same tools and messages. It checks the pipeline;
its accuracy means nothing.
"""
from __future__ import annotations

import json
from typing import Any

from .providers import ScriptedConversation, ToolCall, Turn
from .tools import SERVICES


def role_of(tools: list[dict[str, Any]]) -> str:
    """"coordinator" or the service, judged by the tools of the conversation."""
    for t in tools:
        if t["name"] == "metric_series":
            return t["parameters"]["properties"]["service"]["enum"][0]
    return "coordinator"


class DryTeamProvider:
    model = "scripted"

    def start(self, system: str, tools: list[dict[str, Any]], user: str) -> "DryConversation":
        return DryConversation(role_of(tools), user)


class DryConversation(ScriptedConversation):
    def __init__(self, role: str, user: str) -> None:
        super().__init__([], user)
        self.role = role
        self.overview: dict[str, Any] = {}

    def step(self, timeout_s: float) -> Turn:
        name, args = self._coordinate() if self.role == "coordinator" else self._investigate()
        t = Turn(stop="tool_use", input_tokens=2000, output_tokens=200, model="scripted",
                 tool_calls=[ToolCall(f"c{self.i}", name, args)])
        self.i += 1
        self.log.append(("assistant", t))
        return t

    def _investigate(self) -> tuple[str, dict[str, Any]]:
        if self.i == 0:
            return "service_overview", {}
        if self.i == 1:
            self.overview = json.loads(self.log[-1][1][0].content)["services"][self.role]
            return "search_logs", {"level": "error", "limit": 2}
        o = self.overview
        problems = o.get("problems_rest", [])
        kinds = {p.get("outcome") for p in problems}
        ft = ("crash" if o.get("up_zero_samples") else
              "db_pool_exhaustion" if "pool_timeout" in kinds else
              "error_rate" if any(p.get("error_code") == "internal" for p in problems) else None)
        if self.log[-1][0] == "user":   # a complaint or a question
            return "reply", {"own_fault": ft is not None, "fault_type": ft, "explanation": f"dry run: {ft}"}
        last = self.log[-1][1][0]
        # A rejected report (bad evidence) is sent again without evidence.
        lines = [] if last.is_error else json.loads(last.content).get("lines", [])
        blames = sorted({p["target"] for p in problems if p.get("event") == "upstream_call" and p.get("target")})
        args: dict[str, Any] = {
            "state": "own_fault" if ft else "victim" if blames else "healthy", "fault_type": ft, "confidence": 0.5,
            "summary": f"dry run: own fault {ft}, failing callees {blames}",
            "evidence": [{"source": "log", "service": self.role, "record_id": x["record_id"], "timestamp": x["ts"],
                          "quote": x.get("error") or x["msg"]} for x in lines]}
        if blames:
            args["blames"] = blames
        return "report", args

    def _coordinate(self) -> tuple[str, dict[str, Any]]:
        reports = {r["service"]: r for r in json.loads(self.log[0][1].split("\n", 1)[1])["reports"]}
        depth = {"gateway": 0, "orders": 1, "inventory": 2, "payments": 2}
        score = {s: (reports[s].get("state") == "own_fault") * 10
                 + sum(s in (r.get("blames") or []) for r in reports.values()) + depth[s] * 0.1 for s in SERVICES}
        ranking = sorted(SERVICES, key=lambda s: score[s], reverse=True)
        root = ranking[0]
        return "submit_diagnosis", {
            "root_cause_service": root, "service_ranking": ranking,
            "fault_type": reports[root].get("fault_type") or "high_latency", "confidence": 0.5,
            "evidence": reports[root].get("evidence") or [], "next_check": f"inspect {root}"}

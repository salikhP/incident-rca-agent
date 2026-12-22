"""The AI agent (Fazil, folder agent/) behind the common Method interface.

The agent package lives in ../agent (found automatically, like telemetry/).
Params in config.yaml:
    profile:      profile name from agent/config.yaml (gpt-mini, dry)
    label:        method name in results (default: the method's name); use different labels
                  to compare several models in one run
    agent_dir:    path to the agent folder (default: auto)
    limits:       optional overrides of agent/config.yaml limits
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from ..contracts import Incident, MethodResponse
from .base import Method


def _find_agent_dir(setting: str | None) -> Path:
    here = Path(__file__).resolve()
    candidates = [Path(setting)] if setting else [p / "agent" for p in list(here.parents)[:4]]
    for c in candidates:
        if (c / "rca_agent").is_dir():
            return c.resolve()
    raise FileNotFoundError("agent/rca_agent not found in: " + ", ".join(map(str, candidates)))


class AgentMethod(Method):
    name = "agent"

    def __init__(self, profile: str = "gpt-mini", label: str | None = None, agent_dir: str | None = None,
                 limits: dict[str, Any] | None = None) -> None:
        adir = _find_agent_dir(agent_dir)
        if str(adir) not in sys.path:
            sys.path.insert(0, str(adir))
        cli = importlib.import_module("rca_agent.cli")
        _, self.config = cli.load_config(adir / "config.yaml", profile)
        for k, v in (limits or {}).items():
            setattr(self.config, k, v)
        self.name = label or type(self).name
        self._agents: dict[int, Any] = {}

    def _make_agent(self, telemetry: Any) -> Any:
        from rca_agent import RCAAgent
        return RCAAgent(telemetry, self.config)

    def diagnose(self, incident: Incident) -> MethodResponse:
        if incident.telemetry is None:
            raise ValueError(f"{incident.id}: the agent needs telemetry")
        key = id(incident.telemetry)
        if key not in self._agents:  # one agent (and SDK client) per Telemetry store
            self._agents[key] = self._make_agent(incident.telemetry)
        resp = self._agents[key].diagnose(incident.id, incident.window)
        return MethodResponse.from_dict(resp, method=self.name)


class MultiAgentMethod(AgentMethod):
    """One agent per service plus a coordinator (agent/rca_agent/multi.py). Same params."""

    name = "multi_agent"

    def _make_agent(self, telemetry: Any) -> Any:
        from rca_agent import MultiAgentRCA
        return MultiAgentRCA(telemetry, self.config)

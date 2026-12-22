"""Tools of one service agent: the common Toolbox restricted to its own service.

The restriction is enforced here, not in the prompt: a foreign service, a
foreign record_id or a request followed across services gives an error or
nothing. What a service knows about its neighbours comes only from its own
upstream_call lines and from messages of the other agents.

All service agents share one Telemetry (one DuckDB connection), so every call
goes through a common lock.
"""
from __future__ import annotations

import copy
import threading
from typing import Any

from .tools import TOOL_SPECS, ToolError, Toolbox

# Who calls whom. A service may only blame a service it calls.
CALLEES: dict[str, tuple[str, ...]] = {
    "gateway": ("orders", "inventory"),
    "orders": ("inventory", "payments"),
    "inventory": (),
    "payments": (),
}
USES_DB = ("orders", "inventory", "payments")


class ServiceToolbox(Toolbox):
    def __init__(self, telemetry: Any, incident_id: str, service: str,
                 window: dict[str, str] | None = None, lock: Any = None):
        super().__init__(telemetry, incident_id, window)
        self.service = service
        self.metric_sources = (service, "postgres") if service in USES_DB else (service,)
        self.lock = lock or threading.RLock()

    def run(self, name: str, args: dict[str, Any] | None) -> tuple[str, bool]:
        with self.lock:
            return super().run(name, args)

    def _own(self, service: Any) -> str:
        if service not in (None, "", self.service):
            raise ToolError(f"you only see {self.service}, not {service!r}")
        return self.service

    # ------------------------------------------------------------ tools
    def get_incident_window(self) -> dict[str, Any]:
        out = super().get_incident_window()
        out["metrics"] = {s: m for s, m in out["metrics"].items() if s in self.metric_sources}
        return out

    def service_overview(self) -> dict[str, Any]:
        a, mid, b = self._split()
        out: dict[str, Any] = {"baseline": [a, mid], "rest": [mid, b],
                               "services": {self.service: self._overview_one(self.service, a, mid, b)}}
        if "postgres" in self.metric_sources:
            pg = self._gauge("postgres", "container_cpu_percent", a, mid, b)
            if pg:
                out["postgres_container_cpu_percent"] = pg
        return out

    def count_logs(self, service: str | None = None, **kw: Any) -> list[dict[str, Any]]:
        return super().count_logs(service=self._own(service), **kw)

    def search_logs(self, service: str | None = None, **kw: Any) -> dict[str, Any]:
        return super().search_logs(service=self._own(service), **kw)

    def get_log_record(self, record_id: str) -> dict[str, Any]:
        if not str(record_id).startswith(f"{self.exp}:{self.service}:"):
            raise ToolError(f"you only see records {self.exp}:{self.service}:<n>")
        return super().get_log_record(record_id)

    def metric_series(self, metric: str, service: str | None = None, **kw: Any) -> dict[str, Any]:
        svc = service or self.service
        if svc not in self.metric_sources:
            raise ToolError(f"you only see metrics of {', '.join(self.metric_sources)}, not {svc!r}")
        return super().metric_series(service=svc, metric=metric, **kw)

    def measurements(self) -> dict[str, Any]:
        """Key numbers of the service, baseline vs the rest. Attached to its report by
        code, so the coordinator can check the agent's words against them."""
        with self.lock:
            o = self._overview_one(self.service, *self._split())
        keys = ("http_p95_s", "upstream_p95_s", "db_query_p95_s", "container_cpu_percent",
                "process_resident_memory_bytes", "db_pool_acquired_conns", "db_pool_max_conns",
                "up_zero_samples", "logs_rest")
        return {k: o[k] for k in keys if o.get(k) is not None}

    # ------------------------------------------------------------ schemas
    def specs(self) -> list[dict[str, Any]]:
        """TOOL_SPECS without the choice of a foreign service."""
        out = copy.deepcopy(TOOL_SPECS)
        for s in out:
            p = s["parameters"]
            if s["name"] == "service_overview":
                s["description"] = (
                    f"Start here. Compares the baseline part of the window with the rest for {self.service}: log "
                    "levels, problems (error_code, upstream outcome by target, db outcome), first warn/error time, "
                    "up=0 samples and scrape gaps, p95 of http / db / upstream latency, CPU, memory, DB pool.")
            elif s["name"] in ("count_logs", "search_logs"):
                del p["properties"]["service"]
            elif s["name"] == "metric_series":
                p["properties"]["service"] = {"type": "string", "enum": list(self.metric_sources),
                                              "description": f"default {self.service}"}
                p["required"] = ["metric"]
                s["description"] = s["description"].replace(
                    " service may also be postgres (container metrics only).",
                    " service may also be postgres (container metrics only)." if "postgres" in self.metric_sources
                    else "")
        return out

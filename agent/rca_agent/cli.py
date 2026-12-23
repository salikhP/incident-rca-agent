"""Run the agent on incidents and write one contract-1 JSON per incident.

    python -m rca_agent.cli --profile dry --incident EXP-002
    python -m rca_agent.cli --profile gpt-mini --all --out results/gpt-mini
    python -m rca_agent.cli --profile gpt-mini --multi --incident EXP-002   # team of agents
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from .agent import AgentConfig, RCAAgent
from .multi import MultiAgentRCA, format_messages

HERE = Path(__file__).resolve().parent.parent


def load_config(path: str | Path, profile: str) -> tuple[dict[str, Any], AgentConfig]:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if profile not in cfg["profiles"]:
        raise SystemExit(f"unknown profile {profile!r}; known: {', '.join(cfg['profiles'])}")
    p = dict(cfg["profiles"][profile])
    ac = AgentConfig(provider=p["provider"], model=p["model"], effort=p.get("effort"),
                     price_per_mtok=p.get("price_per_mtok"), **(cfg.get("limits") or {}))
    return cfg, ac


def open_telemetry(telemetry_dir: Path, data_dir: str) -> Any:
    sys.path.insert(0, str(telemetry_dir))
    from rca_telemetry import Telemetry
    return Telemetry(str(telemetry_dir / data_dir))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.yaml"))
    ap.add_argument("--profile", default="dry")
    ap.add_argument("--data", help="override data_dir (e.g. data_real)")
    ap.add_argument("--effort", help="override reasoning effort (none, low, medium, high)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--incident", nargs="+")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--out", help="folder for <incident>.json; default: print")
    ap.add_argument("--multi", action="store_true",
                    help="one agent per service plus a coordinator; prints their messages")
    ap.add_argument("--trace", action="store_true", help="keep details.trace in the output")
    a = ap.parse_args(argv)

    cfg, ac = load_config(a.config, a.profile)
    if a.effort:
        ac.effort = a.effort
    tdir = (Path(a.config).resolve().parent / cfg["telemetry_dir"]).resolve()
    tel = open_telemetry(tdir, a.data or cfg["data_dir"])
    agent = (MultiAgentRCA if a.multi else RCAAgent)(tel, ac)
    ids = tel.list_experiments() if a.all else a.incident
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    total = 0.0
    for exp in ids:
        resp = agent.diagnose(exp)
        if not a.trace:
            resp["details"].pop("trace", None)
        u = resp["usage"]
        total += u["cost_usd"]
        print(f"{exp}: {resp['status']:<15} {str(resp['root_cause_service']):<10} {str(resp['fault_type']):<19} "
              f"ev={len(resp['evidence'])} tools={u['tool_calls']} in={u['input_tokens']} out={u['output_tokens']} "
              f"reasoning={resp['details'].get('tokens', {}).get('reasoning', 0)} "
              f"${u['cost_usd']:.4f} {u['latency_s']:.1f}s", flush=True)
        if a.multi:
            print(format_messages(resp) + "\n")
        if out:
            (out / f"{exp}.json").write_text(json.dumps(resp, indent=2, ensure_ascii=False), encoding="utf-8")
        elif len(ids) == 1:
            print(json.dumps(resp, indent=2, ensure_ascii=False))
    print(f"total cost: ${total:.4f} for {len(ids)} incidents")


if __name__ == "__main__":
    main()

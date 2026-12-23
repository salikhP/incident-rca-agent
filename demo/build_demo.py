"""Build demo/index.html: a replay of saved multi-agent runs. No API key, no server.

    python demo/build_demo.py part5_eval/results/real_20261222T203943678376Z

The page plays back real saved messages of the final evaluation. It does not call a model.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def answer(row: dict[str, Any]) -> dict[str, Any]:
    r = row["response"]
    return {"service": r["root_cause_service"], "fault": r["fault_type"],
            "ok": bool(row["top1_correct"] and row["fault_type_correct"]),
            "cost": r["usage"]["cost_usd"], "seconds": r["latency_ms"] / 1000}


def message(m: dict[str, Any]) -> dict[str, Any]:
    c = m["content"]
    out = {"kind": m["kind"], "from": m["from"], "to": [t.strip() for t in m["to"].split(",")]}
    if isinstance(c, str):
        return {**out, "text": c}
    state = c.get("state") or ("own_fault" if c.get("own_fault") else "not_my_fault")
    return {**out, "state": state, "fault": c.get("fault_type"),
            "text": c.get("summary") or c.get("explanation") or c.get("error") or ""}


def load(run: Path) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    with open(run / "responses.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["method"] in ("agent", "multi_agent"):
                rows.setdefault(r["incident_id"], {})[r["method"]] = r
    out = []
    for exp, by in sorted(rows.items()):
        if "multi_agent" not in by:
            continue
        m = by["multi_agent"]
        checks = m["evidence"]["checks"]
        out.append({
            "id": exp, "split": m["split"],
            "truth": {"service": m["gt_root_cause_service"], "fault": m["gt_fault_type"]},
            "team": answer(m), "single": answer(by["agent"]) if "agent" in by else None,
            "messages": [message(x) for x in m["response"]["details"]["messages"]],
            "evidence": [{"service": e["service"], "id": e.get("record_id") or e.get("metric") or "",
                          "quote": e.get("quote") or "", "valid": bool(c["valid"])}
                         for e, c in zip(m["response"]["evidence"], checks)],
        })
    return out


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    data = load(Path(sys.argv[1]))
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    page = (HERE / "template.html").read_text(encoding="utf-8").replace("__DATA__", blob)
    (HERE / "index.html").write_text(page, encoding="utf-8")
    print(f"{HERE / 'index.html'}: {len(data)} incidents")


if __name__ == "__main__":
    main()

"""Tables (CSV) and charts (PNG) for the Results / Discuss Results slides.

    python -m rca_eval.report results/<run>        # or automatically after each run

Reads only responses.jsonl and metrics.json of a finished run, so the same
code makes the final slides once the real 170 experiments are in. On mock
data every chart carries a "mock data" mark: those numbers check the code and
never go on a slide.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from .contracts import FAULT_TYPES, SPLITS
from .metrics import summarize_by, summarize_by_fault_type

# Color follows the method, whatever else is on the chart (validated categorical
# palette; the lighter slots sit below 3:1 on white, so every bar is labeled).
METHOD_ORDER = ["agent", "multi_agent", "llm", "rules", "baro", "random"]
METHOD_COLORS = {"agent": "#257de0", "multi_agent": "#6a4ce2", "rules": "#f47230", "baro": "#00b894",
                 "llm": "#f2a600", "random": "#ee7fac"}
EXTRA_COLORS = ["#008a17", "#ec4647"]
METHOD_LABELS = {"agent": "Агент", "multi_agent": "Мультиагент", "llm": "B2 LLM", "rules": "B1 правила",
                 "baro": "B3 BARO", "random": "B0 случайный"}
SPLIT_LABELS = {"all": "все", "tuning": "настройка", "single": "одиночные", "cascade": "каскады"}

TEXT, TEXT_2, GRID, EMPTY = "#191919", "#666666", "#e5e5e5", "#efefef"


# --------------------------------------------------------------------- data

def load_run(run_dir: str | Path) -> tuple[list[dict], str]:
    run_dir = Path(run_dir)
    rows = [json.loads(line) for line in (run_dir / "responses.jsonl").read_text().splitlines() if line]
    meta = json.loads((run_dir / "metrics.json").read_text())
    return rows, meta.get("data_mode", "unknown")


def ordered_methods(rows: list[dict]) -> list[str]:
    present = {r["method"] for r in rows}
    return [m for m in METHOD_ORDER if m in present] + sorted(present - set(METHOD_ORDER))


def color_of(method: str, methods: list[str]) -> str:
    if method in METHOD_COLORS:
        return METHOD_COLORS[method]
    extras = [m for m in methods if m not in METHOD_COLORS]
    return EXTRA_COLORS[extras.index(method) % len(EXTRA_COLORS)]


def label_of(method: str) -> str:
    return METHOD_LABELS.get(method, method)


# --------------------------------------------------------------------- tables

OVERALL_COLUMNS = ["method", "split", "n", "n_errors", "top1", "top3", "fault_type_accuracy",
                   "blamed_victim_rate", "evidence_precision", "evidence_recall",
                   "evidence_recall_records", "n_evidence_cited",
                   "latency_p50_ms", "latency_p95_ms", "cost_usd_total", "cost_usd_per_incident",
                   "input_tokens", "output_tokens"]
FAULT_COLUMNS = ["method", "fault_type", "n", "top1", "top3", "fault_type_accuracy"]


def _r(x: float | None) -> float | str:
    return "" if x is None else round(x, 4)


def overall_table(rows: list[dict]) -> list[dict[str, Any]]:
    by = summarize_by(rows)
    out = []
    for m in ordered_methods(rows):
        for split in ["all"] + [s for s in SPLITS if s in by[m]]:
            v = by[m][split]
            sub = [r for r in rows if r["method"] == m and (split == "all" or r["split"] == split)]
            lat = v["latency_ms"] or {}
            out.append({
                "method": m, "split": split, "n": v["n"], "n_errors": v["n_errors"],
                "top1": _r(v["top1"]), "top3": _r(v["top3"]),
                "fault_type_accuracy": _r(v["fault_type_accuracy"]),
                "blamed_victim_rate": _r(sum(r.get("blamed_victim", False) for r in sub) / len(sub)),
                "evidence_precision": _r(v["evidence_precision"]),
                "evidence_recall": _r(v["evidence_recall"]),
                "evidence_recall_records": _r(v["evidence_recall_records"]),
                "n_evidence_cited": v["n_evidence_cited"],
                "latency_p50_ms": _r(lat.get("p50")), "latency_p95_ms": _r(lat.get("p95")),
                "cost_usd_total": _r(v["cost_usd"]["total"]),
                "cost_usd_per_incident": _r(v["cost_usd"]["mean_per_incident"]),
                "input_tokens": v["tokens"]["input_total"], "output_tokens": v["tokens"]["output_total"],
            })
    return out


def fault_type_table(rows: list[dict]) -> list[dict[str, Any]]:
    by = summarize_by_fault_type(rows)
    out = []
    for m in ordered_methods(rows):
        for ft in [f for f in FAULT_TYPES if f in by[m]] + sorted(set(by[m]) - set(FAULT_TYPES)):
            v = by[m][ft]
            out.append({"method": m, "fault_type": ft, "n": v["n"], "top1": _r(v["top1"]),
                        "top3": _r(v["top3"]), "fault_type_accuracy": _r(v["fault_type_accuracy"])})
    return out


def write_csv(path: Path, table: list[dict], columns: list[str]) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(table)
    return path


# --------------------------------------------------------------------- charts

def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10, "text.color": TEXT,
        "axes.edgecolor": GRID, "axes.labelcolor": TEXT_2, "axes.titlesize": 11,
        "axes.titleweight": "bold", "axes.spines.top": False, "axes.spines.right": False,
        "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.grid": True, "axes.grid.axis": "y",
        "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
        "figure.facecolor": "white", "axes.facecolor": "white", "hatch.linewidth": 1.0,
    })
    return plt


def _finish(fig, path: Path, title: str, mode: str) -> Path:
    fig.suptitle(title, x=0.01, ha="left", fontsize=13, fontweight="bold", color=TEXT)
    if mode != "real":
        fig.text(0.99, 0.985, "МОК-ДАННЫЕ: только проверка кода, не для слайдов",
                 ha="right", va="top", fontsize=9, color="#c0392b")
    fig.savefig(path, dpi=200, bbox_inches="tight")
    import matplotlib.pyplot as plt
    plt.close(fig)
    return path


def _bar_labels(ax, bars, values, fmt="{:.0%}"):
    for b, v in zip(bars, values):
        if v is None:
            continue
        ax.annotate(fmt.format(v), (b.get_x() + b.get_width() / 2, b.get_height()),
                    xytext=(0, 3), textcoords="offset points", ha="center", va="bottom",
                    fontsize=8, color=TEXT)


def chart_top1_top3(rows: list[dict], path: Path, mode: str) -> Path:
    """Top-1 (solid) and top-3 (hatched) per method, one panel per split; cascade is the key number."""
    plt = _plt()
    from matplotlib.patches import Patch
    by = summarize_by(rows)
    methods = ordered_methods(rows)
    splits = ["all"] + [s for s in SPLITS if any(s in by[m] for m in methods)]
    fig, axes = plt.subplots(1, len(splits), figsize=(3.2 * len(splits) + 1, 3.8), sharey=True, squeeze=False)
    for ax, split in zip(axes[0], splits):
        x = range(len(methods))
        for i, m in enumerate(methods):
            v = by[m].get(split)
            if not v:
                continue
            c = color_of(m, methods)
            b1 = ax.bar(i - 0.19, v["top1"], 0.36, color=c, edgecolor="white", linewidth=1)
            b3 = ax.bar(i + 0.19, v["top3"], 0.36, color="white", edgecolor=c, hatch="////", linewidth=1.2)
            _bar_labels(ax, b1, [v["top1"]])
            _bar_labels(ax, b3, [v["top3"]])
        n = max((by[m][split]["n"] for m in methods if split in by[m]), default=0)
        ax.set_title(f"{SPLIT_LABELS.get(split, split)} (n={n})", loc="left")
        ax.set_xticks(list(x), [label_of(m) for m in methods], rotation=30, ha="right")
        ax.set_ylim(0, 1.12)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"{y:.0%}"))
    axes[0][0].set_ylabel("доля верных ответов")
    fig.legend(handles=[Patch(facecolor=TEXT_2, label="top-1"),
                        Patch(facecolor="white", edgecolor=TEXT_2, hatch="////", label="top-3")],
               loc="upper right", bbox_to_anchor=(0.99, 0.93), frameon=False, ncol=2)
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    return _finish(fig, path, "Сервис-виновник: top-1 и top-3 по методам", mode)


def chart_fault_type(rows: list[dict], path: Path, mode: str) -> Path:
    """Heatmaps method x true fault type: right service (top-1) and right fault type."""
    plt = _plt()
    from matplotlib.colors import LinearSegmentedColormap
    by = summarize_by_fault_type(rows)
    methods = ordered_methods(rows)
    fts = [f for f in FAULT_TYPES if any(f in by[m] for m in methods)]
    cmap = LinearSegmentedColormap.from_list("blue", ["#cce3fd", "#6aabf1", "#2370cd", "#0e3d7e"])
    fig, axes = plt.subplots(2, 1, figsize=(1.15 * len(fts) + 2.5, 1.1 * len(methods) + 3.2))
    for ax, key, title in ((axes[0], "top1", "верный сервис (top-1)"),
                           (axes[1], "fault_type_accuracy", "верный тип сбоя")):
        ax.grid(False)
        for spine in ax.spines.values():
            spine.set_visible(False)
        for i, m in enumerate(methods):
            for j, ft in enumerate(fts):
                v = by[m].get(ft, {}).get(key)
                face = EMPTY if v is None else cmap(v)
                ax.add_patch(plt.Rectangle((j, i), 0.96, 0.92, facecolor=face, edgecolor="white"))
                txt = "—" if v is None else f"{v:.0%}"
                dark = v is not None and v > 0.55
                ax.text(j + 0.48, i + 0.46, txt, ha="center", va="center", fontsize=8,
                        color="white" if dark else TEXT)
        ax.set_xlim(0, len(fts))
        ax.set_ylim(len(methods), 0)
        ax.set_xticks([j + 0.48 for j in range(len(fts))], fts if ax is axes[1] else [],
                      rotation=35, ha="right")
        ax.set_yticks([i + 0.46 for i in range(len(methods))], [label_of(m) for m in methods])
        ax.tick_params(length=0)
        ax.set_title(title, loc="left")
    fig.text(0.01, 0.01, "— = метод не определяет тип сбоя (BARO) или нет инцидентов этого типа",
             fontsize=8, color=TEXT_2)
    fig.tight_layout(rect=(0, 0.04, 1, 0.9))
    return _finish(fig, path, "Точность по типу сбоя", mode)


def chart_evidence(rows: list[dict], path: Path, mode: str) -> Path:
    """Evidence precision (solid) and recall (hatched) per method."""
    plt = _plt()
    from matplotlib.patches import Patch
    by = summarize_by(rows)
    methods = ordered_methods(rows)
    fig, ax = plt.subplots(figsize=(max(8, 1.3 * len(methods) + 2), 3.6))
    any_data = False
    for i, m in enumerate(methods):
        v = by[m]["all"]
        c = color_of(m, methods)
        for dx, key, kw in ((-0.19, "evidence_precision", dict(color=c, edgecolor="white")),
                            (0.19, "evidence_recall", dict(color="white", edgecolor=c, hatch="////"))):
            val = v[key]
            if val is None:
                ax.text(i + dx, 0.01, "—", ha="center", va="bottom", fontsize=9, color=TEXT_2)
                continue
            any_data = True
            b = ax.bar(i + dx, val, 0.36, linewidth=1.2, **kw)
            _bar_labels(ax, b, [val])
    ax.set_xticks(range(len(methods)), [label_of(m) for m in methods], rotation=30, ha="right")
    ax.set_xlim(-0.6, len(methods) - 0.4)
    ax.set_ylim(0, 1.12)
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"{y:.0%}"))
    # Above the axes: inside them it covers the labels of tall bars.
    fig.legend(handles=[Patch(facecolor=TEXT_2, label="precision"),
                        Patch(facecolor="white", edgecolor=TEXT_2, hatch="////",
                              label="recall (доля инцидентов с попаданием в эталон)")],
               loc="upper right", bbox_to_anchor=(0.99, 0.93), frameon=False, ncol=2)
    if not any_data:
        ax.text(0.5, 0.55, "Пока ни один метод не цитирует доказательства.\n"
                "Recall появится, когда в ground truth разметят эталонные доказательства.\n"
                "— = нет данных",
                transform=ax.transAxes, ha="center", va="center", fontsize=9, color=TEXT_2)
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    return _finish(fig, path, "Точность доказательств (evidence)", mode)


def chart_cost_latency(rows: list[dict], path: Path, mode: str) -> Path:
    """Two separate panels (no second y-axis): time and cost of one diagnosis."""
    plt = _plt()
    by = summarize_by(rows)
    methods = ordered_methods(rows)
    fig, axes = plt.subplots(1, 2, figsize=(max(9, 2.6 * len(methods) + 2), 3.6))
    panels = (
        (axes[0], "время на инцидент, медиана, мс",
         [(by[m]["all"]["latency_ms"] or {}).get("p50") for m in methods], "{:.3g}"),
        (axes[1], "стоимость на инцидент, USD",
         [by[m]["all"]["cost_usd"]["mean_per_incident"] for m in methods], "${:.4f}"),
    )
    for ax, title, vals, fmt in panels:
        bars = ax.bar(range(len(methods)), [v or 0 for v in vals], 0.55,
                      color=[color_of(m, methods) for m in methods], edgecolor="white")
        _bar_labels(ax, bars, vals, fmt)
        ax.set_xticks(range(len(methods)), [label_of(m) for m in methods], rotation=30, ha="right")
        ax.set_title(title, loc="left")
        top = max([v or 0 for v in vals] + [0])
        ax.set_ylim(0, top * 1.18 if top > 0 else 1)
        if top == 0:
            ax.set_yticks([0])
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    return _finish(fig, path, "Время и стоимость диагноза", mode)


# --------------------------------------------------------------------- entry

def make_report(run_dir: str | Path) -> Path:
    run_dir = Path(run_dir)
    rows, mode = load_run(run_dir)
    out = run_dir / "report"
    out.mkdir(exist_ok=True)
    write_csv(out / "table_overall.csv", overall_table(rows), OVERALL_COLUMNS)
    write_csv(out / "table_by_fault_type.csv", fault_type_table(rows), FAULT_COLUMNS)
    chart_top1_top3(rows, out / "top1_top3.png", mode)
    chart_fault_type(rows, out / "accuracy_by_fault_type.png", mode)
    chart_evidence(rows, out / "evidence.png", mode)
    chart_cost_latency(rows, out / "cost_latency.png", mode)
    return out


def main(argv: list[str] | None = None) -> Path:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run_dir", help="results/<mode>_<time> folder of a finished run")
    out = make_report(p.parse_args(argv).run_dir)
    print(out)
    return out


if __name__ == "__main__":
    main()

"""03_routing.py — Thesis plots for routing precision/recall and plan structure.

Generates two figures:
  1. Grouped bar chart: routing precision & recall per category, baseline vs full.
  2. Bar chart: average plan steps + parallel ratio per category (full only).

Usage:
    python eval/scripts_for_thesis_plots/03_routing.py
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import mlflow
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from collections import defaultdict
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

MLFLOW_DB = "sqlite:///mlflow.db"
EXPERIMENT = "graphxmaf-eval"
OUTPUT_DIR = Path(__file__).parent / "output" / "3_routing"

VERSIONS = {
    "baseline-full3":   "Baseline",
    "v5-dedup-prompts": "Full",
}

CATEGORY_MERGE = {"graph-extra": "graph"}

CATEGORY_ORDER = [
    "graph", "salesforce", "smartsales", "cross-system",
    "entity-centric1", "entity-centric2", "implicit-cross-system", "onedrive-rag",
]

CATEGORY_LABELS = {
    "graph":                 "Graph",
    "salesforce":            "Salesforce",
    "smartsales":            "SmartSales",
    "onedrive-rag":          "OneDrive RAG",
    "cross-system":          "Cross-system",
    "implicit-cross-system": "Impl. cross-sys.",
    "entity-centric1":       "Entity-centric 1",
    "entity-centric2":       "Entity-centric 2",
}

# tc00_smartsales_simple duplicates to exclude
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

COLORS = ["#4477AA", "#EE6677"]

# ── Data loading ──────────────────────────────────────────────────────────────

def _load_children():
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    if exp is None:
        raise RuntimeError(f"Experiment '{EXPERIMENT}' not found in {MLFLOW_DB}")
    runs = client.search_runs(exp.experiment_id, max_results=5000)
    return [r for r in runs if "mlflow.parentRunId" in r.data.tags and r.info.run_id not in _SKIP_RUN_IDS]


def load_routing_data(children) -> dict[str, dict[str, dict[str, list[float]]]]:
    """Return {version: {category: {metric_name: [values]}}}."""
    data = {}
    for vtag in VERSIONS:
        by_cat: dict[str, dict[str, list[float]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for r in children:
            if r.data.tags.get("version") != vtag:
                continue
            score = r.data.metrics.get("llm_score", 0)
            if score <= 0:
                continue
            cat = r.data.tags.get("category", "unknown")
            cat = CATEGORY_MERGE.get(cat, cat)
            for metric in ["routing_precision", "routing_recall",
                           "plan_steps", "parallel_ratio"]:
                val = r.data.metrics.get(metric)
                if val is not None:
                    by_cat[cat][metric].append(val)
        data[vtag] = dict(by_cat)
    return data


# ── Style ─────────────────────────────────────────────────────────────────────

def _setup_style():
    plt.rcParams.update({
        "font.family": "serif",
        "font.size": 10,
        "axes.titlesize": 12,
        "axes.labelsize": 11,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "legend.fontsize": 9,
        "figure.dpi": 150,
        "savefig.dpi": 300,
        "savefig.bbox": "tight",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.3,
        "grid.linestyle": "--",
    })


# ── Figure 1: precision & recall per category ────────────────────────────────

def plot_precision_recall(data: dict, output: Path):
    vtags = list(VERSIONS.keys())
    cats = [c for c in CATEGORY_ORDER if any(c in data[v] for v in vtags)]
    n_cats = len(cats)

    fig, axes = plt.subplots(1, 2, figsize=(14, 5), sharey=True)

    for ax, metric, title in zip(
        axes,
        ["routing_precision", "routing_recall"],
        ["Routing precision", "Routing recall"],
    ):
        n_vers = len(vtags)
        bar_w = 0.35
        x = np.arange(n_cats)

        for i, vtag in enumerate(vtags):
            means = []
            for cat in cats:
                vals = data[vtag].get(cat, {}).get(metric, [])
                means.append(np.mean(vals) if vals else 0)
            offset = (i - (n_vers - 1) / 2) * bar_w
            bars = ax.bar(
                x + offset, means, bar_w,
                label=VERSIONS[vtag], color=COLORS[i],
                edgecolor="white", linewidth=0.5, zorder=3,
            )
            for bar, m in zip(bars, means):
                if m > 0:
                    ax.text(
                        bar.get_x() + bar.get_width() / 2,
                        bar.get_height() + 0.01,
                        f"{m:.2f}", ha="center", va="bottom", fontsize=7,
                    )

        ax.set_xticks(x)
        ax.set_xticklabels(
            [CATEGORY_LABELS.get(c, c) for c in cats], rotation=35, ha="right"
        )
        ax.set_ylim(0, 1.15)
        ax.yaxis.set_major_locator(mticker.MultipleLocator(0.2))
        ax.set_title(title)
        ax.legend(loc="lower left", framealpha=0.9)

    axes[0].set_ylabel("Score (0–1)")

    fig.tight_layout()
    fig.savefig(output / "routing_precision_recall.png")
    plt.close(fig)


# ── Figure 2: plan steps + parallel ratio (full only) ────────────────────────

def plot_plan_structure(data: dict, output: Path):
    full_tag = "v5-dedup-prompts"
    full_data = data[full_tag]
    cats = [c for c in CATEGORY_ORDER if c in full_data]
    n_cats = len(cats)
    x = np.arange(n_cats)

    steps_means = []
    par_means = []
    for cat in cats:
        s = full_data[cat].get("plan_steps", [])
        p = full_data[cat].get("parallel_ratio", [])
        steps_means.append(np.mean(s) if s else 0)
        par_means.append(np.mean(p) if p else 0)

    fig, ax1 = plt.subplots(figsize=(11, 5))

    bar_w = 0.35
    bars1 = ax1.bar(
        x - bar_w / 2, steps_means, bar_w,
        label="Gem. planstappen", color="#4477AA",
        edgecolor="white", linewidth=0.5, zorder=3,
    )
    for bar, m in zip(bars1, steps_means):
        if m > 0:
            ax1.text(
                bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.05,
                f"{m:.1f}", ha="center", va="bottom", fontsize=8,
            )

    ax1.set_ylabel("Gemiddeld aantal planstappen")
    ax1.set_ylim(0, max(steps_means) + 0.8)
    ax1.yaxis.set_major_locator(mticker.MultipleLocator(1))

    ax2 = ax1.twinx()
    bars2 = ax2.bar(
        x + bar_w / 2, par_means, bar_w,
        label="Parallel ratio", color="#EE6677",
        edgecolor="white", linewidth=0.5, zorder=3,
    )
    for bar, m in zip(bars2, par_means):
        if m > 0:
            ax2.text(
                bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.01,
                f"{m:.2f}", ha="center", va="bottom", fontsize=8,
            )

    ax2.set_ylabel("Parallel ratio (0–1)")
    ax2.set_ylim(0, 1.15)

    ax1.set_xticks(x)
    ax1.set_xticklabels(
        [CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right"
    )
    ax1.set_title("Planstructuur per categorie (full-versie)")

    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left", framealpha=0.9)

    fig.tight_layout()
    fig.savefig(output / "plan_structure.png")
    plt.close(fig)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading MLflow data...")
    children = _load_children()
    data = load_routing_data(children)

    for vtag, label in VERSIONS.items():
        total = sum(len(v.get("routing_precision", []))
                    for v in data[vtag].values())
        print(f"  {label}: {total} runs with routing data")

    print("\nGenerating plots...")
    plot_precision_recall(data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'routing_precision_recall.png'}")
    plot_plan_structure(data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'plan_structure.png'}")


if __name__ == "__main__":
    main()

"""01_general_scores.py — Thesis plot: per-category grouped bar chart.

Generates a grouped bar chart showing average LLM score per category,
grouped by system version, with 95% confidence intervals.

Reads child runs from the local MLflow tracking DB (sqlite:///mlflow.db).

Usage:
    python eval/scripts_for_thesis_plots/01_general_scores.py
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
OUTPUT_DIR = Path(__file__).parent / "output" / "1_category"

# Versions to compare (dict: mlflow_tag → display label)
VERSIONS = {
    "baseline-full3":    "Baseline",
    "v5-dedup-prompts": "Final Multi-agent architecture",
    # "pls-work":          "Multi-agent (final)",
    # "v2-no-agents1":     "Zonder sub-agents",
}

# Categories to merge (source → target)
CATEGORY_MERGE = {"graph-extra": "graph"}

# Category display order and labels
CATEGORY_ORDER = [
    "graph",
    "salesforce",
    "smartsales",
    "cross-system",
    "entity-centric1",
    "entity-centric2",
    "implicit-cross-system",
    "onedrive-rag",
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

# tc00_smartsales_simple duplicates to exclude (score=1, score=5; keep score=4)
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

# Colours (colourblind-friendly palette)
COLORS = ["#4477AA", "#EE6677", "#228833", "#CCBB44"]

# ── Data loading ──────────────────────────────────────────────────────────────

def load_scores() -> dict[str, dict[str, list[float]]]:
    """Return {version_tag: {category: [llm_scores]}}."""
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    if exp is None:
        raise RuntimeError(f"Experiment '{EXPERIMENT}' not found in {MLFLOW_DB}")

    runs = client.search_runs(exp.experiment_id, max_results=5000)
    children = [r for r in runs if "mlflow.parentRunId" in r.data.tags]

    children = [r for r in children if r.info.run_id not in _SKIP_RUN_IDS]

    data: dict[str, dict[str, list[float]]] = {}
    for vtag in VERSIONS:
        cats: dict[str, list[float]] = defaultdict(list)
        for r in children:
            if r.data.tags.get("version") != vtag:
                continue
            score = r.data.metrics.get("llm_score", 0)
            if score <= 0:
                continue
            cat = r.data.tags.get("category", "unknown")
            cat = CATEGORY_MERGE.get(cat, cat)  # merge e.g. graph-extra → graph
            cats[cat].append(score)
        data[vtag] = dict(cats)
    return data


# ── Plot helpers ──────────────────────────────────────────────────────────────

def _ci95(scores: list[float]) -> float:
    """95% confidence interval half-width."""
    if len(scores) < 2:
        return 0.0
    return 1.96 * np.std(scores, ddof=1) / np.sqrt(len(scores))


def _setup_style():
    """Academic-friendly matplotlib defaults."""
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


# ── Figure 1: per-category grouped bar chart ──────────────────────────────────

def plot_scores_per_category(data: dict, output: Path):
    fig, ax = plt.subplots(figsize=(12, 5))

    vtags = list(VERSIONS.keys())
    cats = [c for c in CATEGORY_ORDER if any(c in data[v] for v in vtags)]
    n_cats = len(cats)
    n_vers = len(vtags)
    bar_w = 0.8 / n_vers
    x = np.arange(n_cats)

    for i, vtag in enumerate(vtags):
        means = []
        cis = []
        for cat in cats:
            scores = data[vtag].get(cat, [])
            means.append(np.mean(scores) if scores else 0)
            cis.append(_ci95(scores))
        offset = (i - (n_vers - 1) / 2) * bar_w
        bars = ax.bar(
            x + offset, means, bar_w,
            yerr=cis, capsize=3,
            label=VERSIONS[vtag], color=COLORS[i], edgecolor="white",
            linewidth=0.5, zorder=3,
        )
        # Value labels on top of bars
        for bar, m in zip(bars, means):
            if m > 0:
                ax.text(
                    bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.08,
                    f"{m:.2f}", ha="center", va="bottom", fontsize=7,
                )

    ax.set_xticks(x)
    ax.set_xticklabels([CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right")
    ax.set_ylabel("Gemiddelde LLM-score (1–5)")
    ax.set_ylim(0, 5.5)
    ax.yaxis.set_major_locator(mticker.MultipleLocator(1))
    ax.yaxis.set_minor_locator(mticker.MultipleLocator(0.5))
    ax.set_title("Antwoordkwaliteit per categorie en systeemversie")
    ax.legend(loc="upper right", framealpha=0.9)

    fig.tight_layout()
    # fig.savefig(output / "scores_per_category.pdf")
    fig.savefig(output / "scores_per_category.png")
    plt.close(fig)
    # print(f"  Saved: {output / 'scores_per_category.pdf'}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading MLflow data...")
    data = load_scores()

    for vtag, label in VERSIONS.items():
        total = sum(len(s) for s in data[vtag].values())
        print(f"  {label}: {total} scored runs across {len(data[vtag])} categories")

    print("\nGenerating plot...")
    plot_scores_per_category(data, OUTPUT_DIR)
    print(f"Saved: {OUTPUT_DIR / 'scores_per_category.png'}")


if __name__ == "__main__":
    main()

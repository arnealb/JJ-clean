"""12_boxplots_full.py — Boxplots for latency and token usage (full-versie).

Generates two figures showing the distribution per category:
  1. latency_boxplot.png  — end-to-end latency
  2. tokens_boxplot.png   — total token usage

Reads from MLflow DB (same approach as other scripts), skipping known duplicate run IDs.

Usage:
    python eval/scripts_for_thesis_plots/12_boxplots_full.py
"""

import pandas as pd
import matplotlib.pyplot as plt
import numpy as np
from pathlib import Path
from collections import defaultdict

OUTPUT_DIR = Path("eval/scripts_for_thesis_plots/output/12_boxplots_full")
MLFLOW_DB = "sqlite:///mlflow.db"
EXPERIMENT = "graphxmaf-eval"
FULL_VERSION = "v5-dedup-prompts"
CATEGORY_MERGE = {"graph-extra": "graph"}
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

CATEGORY_ORDER = [
    "graph", "salesforce", "smartsales", "cross-system",
    "entity-centric1", "entity-centric2", "implicit-cross-system", "onedrive-rag",
]

CATEGORY_LABELS = {
    "graph": "Graph",
    "salesforce": "Salesforce",
    "smartsales": "SmartSales",
    "onedrive-rag": "OneDrive RAG",
    "cross-system": "Cross-system",
    "implicit-cross-system": "Impl. cross-sys.",
    "entity-centric1": "Entity-centric 1",
    "entity-centric2": "Entity-centric 2",
}

# Single-agent (blue) vs multi-agent (pink) colouring
SINGLE_AGENT_CATS = {"graph", "salesforce", "smartsales", "onedrive-rag"}
COLOR_SINGLE = "#4477AA"
COLOR_MULTI = "#EE6677"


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


def load_full():
    """Load v5-dedup-prompts runs from MLflow, skipping known duplicates."""
    import mlflow
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    runs = client.search_runs(exp.experiment_id, max_results=5000)
    children = [r for r in runs
                if "mlflow.parentRunId" in r.data.tags
                and r.info.run_id not in _SKIP_RUN_IDS]

    rows = []
    for r in children:
        if r.data.tags.get("version") != FULL_VERSION:
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue
        cat = r.data.tags.get("category", "unknown")
        cat = CATEGORY_MERGE.get(cat, cat)
        rows.append({
            "category": cat,
            "latency_s": r.data.metrics.get("latency_s"),
            "total_tokens": r.data.metrics.get("total_tokens"),
        })
    return pd.DataFrame(rows)


def _make_boxplot(df, metric, ylabel, title, filename, fmt_func=None):
    """Generic boxplot per category."""
    cats = [c for c in CATEGORY_ORDER if c in df["category"].unique()]
    data_lists = []
    colors = []
    labels = []
    for cat in cats:
        vals = df[df["category"] == cat][metric].dropna().values
        data_lists.append(vals)
        colors.append(COLOR_SINGLE if cat in SINGLE_AGENT_CATS else COLOR_MULTI)
        labels.append(CATEGORY_LABELS.get(cat, cat))

    fig, ax = plt.subplots(figsize=(12, 5.5))

    bp = ax.boxplot(
        data_lists,
        patch_artist=True,
        widths=0.5,
        showfliers=True,
        flierprops=dict(marker="o", markersize=6, markerfacecolor="#CC6677",
                        markeredgecolor="#CC6677", alpha=0.7),
        medianprops=dict(color="black", linewidth=1.5),
        whiskerprops=dict(color="#555555"),
        capprops=dict(color="#555555"),
    )

    for patch, color in zip(bp["boxes"], colors):
        patch.set_facecolor(color)
        patch.set_alpha(0.6)
        patch.set_edgecolor("#333333")

    # Annotate outliers with their value
    for i, (vals, cat) in enumerate(zip(data_lists, cats)):
        if len(vals) < 4:
            continue
        q1, q3 = np.percentile(vals, [25, 75])
        iqr = q3 - q1
        upper_fence = q3 + 1.5 * iqr
        outliers = vals[vals > upper_fence]
        for ov in outliers:
            if fmt_func:
                label = fmt_func(ov)
            else:
                label = f"{ov:.0f}"
            ax.annotate(
                label,
                xy=(i + 1, ov),
                xytext=(8, 0),
                textcoords="offset points",
                fontsize=7,
                color="#666666",
            )

    # Annotate median + mean
    for i, vals in enumerate(data_lists):
        med = np.median(vals)
        mean = np.mean(vals)
        # Small text below the box with n=
        ax.text(i + 1, ax.get_ylim()[0], f"n={len(vals)}",
                ha="center", va="top", fontsize=7, color="#888888")

    ax.set_xticklabels(labels, rotation=30, ha="right")
    ax.set_ylabel(ylabel)
    ax.set_title(title)

    # Legend for single vs multi
    from matplotlib.patches import Patch
    legend_elements = [
        Patch(facecolor=COLOR_SINGLE, alpha=0.6, edgecolor="#333", label="Single-agent"),
        Patch(facecolor=COLOR_MULTI, alpha=0.6, edgecolor="#333", label="Multi-agent"),
    ]
    ax.legend(handles=legend_elements, loc="upper left", framealpha=0.9)

    fig.tight_layout()
    fig.savefig(OUTPUT_DIR / filename)
    print(f"  Saved: {OUTPUT_DIR / filename}")
    plt.close(fig)


def print_summary(df, metric, label):
    """Print summary stats per category."""
    cats = [c for c in CATEGORY_ORDER if c in df["category"].unique()]
    print(f"\n  {'Category':25s} | {'n':>3s} | {'Mean':>10s} | {'Median':>10s} | {'Std':>10s} | {'Min':>10s} | {'Max':>10s}")
    print("  " + "-" * 85)
    for cat in cats:
        vals = df[df["category"] == cat][metric].dropna()
        print(f"  {cat:25s} | {len(vals):3d} | {vals.mean():10.1f} | {vals.median():10.1f} | {vals.std():10.1f} | {vals.min():10.1f} | {vals.max():10.1f}")


if __name__ == "__main__":
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    _setup_style()

    print("Loading full-versie data...")
    full = load_full()
    print(f"  {len(full)} queries")

    print("\n--- Latency ---")
    print_summary(full, "latency_s", "latency")
    _make_boxplot(
        full,
        metric="latency_s",
        ylabel="End-to-end latency (s)",
        title="Latencyverdeling per categorie (full-versie)",
        filename="latency_boxplot.png",
        fmt_func=lambda v: f"{v:.0f}s",
    )

    print("\n--- Tokens ---")
    print_summary(full, "total_tokens", "tokens")
    _make_boxplot(
        full,
        metric="total_tokens",
        ylabel="Totaal tokenverbruik per query",
        title="Tokenverdeling per categorie (full-versie)",
        filename="tokens_boxplot.png",
        fmt_func=lambda v: f"{v/1000:.0f}k",
    )

    print("\nDone.")

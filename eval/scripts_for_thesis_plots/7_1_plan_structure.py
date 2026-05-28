"""7.1_plan_structure.py — Figuur 7.1: Planstructuur per categorie (full-versie).

Reads from mlflow_export.xlsx (ground truth) instead of mlflow.db.

Usage:
    python eval/scripts_for_thesis_plots/7_1_plan_structure.py
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

EXCEL_PATH = Path(__file__).parent / "output" / "mlflow_export.xlsx"
OUTPUT_DIR = Path(__file__).parent / "../../Masters_thesis_Ghent_University_Faculty_of_Engineering_and_Architecture__1_/images/updated"

VERSION = "v5-dedup-prompts"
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

# ── Data loading ──────────────────────────────────────────────────────────────

def load_data() -> pd.DataFrame:
    df = pd.read_excel(EXCEL_PATH, sheet_name="queries")
    df = df[df["version"] == VERSION]
    df["category"] = df["category"].replace(CATEGORY_MERGE)
    df = df[df["llm_score"] > 0]
    return df

# ── Plot ──────────────────────────────────────────────────────────────────────

def plot_plan_structure(df: pd.DataFrame, output: Path):
    cats = [c for c in CATEGORY_ORDER if c in df["category"].values]
    n_cats = len(cats)
    x = np.arange(n_cats)

    steps_means = []
    par_means = []
    for cat in cats:
        sub = df[df["category"] == cat]
        steps_means.append(sub["plan_steps"].mean())
        par_means.append(sub["parallel_ratio"].mean())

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
    outpath = output / "7.1_plan_structure.png"
    fig.savefig(outpath)
    plt.close(fig)
    return outpath

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    output = Path(OUTPUT_DIR).resolve()
    output.mkdir(parents=True, exist_ok=True)

    print("Loading Excel data...")
    df = load_data()
    print(f"  {len(df)} rows for version '{VERSION}'")

    print("\nGenerating plot...")
    path = plot_plan_structure(df, output)
    print(f"  Saved: {path}")

if __name__ == "__main__":
    main()

"""7.3_tokens.py — Figuur 7.3: Tokenverbruik per categorie.

Generates two figures:
  (a) Grouped bar chart: avg total tokens per category, baseline vs full.
  (b) Boxplot: token distribution per category (full-versie only).

Reads from mlflow_export.xlsx (ground truth).

Usage:
    python eval/scripts_for_thesis_plots/7_3_tokens.py
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.patches import Patch
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

EXCEL_PATH = Path(__file__).parent / "output" / "mlflow_export.xlsx"
OUTPUT_DIR = Path(__file__).parent / "../../Masters_thesis_Ghent_University_Faculty_of_Engineering_and_Architecture__1_/images/updated"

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

COLORS = ["#4477AA", "#EE6677"]

SINGLE_AGENT_CATS = {"graph", "salesforce", "smartsales", "onedrive-rag"}
COLOR_SINGLE = "#4477AA"
COLOR_MULTI = "#EE6677"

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
    df["category"] = df["category"].replace(CATEGORY_MERGE)
    df = df[df["llm_score"] > 0]
    # True total = orchestrator tokens + RAG pipeline tokens (onedrive-rag only)
    df["rag_total_tokens"] = df["rag_total_tokens"].fillna(0)
    df["true_total_tokens"] = df["total_tokens"] + df["rag_total_tokens"]
    return df

# ── Figure (a): tokens per category, baseline vs full ────────────────────────

def plot_tokens_bars(df: pd.DataFrame, output: Path):
    vtags = list(VERSIONS.keys())
    cats = [c for c in CATEGORY_ORDER
            if any(c in df[df["version"] == v]["category"].values for v in vtags)]
    n_cats = len(cats)
    x = np.arange(n_cats)
    bar_w = 0.35

    fig, ax = plt.subplots(figsize=(12, 5))

    for i, vtag in enumerate(vtags):
        sub = df[df["version"] == vtag]
        means = []
        for cat in cats:
            vals = sub[sub["category"] == cat]["true_total_tokens"].dropna()
            means.append(vals.mean() / 1000 if len(vals) > 0 else 0)
        offset = (i - 0.5) * bar_w
        bars = ax.bar(
            x + offset, means, bar_w,
            label=VERSIONS[vtag], color=COLORS[i],
            edgecolor="white", linewidth=0.5, zorder=3,
        )
        for bar, m in zip(bars, means):
            if m > 0:
                ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    bar.get_height() + 0.3,
                    f"{m:.1f}k", ha="center", va="bottom", fontsize=7,
                )

    ax.set_xticks(x)
    ax.set_xticklabels(
        [CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right"
    )
    ax.set_ylabel("Gemiddeld tokenverbruik (×1.000)")
    ax.set_title("Tokenverbruik per categorie en systeemversie")
    ax.legend(loc="upper left", framealpha=0.9)

    fig.tight_layout()
    outpath = output / "7.3a_tokens_per_category.png"
    fig.savefig(outpath)
    plt.close(fig)
    return outpath

# ── Figure (b): boxplot tokens full-versie ────────────────────────────────────

def plot_tokens_boxplot(df: pd.DataFrame, output: Path):
    full = df[df["version"] == "v5-dedup-prompts"]
    cats = [c for c in CATEGORY_ORDER if c in full["category"].values]

    data_lists = []
    colors = []
    labels = []
    for cat in cats:
        vals = full[full["category"] == cat]["true_total_tokens"].dropna().values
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
            ax.annotate(
                f"{ov/1000:.0f}k",
                xy=(i + 1, ov),
                xytext=(8, 0),
                textcoords="offset points",
                fontsize=7,
                color="#666666",
            )

    # n= labels at bottom
    for i, vals in enumerate(data_lists):
        ax.text(i + 1, ax.get_ylim()[0], f"n={len(vals)}",
                ha="center", va="top", fontsize=7, color="#888888")

    ax.set_xticklabels(labels, rotation=30, ha="right")
    ax.set_ylabel("Totaal tokenverbruik per query")
    ax.set_title("Tokenverdeling per categorie (full-versie)")

    legend_elements = [
        Patch(facecolor=COLOR_SINGLE, alpha=0.6, edgecolor="#333", label="Single-agent"),
        Patch(facecolor=COLOR_MULTI, alpha=0.6, edgecolor="#333", label="Multi-agent"),
    ]
    ax.legend(handles=legend_elements, loc="upper left", framealpha=0.9)

    fig.tight_layout()
    outpath = output / "7.3b_tokens_boxplot.png"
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
    for vtag, label in VERSIONS.items():
        n = len(df[df["version"] == vtag])
        print(f"  {label}: {n} rows")

    print("\nGenerating plots...")
    p1 = plot_tokens_bars(df, output)
    print(f"  Saved: {p1}")
    p2 = plot_tokens_boxplot(df, output)
    print(f"  Saved: {p2}")

if __name__ == "__main__":
    main()

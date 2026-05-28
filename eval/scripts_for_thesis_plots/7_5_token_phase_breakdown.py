"""7.5_token_phase_breakdown.py — Figuur 7.5: Token fase-breakdown per categorie.

Stacked bar chart: plan / execute / synthesize tokens per category (full-versie).
Uses pre-computed values from thesis_data sheet, with rag_total_tokens added
to the execute phase for onedrive-rag.

Reads from mlflow_export.xlsx (ground truth).

Usage:
    python eval/scripts_for_thesis_plots/7_5_token_phase_breakdown.py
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

PHASE_COLORS = ["#4477AA", "#EE6677", "#228833"]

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

def load_token_phase_data() -> pd.DataFrame:
    """Load token phase breakdown from thesis_data sheet (rows 137-144).

    For onedrive-rag, adds rag_total_tokens (mean) to the execute phase
    since the RAG pipeline runs during agent execution.
    """
    td = pd.read_excel(EXCEL_PATH, sheet_name="thesis_data", header=None)

    # Rows 137-144: [category, plan_tok, execute_tok, synth_tok, total_tok, exec_%]
    rows = []
    for i in range(137, 145):
        row = td.iloc[i]
        rows.append({
            "category": str(row[0]),
            "plan_tok": float(row[1]),
            "exec_tok": float(row[2]),
            "synth_tok": float(row[3]),
            "total_tok": float(row[4]),
        })
    df = pd.DataFrame(rows)

    # Add rag_total_tokens to onedrive-rag execute phase
    queries = pd.read_excel(EXCEL_PATH, sheet_name="queries")
    queries["category"] = queries["category"].replace(CATEGORY_MERGE)
    rag_queries = queries[
        (queries["version"] == VERSION)
        & (queries["llm_score"] > 0)
        & (queries["category"] == "onedrive-rag")
    ]
    rag_tok_mean = rag_queries["rag_total_tokens"].mean()

    mask = df["category"] == "onedrive-rag"
    df.loc[mask, "exec_tok"] += rag_tok_mean
    df.loc[mask, "total_tok"] += rag_tok_mean

    return df

# ── Plot ──────────────────────────────────────────────────────────────────────

def plot_token_phase_breakdown(df: pd.DataFrame, output: Path):
    cats = [c for c in CATEGORY_ORDER if c in df["category"].values]
    n_cats = len(cats)
    x = np.arange(n_cats)

    plan_vals = []
    exec_vals = []
    synth_vals = []
    for cat in cats:
        row = df[df["category"] == cat].iloc[0]
        plan_vals.append(row["plan_tok"] / 1000)
        exec_vals.append(row["exec_tok"] / 1000)
        synth_vals.append(row["synth_tok"] / 1000)

    fig, ax = plt.subplots(figsize=(12, 5))

    bars1 = ax.bar(x, plan_vals, 0.5, label="Planning",
                   color=PHASE_COLORS[0], edgecolor="white", linewidth=0.5, zorder=3)
    bars2 = ax.bar(x, exec_vals, 0.5, bottom=plan_vals, label="Uitvoering",
                   color=PHASE_COLORS[1], edgecolor="white", linewidth=0.5, zorder=3)
    bottoms3 = [p + e for p, e in zip(plan_vals, exec_vals)]
    bars3 = ax.bar(x, synth_vals, 0.5, bottom=bottoms3, label="Synthese",
                   color=PHASE_COLORS[2], edgecolor="white", linewidth=0.5, zorder=3)

    # Total + exec % label on top
    for i, (p, e, s) in enumerate(zip(plan_vals, exec_vals, synth_vals)):
        total = p + e + s
        exec_pct = e / total * 100 if total > 0 else 0
        ax.text(i, total + 0.5, f"{total:.1f}k\n({exec_pct:.0f}% exec)",
                ha="center", va="bottom", fontsize=7)

    ax.set_xticks(x)
    ax.set_xticklabels(
        [CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right"
    )
    ax.set_ylabel("Gemiddeld tokenverbruik (×1.000)")
    ax.set_title("Verdeling van het tokenverbruik over fasen per categorie (full-versie)")
    ax.legend(loc="upper left", framealpha=0.9)

    fig.tight_layout()
    outpath = output / "7.5_token_phase_breakdown.png"
    fig.savefig(outpath)
    plt.close(fig)
    return outpath

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    output = Path(OUTPUT_DIR).resolve()
    output.mkdir(parents=True, exist_ok=True)

    print("Loading Excel data...")
    df = load_token_phase_data()

    print("\nPer-category token phase breakdown:")
    for _, row in df.iterrows():
        print(f"  {row['category']:25s}  plan={row['plan_tok']:7.0f}  exec={row['exec_tok']:7.0f}  synth={row['synth_tok']:7.0f}  total={row['total_tok']:7.0f}")

    print("\nGenerating plot...")
    path = plot_token_phase_breakdown(df, output)
    print(f"  Saved: {path}")

if __name__ == "__main__":
    main()

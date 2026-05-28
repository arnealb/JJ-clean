"""7.4_phase_breakdown.py — Figuur 7.4: Fase-breakdown van de latency per categorie.

Stacked bar chart: plan / execute / synthesize latency per category (full-versie).
Execute wall-clock = total_latency - plan - synthesize (accounts for parallelism).

Reads from mlflow_export.xlsx (ground truth).

Usage:
    python eval/scripts_for_thesis_plots/7_4_phase_breakdown.py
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

def load_phase_data() -> pd.DataFrame:
    """Load pre-computed wall-clock phase breakdown from thesis_data sheet.

    The thesis_data sheet computes execute wall-clock correctly:
    max(parallel steps) per query, then averaged over queries.
    Plan and synthesize are single-phase rows from the steps sheet.
    """
    td = pd.read_excel(EXCEL_PATH, sheet_name="thesis_data", header=None)

    # Rows 125-132 contain per-category phase breakdown:
    # [category, plan_s, execute_s, synthesize_s, total_s]
    rows = []
    for i in range(125, 133):
        row = td.iloc[i]
        rows.append({
            "category": str(row[0]),
            "plan_s": float(row[1]),
            "exec_s": float(row[2]),
            "synth_s": float(row[3]),
            "total_s": float(row[4]),
        })
    return pd.DataFrame(rows)

# ── Plot ──────────────────────────────────────────────────────────────────────

def plot_phase_breakdown(df: pd.DataFrame, output: Path):
    cats = [c for c in CATEGORY_ORDER if c in df["category"].values]
    n_cats = len(cats)
    x = np.arange(n_cats)

    plan_means = []
    exec_means = []
    synth_means = []
    for cat in cats:
        sub = df[df["category"] == cat]
        plan_means.append(sub["plan_s"].mean())
        exec_means.append(sub["exec_s"].mean())
        synth_means.append(sub["synth_s"].mean())

    fig, ax = plt.subplots(figsize=(12, 5))

    bars1 = ax.bar(x, plan_means, 0.5, label="Planning",
                   color=PHASE_COLORS[0], edgecolor="white", linewidth=0.5, zorder=3)
    bars2 = ax.bar(x, exec_means, 0.5, bottom=plan_means, label="Uitvoering",
                   color=PHASE_COLORS[1], edgecolor="white", linewidth=0.5, zorder=3)
    bottoms3 = [p + e for p, e in zip(plan_means, exec_means)]
    bars3 = ax.bar(x, synth_means, 0.5, bottom=bottoms3, label="Synthese",
                   color=PHASE_COLORS[2], edgecolor="white", linewidth=0.5, zorder=3)

    # Total label on top
    for i, (p, e, s) in enumerate(zip(plan_means, exec_means, synth_means)):
        total = p + e + s
        ax.text(i, total + 1, f"{total:.0f}s", ha="center", va="bottom", fontsize=8)

    ax.set_xticks(x)
    ax.set_xticklabels(
        [CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right"
    )
    ax.set_ylabel("Gemiddelde latency (s)")
    ax.set_title("Fase-breakdown van de latency per categorie (full-versie)")
    ax.legend(loc="upper left", framealpha=0.9)

    fig.tight_layout()
    outpath = output / "7.4_phase_breakdown.png"
    fig.savefig(outpath)
    plt.close(fig)
    return outpath

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    output = Path(OUTPUT_DIR).resolve()
    output.mkdir(parents=True, exist_ok=True)

    print("Loading Excel data...")
    df = load_phase_data()
    print(f"  {len(df)} categories (pre-computed wall-clock from thesis_data)")

    print("\nPer-category values (from thesis_data sheet):")
    for _, row in df.iterrows():
        print(f"  {row['category']:25s}  plan={row['plan_s']:5.1f}  exec={row['exec_s']:5.1f}  synth={row['synth_s']:5.1f}  total={row['total_s']:5.1f}")

    print("\nGenerating plot...")
    path = plot_phase_breakdown(df, output)
    print(f"  Saved: {path}")

if __name__ == "__main__":
    main()

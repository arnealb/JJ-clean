"""10_token_phase_breakdown.py - Token consumption per phase per category.

Stacked bar chart showing plan/execute/synthesize token breakdown
for all categories (full-versie only).

Usage:
    python eval/scripts_for_thesis_plots/10_token_phase_breakdown.py
"""

import pandas as pd
import matplotlib.pyplot as plt
import numpy as np
from pathlib import Path

OUTPUT_DIR = Path("eval/scripts_for_thesis_plots/output/10_token_phase_breakdown")
EXCEL = Path("eval/scripts_for_thesis_plots/output/mlflow_export.xlsx")

CATEGORY_ORDER = [
    "graph", "salesforce", "smartsales", "onedrive-rag",
    "cross-system", "implicit-cross-system",
    "entity-centric1", "entity-centric2",
]

CATEGORY_LABELS = {
    "graph": "Graph",
    "salesforce": "Salesforce",
    "smartsales": "SmartSales",
    "onedrive-rag": "OneDrive\nRAG",
    "cross-system": "Cross-\nsystem",
    "implicit-cross-system": "Implicit\ncross",
    "entity-centric1": "Entity-\ncentric 1",
    "entity-centric2": "Entity-\ncentric 2",
}


def plot_token_phase_breakdown(output: Path):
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
    })

    # Use queries sheet for correct total_tokens (no run_name duplication issue)
    qdf = pd.read_excel(EXCEL, sheet_name="queries")
    qdf["category"] = qdf["category"].replace({"graph-extra": "graph"})
    full_q = qdf[qdf["version"] == "v5-dedup-prompts"]

    # Use steps sheet for phase breakdown, joined via run_id to avoid duplication
    ds = pd.read_excel(EXCEL, sheet_name="steps")
    full_s = ds[ds["version"] == "v5-dedup-prompts"]

    # Build run_name → run_id mapping from queries sheet (unique per run_id)
    run_ids = full_q[["run_name", "run_id"]].drop_duplicates(subset="run_id")
    # Merge run_id into steps (steps has run_name but not run_id)
    # Since run_names can duplicate, merge on run_name + category to disambiguate
    # Actually safer: use MLflow directly for phase tokens
    # Simplest correct approach: plan/synth from steps (1 per query, mean is correct),
    # execute = total - plan - synth (from queries sheet)

    cats = [c for c in CATEGORY_ORDER if c in full_q["category"].unique()]
    n = len(cats)

    plan_avgs = []
    exec_avgs = []
    synth_avgs = []

    for cat in cats:
        cat_queries = full_q[full_q["category"] == cat]
        cat_steps = full_s[full_s["category"] == cat]

        # Plan and synth: 1 step per query, so mean across all rows is correct
        # (duplicate run_names each have 1 plan + 1 synth, so no overcounting)
        plan_tok = cat_steps[cat_steps["phase"] == "plan"]["total_tokens"].mean() if len(cat_steps) > 0 else 0
        synth_tok = cat_steps[cat_steps["phase"] == "synthesize"]["total_tokens"].mean() if len(cat_steps) > 0 else 0

        # Execute tokens = total tokens (queries sheet) - plan - synth
        total_tok = cat_queries["total_tokens"].mean()
        exec_tok = max(0, total_tok - plan_tok - synth_tok)

        plan_avgs.append(plan_tok)
        exec_avgs.append(exec_tok)
        synth_avgs.append(synth_tok)

    fig, ax = plt.subplots(figsize=(12, 5.5))

    x = np.arange(n)
    width = 0.55

    bars_p = ax.bar(x, plan_avgs, width, label="Planning",
                    color="#66CCEE", edgecolor="white")
    bars_e = ax.bar(x, exec_avgs, width, bottom=plan_avgs, label="Uitvoering",
                    color="#EE6677", edgecolor="white")
    bars_s = ax.bar(x, synth_avgs, width,
                    bottom=[p + e for p, e in zip(plan_avgs, exec_avgs)],
                    label="Synthese", color="#CCBB44", edgecolor="white")

    for i, cat in enumerate(cats):
        total = plan_avgs[i] + exec_avgs[i] + synth_avgs[i]
        pct_exec = exec_avgs[i] / total * 100 if total > 0 else 0
        overhead = plan_avgs[i] + synth_avgs[i]
        ax.text(x[i], total + 800,
                f"{total / 1000:.1f}k\n({pct_exec:.0f}% exec)",
                ha="center", fontsize=8, color="#333333")

    ax.set_xticks(x)
    ax.set_xticklabels([CATEGORY_LABELS.get(c, c) for c in cats])
    ax.set_ylabel("Gemiddeld tokenverbruik per query")
    ax.set_title("Tokendecompositie per fase per categorie (full-versie)")
    ax.legend(loc="upper left")
    ax.grid(axis="y", alpha=0.3, linestyle="--")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    fig.tight_layout()
    fig.savefig(output / "token_phase_breakdown.png")
    print(f"  Saved: {output / 'token_phase_breakdown.png'}")
    plt.close(fig)

    # Print summary
    print(f"\n  {'Category':25s} | {'Plan':>8s} | {'Execute':>8s} | {'Synth':>8s} | {'Total':>8s} | Exec%")
    print("  " + "-" * 75)
    for i, cat in enumerate(cats):
        total = plan_avgs[i] + exec_avgs[i] + synth_avgs[i]
        pct = exec_avgs[i] / total * 100 if total > 0 else 0
        print(f"  {cat:25s} | {plan_avgs[i]:8.0f} | {exec_avgs[i]:8.0f} | {synth_avgs[i]:8.0f} | {total:8.0f} | {pct:.0f}%")


if __name__ == "__main__":
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print("Generating token phase breakdown...")
    plot_token_phase_breakdown(OUTPUT_DIR)
    print("Done.")

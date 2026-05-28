"""09_phase_breakdown_all.py - Phase breakdown (plan/execute/synthesize) for ALL categories.

Stacked bar chart showing how the total latency of the full-versie decomposes
into planning, execution, and synthesis for every category.

Usage:
    python eval/scripts_for_thesis_plots/09_phase_breakdown_all.py
"""

import json
import sqlite3
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

# -- Config --------------------------------------------------------------------

SQLITE_DB = "mlflow.db"
MLFLOW_DB = "sqlite:///mlflow.db"
FULL_VERSION = "v5-dedup-prompts"
CATEGORY_MERGE = {"graph-extra": "graph"}
# tc00_smartsales_simple duplicates to exclude
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}
OUTPUT_DIR = Path("eval/scripts_for_thesis_plots/output/9_phase_breakdown_all")

# Desired order for x-axis (single-agent first, then multi-agent)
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


# -- Data loading --------------------------------------------------------------

def _wallclock_execute(steps, dep_map):
    """Compute wall-clock execute time using topological waves.

    Steps in the same wave run in parallel (take max latency).
    Waves run sequentially (sum the max of each wave).
    """
    if not steps:
        return 0
    step_lat = {s["step_id"]: s.get("latency_s", 0) for s in steps}
    completed = set()
    remaining = set(step_lat.keys())
    total = 0
    while remaining:
        wave = {sid for sid in remaining
                if all(d in completed for d in dep_map.get(sid, []))}
        if not wave:
            wave = {next(iter(remaining))}
        total += max(step_lat[sid] for sid in wave)
        completed |= wave
        remaining -= wave
    return total


def load_phase_data():
    """Load phase timings for all categories from the full version."""
    import mlflow
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()

    exp = client.get_experiment_by_name("graphxmaf-eval")
    all_runs = client.search_runs(exp.experiment_id, max_results=5000)
    children = [r for r in all_runs if "mlflow.parentRunId" in r.data.tags]

    children = [r for r in children if r.info.run_id not in _SKIP_RUN_IDS]

    phase_data = defaultdict(lambda: {"plan": [], "execute": [], "synthesize": []})

    for r in children:
        if r.data.tags.get("version") != FULL_VERSION:
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue
        cat = r.data.tags.get("category", "")
        cat = CATEGORY_MERGE.get(cat, cat)

        arts = client.list_artifacts(r.info.run_id)
        pt_path = next((a.path for a in arts if a.path.endswith("_phase_timings.json")), None)
        rt_path = next((a.path for a in arts if a.path.endswith("_routing_trace.json")), None)
        if not pt_path:
            continue

        local_pt = client.download_artifacts(r.info.run_id, pt_path)
        with open(local_pt, "r", encoding="utf-8") as f:
            timings = json.load(f)

        # Build dependency map from routing trace
        dep_map = {}
        if rt_path:
            local_rt = client.download_artifacts(r.info.run_id, rt_path)
            with open(local_rt, "r", encoding="utf-8") as f:
                rt = json.load(f)
            for s in rt.get("plan", {}).get("steps", []):
                dep_map[s["id"]] = s.get("depends_on", [])

        plan = timings.get("plan", {}).get("latency_s", 0)
        synth = timings.get("synthesis", {}).get("latency_s", 0)
        steps = timings.get("steps", [])
        exec_s = _wallclock_execute(steps, dep_map)
        phase_data[cat]["plan"].append(plan)
        phase_data[cat]["execute"].append(exec_s)
        phase_data[cat]["synthesize"].append(synth)

    return dict(phase_data)


# -- Plot ----------------------------------------------------------------------

def plot_phase_breakdown_all(phase_data: dict, output: Path):
    """Stacked bar: plan + execute + synthesize for ALL categories."""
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

    # Filter to categories that have data, keep desired order
    cats = [c for c in CATEGORY_ORDER if c in phase_data]
    n = len(cats)

    fig, ax = plt.subplots(figsize=(12, 5.5))

    x = np.arange(n)
    width = 0.55

    plan_avgs = []
    exec_avgs = []
    synth_avgs = []

    for cat in cats:
        pd = phase_data[cat]
        plan_avgs.append(np.mean(pd["plan"]) if pd["plan"] else 0)
        exec_avgs.append(np.mean(pd["execute"]) if pd["execute"] else 0)
        synth_avgs.append(np.mean(pd["synthesize"]) if pd["synthesize"] else 0)

    bars_p = ax.bar(x, plan_avgs, width, label='Planning',
                    color='#66CCEE', edgecolor='white')
    bars_e = ax.bar(x, exec_avgs, width, bottom=plan_avgs, label='Uitvoering',
                    color='#EE6677', edgecolor='white')
    bars_s = ax.bar(x, synth_avgs, width,
                    bottom=[p + e for p, e in zip(plan_avgs, exec_avgs)],
                    label='Synthese', color='#CCBB44', edgecolor='white')

    # Annotate each bar with overhead and execute
    for i, cat in enumerate(cats):
        overhead = plan_avgs[i] + synth_avgs[i]
        total = plan_avgs[i] + exec_avgs[i] + synth_avgs[i]
        pct_exec = exec_avgs[i] / total * 100 if total > 0 else 0
        ax.text(x[i], total + 1.5,
                f'{total:.0f}s\n({pct_exec:.0f}% exec)',
                ha='center', fontsize=8, color='#333333')

    ax.set_xticks(x)
    ax.set_xticklabels([CATEGORY_LABELS.get(c, c) for c in cats])
    ax.set_ylabel("Gemiddelde latency (s)")
    ax.set_title("Fasedecompositie per categorie (full-versie)")
    ax.legend(loc='upper left')
    ax.grid(axis="y", alpha=0.3, linestyle="--")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    fig.tight_layout()
    fig.savefig(output / "phase_breakdown_all.png")
    print(f"  Saved: {output / 'phase_breakdown_all.png'}")
    plt.close(fig)


# -- Main ----------------------------------------------------------------------

if __name__ == "__main__":
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print("Loading phase data from MLflow...")
    phase_data = load_phase_data()
    print(f"  Found data for {len(phase_data)} categories: {list(phase_data.keys())}")

    # Print summary table
    print("\n  Category          | Plan   | Execute | Synth  | Total  | Exec %")
    print("  " + "-" * 70)
    for cat in CATEGORY_ORDER:
        if cat not in phase_data:
            continue
        pd = phase_data[cat]
        p = np.mean(pd["plan"])
        e = np.mean(pd["execute"])
        s = np.mean(pd["synthesize"])
        t = p + e + s
        pct = e / t * 100 if t > 0 else 0
        print(f"  {cat:20s}| {p:5.1f}s | {e:6.1f}s | {s:5.1f}s | {t:5.1f}s | {pct:.0f}%")

    print("\nGenerating phase breakdown plot...")
    plot_phase_breakdown_all(phase_data, OUTPUT_DIR)
    print("Done.")

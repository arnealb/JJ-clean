"""04_latency_tokens.py — Thesis plots for latency and token usage.

Generates three figures:
  1. Grouped bar chart: avg latency per category, baseline vs full.
  2. Grouped bar chart: avg total tokens per category, baseline vs full.
  3. Stacked bar chart: phase breakdown (plan/execute/synthesize) per category (full only).

Usage:
    python eval/scripts_for_thesis_plots/04_latency_tokens.py
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import mlflow
import json
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from collections import defaultdict
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

MLFLOW_DB = "sqlite:///mlflow.db"
EXPERIMENT = "graphxmaf-eval"
OUTPUT_DIR = Path(__file__).parent / "output" / "4_latency_tokens"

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
PHASE_COLORS = ["#4477AA", "#EE6677", "#228833"]

# ── Data loading ──────────────────────────────────────────────────────────────

def _load_children():
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    if exp is None:
        raise RuntimeError(f"Experiment '{EXPERIMENT}' not found in {MLFLOW_DB}")
    runs = client.search_runs(exp.experiment_id, max_results=5000)
    return client, [r for r in runs if "mlflow.parentRunId" in r.data.tags and r.info.run_id not in _SKIP_RUN_IDS]


def load_latency_token_data(children) -> dict:
    """Return {version: {category: {metric: [values]}}}."""
    data = {}
    for vtag in VERSIONS:
        by_cat = defaultdict(lambda: defaultdict(list))
        for r in children:
            if r.data.tags.get("version") != vtag:
                continue
            score = r.data.metrics.get("llm_score", 0)
            if score <= 0:
                continue
            cat = r.data.tags.get("category", "unknown")
            cat = CATEGORY_MERGE.get(cat, cat)
            for metric in ["latency_s", "input_tokens", "output_tokens", "total_tokens"]:
                val = r.data.metrics.get(metric)
                if val is not None:
                    by_cat[cat][metric].append(val)
        data[vtag] = dict(by_cat)
    return data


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
        # Find steps whose dependencies are all completed
        wave = {sid for sid in remaining
                if all(d in completed for d in dep_map.get(sid, []))}
        if not wave:
            # Fallback: pick one to avoid infinite loop
            wave = {next(iter(remaining))}
        total += max(step_lat[sid] for sid in wave)
        completed |= wave
        remaining -= wave
    return total


def load_phase_data(client, children) -> dict:
    """Return {category: {phase: [latency_values]}} for full version only."""
    by_cat = defaultdict(lambda: {"plan": [], "execute": [], "synthesize": []})
    for r in children:
        if r.data.tags.get("version") != "v5-dedup-prompts":
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue
        arts = client.list_artifacts(r.info.run_id)
        art_map = {a.path.rsplit("_", 1)[-1]: a.path for a in arts}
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

        cat = r.data.tags.get("category", "unknown")
        cat = CATEGORY_MERGE.get(cat, cat)
        plan = timings.get("plan", {})
        synth = timings.get("synthesis", {})
        steps = timings.get("steps", [])
        exec_s = _wallclock_execute(steps, dep_map)
        by_cat[cat]["plan"].append(plan.get("latency_s", 0))
        by_cat[cat]["execute"].append(exec_s)
        by_cat[cat]["synthesize"].append(synth.get("latency_s", 0))
    return dict(by_cat)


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


# ── Figure 1: latency per category ──────────────────────────────────────────

def plot_latency(data: dict, output: Path):
    vtags = list(VERSIONS.keys())
    cats = [c for c in CATEGORY_ORDER if any(c in data[v] for v in vtags)]
    n_cats = len(cats)
    x = np.arange(n_cats)
    bar_w = 0.35

    fig, ax = plt.subplots(figsize=(12, 5))

    for i, vtag in enumerate(vtags):
        means = []
        for cat in cats:
            vals = data[vtag].get(cat, {}).get("latency_s", [])
            means.append(np.mean(vals) if vals else 0)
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
                    bar.get_height() + 0.5,
                    f"{m:.1f}", ha="center", va="bottom", fontsize=7,
                )

    ax.set_xticks(x)
    ax.set_xticklabels(
        [CATEGORY_LABELS.get(c, c) for c in cats], rotation=30, ha="right"
    )
    ax.set_ylabel("Gemiddelde latency (s)")
    ax.set_title("End-to-end latency per categorie en systeemversie")
    ax.legend(loc="upper left", framealpha=0.9)

    fig.tight_layout()
    fig.savefig(output / "latency_per_category.png")
    plt.close(fig)


# ── Figure 2: tokens per category ───────────────────────────────────────────

def plot_tokens(data: dict, output: Path):
    vtags = list(VERSIONS.keys())
    cats = [c for c in CATEGORY_ORDER if any(c in data[v] for v in vtags)]
    n_cats = len(cats)
    x = np.arange(n_cats)
    bar_w = 0.35

    fig, ax = plt.subplots(figsize=(12, 5))

    for i, vtag in enumerate(vtags):
        means = []
        for cat in cats:
            vals = data[vtag].get(cat, {}).get("total_tokens", [])
            means.append(np.mean(vals) / 1000 if vals else 0)  # in thousands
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
    fig.savefig(output / "tokens_per_category.png")
    plt.close(fig)


# ── Figure 3: phase breakdown (full only) ───────────────────────────────────

def plot_phase_breakdown(phase_data: dict, output: Path):
    cats = [c for c in CATEGORY_ORDER if c in phase_data]
    n_cats = len(cats)
    x = np.arange(n_cats)

    plan_means = [np.mean(phase_data[c]["plan"]) for c in cats]
    exec_means = [np.mean(phase_data[c]["execute"]) for c in cats]
    synth_means = [np.mean(phase_data[c]["synthesize"]) for c in cats]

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
    fig.savefig(output / "phase_breakdown.png")
    plt.close(fig)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading MLflow data...")
    client, children = _load_children()
    data = load_latency_token_data(children)

    for vtag, label in VERSIONS.items():
        total = sum(len(v.get("latency_s", []))
                    for v in data[vtag].values())
        print(f"  {label}: {total} runs with latency/token data")

    print("\nGenerating plots...")
    plot_latency(data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'latency_per_category.png'}")
    plot_tokens(data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'tokens_per_category.png'}")

    print("\nLoading phase timings...")
    phase_data = load_phase_data(client, children)
    plot_phase_breakdown(phase_data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'phase_breakdown.png'}")


if __name__ == "__main__":
    main()

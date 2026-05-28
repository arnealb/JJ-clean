"""05_execution_deepdive.py — Thesis plots for execution phase analysis.

Generates two figures:
  1. Waterfall (Gantt) chart for 3 representative queries showing the
     plan → parallel/sequential steps → synthesis timeline.
  2. Bar chart: average latency per tool call, grouped by agent.

Usage:
    python eval/scripts_for_thesis_plots/05_execution_deepdive.py
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import mlflow
import json
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from collections import defaultdict
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

MLFLOW_DB = "sqlite:///mlflow.db"
EXPERIMENT = "graphxmaf-eval"
OUTPUT_DIR = Path(__file__).parent / "output" / "5_execution"

CATEGORY_MERGE = {"graph-extra": "graph"}

# tc00_smartsales_simple duplicates to exclude
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

AGENT_COLORS = {
    "plan":       "#6366f1",
    "synthesis":  "#8b5cf6",
    "graph":      "#3b82f6",
    "salesforce": "#10b981",
    "smartsales": "#f59e0b",
}

TOOL_AGENT = {}  # populated at runtime


# ── Data loading ──────────────────────────────────────────────────────────────

def _load_all():
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    runs = client.search_runs(exp.experiment_id, max_results=5000)
    children = [r for r in runs if "mlflow.parentRunId" in r.data.tags]

    children = [r for r in children if r.info.run_id not in _SKIP_RUN_IDS]

    def get_artifact(run_id, suffix):
        arts = client.list_artifacts(run_id)
        for a in arts:
            if a.path.endswith(suffix):
                local = client.download_artifacts(run_id, a.path)
                with open(local, "r", encoding="utf-8") as f:
                    return json.load(f)
        return None

    records = []
    tool_latencies = defaultdict(list)

    for r in children:
        if r.data.tags.get("version") != "v5-dedup-prompts":
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue

        pt = get_artifact(r.info.run_id, "_phase_timings.json")
        rt = get_artifact(r.info.run_id, "_routing_trace.json")
        if not pt:
            continue

        cat = r.data.tags.get("category", "?")
        cat = CATEGORY_MERGE.get(cat, cat)
        query = (rt or {}).get("user_query", "?")

        plan_info = pt.get("plan", {})
        synth_info = pt.get("synthesis", {})
        steps = pt.get("steps", [])

        # Build dependency graph from routing trace
        plan_steps = (rt or {}).get("plan", {}).get("steps", [])
        dep_map = {s["id"]: s.get("depends_on", []) for s in plan_steps}

        # Collect per-tool latency estimates
        for step in steps:
            agent = step.get("agent", "?")
            tc = step.get("tool_calls", [])
            n_tc = step.get("n_tool_calls", len(tc))
            if n_tc > 0:
                per_call = step.get("latency_s", 0) / n_tc
                for t in tc:
                    tool_latencies[t].append(per_call)
                    TOOL_AGENT[t] = agent

        total = (plan_info.get("latency_s", 0)
                 + sum(s.get("latency_s", 0) for s in steps)
                 + synth_info.get("latency_s", 0))

        records.append({
            "run_name": r.info.run_name,
            "cat": cat,
            "query": query,
            "total": total,
            "plan": plan_info,
            "steps": steps,
            "synthesis": synth_info,
            "dep_map": dep_map,
        })

    return records, tool_latencies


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


# ── Figure 1: Waterfall for selected queries ────────────────────────────────

def _build_timeline(rec):
    """Build timeline segments respecting dependencies (parallel waves)."""
    plan = rec["plan"]
    steps = rec["steps"]
    synth = rec["synthesis"]
    dep_map = rec["dep_map"]

    segments = []
    t = 0

    # Planning phase
    plan_lat = plan.get("latency_s", 0)
    segments.append({
        "label": "Planning",
        "agent": "plan",
        "start": t, "end": t + plan_lat,
    })
    t += plan_lat

    # Group steps into waves based on dependencies
    step_by_id = {s["step_id"]: s for s in steps}
    completed = set()
    remaining_ids = list(step_by_id.keys())

    while remaining_ids:
        # Find steps whose dependencies are all completed
        wave_ids = [sid for sid in remaining_ids
                    if all(d in completed for d in dep_map.get(sid, []))]
        if not wave_ids:
            # Fallback: just do next one
            wave_ids = [remaining_ids[0]]

        wave_start = t
        wave_max_lat = 0
        for sid in wave_ids:
            s = step_by_id[sid]
            lat = s.get("latency_s", 0)
            agent = s.get("agent", "?")
            n_tc = s.get("n_tool_calls", 0)
            segments.append({
                "label": f"{agent}\n({n_tc} tools, {lat:.0f}s)",
                "agent": agent,
                "start": wave_start, "end": wave_start + lat,
            })
            wave_max_lat = max(wave_max_lat, lat)

        t = wave_start + wave_max_lat
        for sid in wave_ids:
            completed.add(sid)
            remaining_ids.remove(sid)

    # Synthesis phase
    synth_lat = synth.get("latency_s", 0)
    segments.append({
        "label": "Synthese",
        "agent": "synthesis",
        "start": t, "end": t + synth_lat,
    })

    return segments


def plot_waterfall(records, output: Path):
    # Pick 3 representative queries
    # 1. Heaviest entity-centric (3 parallel agents)
    # 2. Heavy smartsales-only (shows API is slow even with 1 agent)
    # 3. Fast onedrive-rag (contrast)
    candidates = {
        "entity-centric1": None,
        "smartsales": None,
        "onedrive-rag": None,
    }
    for rec in sorted(records, key=lambda x: -x["total"]):
        cat = rec["cat"]
        if cat in candidates and candidates[cat] is None:
            candidates[cat] = rec

    selected = [v for v in [candidates["entity-centric1"],
                            candidates["smartsales"],
                            candidates["onedrive-rag"]] if v is not None]

    n = len(selected)
    fig, ax = plt.subplots(figsize=(14, 2.2 * n + 1.5))

    bar_h = 0.35
    y_positions = []

    for qi, rec in enumerate(selected):
        segments = _build_timeline(rec)
        base_y = (n - 1 - qi) * 2  # spacing between queries

        # Group segments by wave (same start time = parallel)
        by_start = defaultdict(list)
        for seg in segments:
            by_start[seg["start"]].append(seg)

        drawn = 0
        for start_t, segs in sorted(by_start.items()):
            for si, seg in enumerate(segs):
                y = base_y + si * (bar_h + 0.05)
                width = seg["end"] - seg["start"]
                color = AGENT_COLORS.get(seg["agent"], "#9ca3af")
                ax.barh(y, width, left=seg["start"], height=bar_h,
                        color=color, edgecolor="white", linewidth=0.5,
                        zorder=3)
                if width > 3:
                    label_text = seg["label"].split("\n")[0]
                    time_text = f"{width:.0f}s"
                    ax.text(seg["start"] + width / 2, y,
                            f"{label_text} ({time_text})",
                            ha="center", va="center",
                            fontsize=7.5, color="white", fontweight="bold")

        # Query label on the left
        query_short = rec["query"][:55] + ("..." if len(rec["query"]) > 55 else "")
        cat_label = rec["cat"]
        total_s = max(seg["end"] for seg in segments)
        ax.text(-2, base_y + 0.1, f"{cat_label}\n{query_short}\n({total_s:.0f}s totaal)",
                ha="right", va="center", fontsize=8.5,
                fontweight="bold")
        y_positions.append(base_y)

    ax.set_yticks([])
    ax.set_xlabel("Tijd (s)")
    ax.set_title("Tijdlijn van de uitvoeringsfase voor drie representatieve queries")
    ax.set_xlim(-1, None)

    # Legend
    patches = [
        mpatches.Patch(color=AGENT_COLORS["plan"], label="Planning"),
        mpatches.Patch(color=AGENT_COLORS["graph"], label="Graph-agent"),
        mpatches.Patch(color=AGENT_COLORS["salesforce"], label="Salesforce-agent"),
        mpatches.Patch(color=AGENT_COLORS["smartsales"], label="SmartSales-agent"),
        mpatches.Patch(color=AGENT_COLORS["synthesis"], label="Synthese"),
    ]
    ax.legend(handles=patches, loc="upper right", framealpha=0.9, ncol=5)

    fig.tight_layout()
    fig.subplots_adjust(left=0.28)
    fig.savefig(output / "execution_waterfall.png")
    plt.close(fig)


# ── Figure 2: latency per tool call grouped by agent ────────────────────────

def plot_tool_latency(tool_latencies: dict, output: Path):
    # Filter to tools with >=5 occurrences
    filtered = {t: lats for t, lats in tool_latencies.items() if len(lats) >= 5}

    # Group by agent
    agent_tools = defaultdict(list)
    for tool, lats in filtered.items():
        agent = TOOL_AGENT.get(tool, "unknown")
        agent_tools[agent].append((tool, np.mean(lats), np.median(lats), len(lats)))

    # Sort within each agent by avg latency descending
    for agent in agent_tools:
        agent_tools[agent].sort(key=lambda x: -x[1])

    # Build flat list in order: smartsales, graph, salesforce
    agent_order = ["smartsales", "graph", "salesforce"]
    all_tools = []
    group_boundaries = []
    for agent in agent_order:
        if agent in agent_tools:
            group_boundaries.append((len(all_tools), agent))
            for item in agent_tools[agent]:
                all_tools.append((item[0], item[1], item[2], item[3], agent))

    n = len(all_tools)
    fig, ax = plt.subplots(figsize=(12, max(5, n * 0.45 + 1)))

    y = np.arange(n)
    labels = []
    colors = []
    means = []
    for tool, avg, med, count, agent in all_tools:
        labels.append(f"{tool}  (n={count})")
        colors.append(AGENT_COLORS.get(agent, "#9ca3af"))
        means.append(avg)

    bars = ax.barh(y, means, color=colors, edgecolor="white", linewidth=0.5, zorder=3)

    for bar, m in zip(bars, means):
        ax.text(bar.get_width() + 0.3, bar.get_y() + bar.get_height() / 2,
                f"{m:.1f}s", va="center", fontsize=8)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlabel("Gemiddelde latency per tool call (s)")
    ax.set_title("Latency per tool call, gegroepeerd per agent")

    # Add group separators
    for start_idx, agent in group_boundaries:
        if start_idx > 0:
            ax.axhline(y=start_idx - 0.5, color="gray", linewidth=0.8, linestyle="--", alpha=0.5)

    patches = [
        mpatches.Patch(color=AGENT_COLORS["smartsales"], label="SmartSales"),
        mpatches.Patch(color=AGENT_COLORS["graph"], label="Graph"),
        mpatches.Patch(color=AGENT_COLORS["salesforce"], label="Salesforce"),
    ]
    ax.legend(handles=patches, loc="lower right", framealpha=0.9)

    fig.tight_layout()
    fig.savefig(output / "tool_call_latency.png")
    plt.close(fig)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading MLflow data...")
    records, tool_latencies = _load_all()
    print(f"  {len(records)} runs with phase timings")
    print(f"  {len(tool_latencies)} unique tools")

    print("\nGenerating waterfall...")
    plot_waterfall(records, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'execution_waterfall.png'}")

    print("\nGenerating tool latency chart...")
    plot_tool_latency(tool_latencies, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'tool_call_latency.png'}")


if __name__ == "__main__":
    main()

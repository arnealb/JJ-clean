"""
Cross-agent latency gap analysis.

Compares baseline vs full latency across the 3 single-agent categories
(graph, salesforce, smartsales) to explain why the SmartSales gap is
disproportionately larger.

Generates figures + prints summary for thesis use.
"""

import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np

# ── Config ────────────────────────────────────────────────────────────────────

MLFLOW_DB = "sqlite:///mlflow.db"
SQLITE_DB = "mlflow.db"
FULL_VERSION = "v5-dedup-prompts"
BASELINE_VERSION = "baseline-full3"
SINGLE_AGENT_CATS = ["graph", "salesforce", "smartsales"]
CATEGORY_MERGE = {"graph-extra": "graph"}
# tc00_smartsales_simple duplicates to exclude
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

OUTPUT_DIR = Path("eval/scripts_for_thesis_plots/output/7_smartsales_deepdive")

AGENT_LABELS = {"graph": "Graph", "salesforce": "Salesforce", "smartsales": "SmartSales"}
AGENT_COLORS = {"graph": "#4477AA", "salesforce": "#228833", "smartsales": "#EE6677"}

# ── Data loading ──────────────────────────────────────────────────────────────

def load_single_agent_runs():
    """Load runs for all 3 single-agent categories, both versions."""
    import mlflow
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()

    results = {}  # {version: {category: [runs]}}

    for version in [FULL_VERSION, BASELINE_VERSION]:
        by_cat = defaultdict(list)
        c.execute('''
            SELECT r.run_uuid, t_name.value, t_cat.value,
                   m_tc.value, m_lat.value, m_score.value, m_turns.value,
                   t_diff.value
            FROM runs r
            JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
            JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
            JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid AND t_cat.key='category'
            JOIN tags t_name ON r.run_uuid = t_name.run_uuid AND t_name.key='mlflow.runName'
            LEFT JOIN tags t_diff ON r.run_uuid = t_diff.run_uuid AND t_diff.key='difficulty'
            LEFT JOIN latest_metrics m_tc ON r.run_uuid = m_tc.run_uuid AND m_tc.key = 'n_tool_calls_total'
            LEFT JOIN latest_metrics m_lat ON r.run_uuid = m_lat.run_uuid AND m_lat.key = 'latency_s'
            LEFT JOIN latest_metrics m_score ON r.run_uuid = m_score.run_uuid AND m_score.key = 'llm_score'
            LEFT JOIN latest_metrics m_turns ON r.run_uuid = m_turns.run_uuid AND m_turns.key = 'avg_llm_turns'
            WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
            ORDER BY t_name.value
        ''', (version,))

        for row in c.fetchall():
            run_uuid, name, cat, tc, lat, score, turns, diff = row
            cat = CATEGORY_MERGE.get(cat, cat)
            if cat not in SINGLE_AGENT_CATS:
                continue
            tc = float(tc) if tc else 0
            lat = float(lat) if lat else 0
            score = float(score) if score else 0
            turns = float(turns) if turns else 0
            if score <= 0:
                continue

            by_cat[cat].append({
                'run_id': run_uuid,
                'name': name,
                'difficulty': diff or '?',
                'tool_calls_total': int(tc),
                'latency_s': lat,
                'llm_score': score,
                'llm_turns': turns,
            })

        results[version] = dict(by_cat)

    # Load phase timings for full version only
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
        cat = CATEGORY_MERGE.get(r.data.tags.get("category", ""), r.data.tags.get("category", ""))
        if cat not in SINGLE_AGENT_CATS:
            continue
        arts = client.list_artifacts(r.info.run_id)
        for a in arts:
            if a.path.endswith("_phase_timings.json"):
                local = client.download_artifacts(r.info.run_id, a.path)
                with open(local, "r", encoding="utf-8") as f:
                    timings = json.load(f)
                plan = timings.get("plan", {}).get("latency_s", 0)
                synth = timings.get("synthesis", {}).get("latency_s", 0)
                steps = timings.get("steps", [])
                exec_s = sum(s.get("latency_s", 0) for s in steps)
                phase_data[cat]["plan"].append(plan)
                phase_data[cat]["execute"].append(exec_s)
                phase_data[cat]["synthesize"].append(synth)
                break

    # Load per-step execution stats (for per-call latency)
    from datetime import datetime
    step_data = defaultdict(lambda: {"step_latencies": [], "tool_calls": [], "llm_turns": []})
    for r in children:
        if r.data.tags.get("version") != FULL_VERSION:
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue
        cat = CATEGORY_MERGE.get(r.data.tags.get("category", ""), r.data.tags.get("category", ""))
        if cat not in SINGLE_AGENT_CATS:
            continue
        arts = client.list_artifacts(r.info.run_id)
        for a in arts:
            if "routing_trace" in a.path:
                local = client.download_artifacts(r.info.run_id, a.path)
                with open(local, "r", encoding="utf-8") as f:
                    trace = json.load(f)
                for inv in trace.get("invoked_agents", []):
                    tcs = len(inv.get("tool_calls", []))
                    llm_t = inv.get("llm_turns", 0)
                    # Calculate latency from timestamps
                    started = inv.get("started_at", "")
                    ended = inv.get("ended_at", "")
                    lat = 0
                    if started and ended:
                        try:
                            t0 = datetime.fromisoformat(started)
                            t1 = datetime.fromisoformat(ended)
                            lat = (t1 - t0).total_seconds()
                        except Exception:
                            pass
                    if tcs > 0 and lat > 0:
                        step_data[cat]["step_latencies"].append(lat)
                        step_data[cat]["tool_calls"].append(tcs)
                        step_data[cat]["llm_turns"].append(llm_t)
                break

    conn.close()
    return results, dict(phase_data), dict(step_data)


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


# ── Figure 1: Cross-agent delta comparison ────────────────────────────────────

def plot_cross_agent_delta(runs: dict, step_data: dict, output: Path):
    """
    Grouped bar: baseline vs full latency for each single-agent category,
    with delta and per-call API latency annotated.
    """
    fig, ax = plt.subplots(figsize=(8, 5))

    x = np.arange(len(SINGLE_AGENT_CATS))
    width = 0.35

    baseline_avgs = []
    full_avgs = []
    per_call_lats = []

    for cat in SINGLE_AGENT_CATS:
        b_runs = runs[BASELINE_VERSION].get(cat, [])
        f_runs = runs[FULL_VERSION].get(cat, [])
        b_avg = np.mean([r['latency_s'] for r in b_runs]) if b_runs else 0
        f_avg = np.mean([r['latency_s'] for r in f_runs]) if f_runs else 0
        baseline_avgs.append(b_avg)
        full_avgs.append(f_avg)

        # Per-call latency from step data
        sd = step_data.get(cat, {})
        total_lat = sum(sd.get("step_latencies", []))
        total_tc = sum(sd.get("tool_calls", []))
        pcl = total_lat / total_tc if total_tc > 0 else 0
        per_call_lats.append(pcl)

    bars_b = ax.bar(x - width/2, baseline_avgs, width, label='Baseline',
                    color='#AACCEE', edgecolor='white', linewidth=0.5)
    bars_f = ax.bar(x + width/2, full_avgs, width, label='Full',
                    color='#EE6677', edgecolor='white', linewidth=0.5)

    # Annotate delta + per-call latency
    for i, cat in enumerate(SINGLE_AGENT_CATS):
        delta = full_avgs[i] - baseline_avgs[i]
        max_y = max(full_avgs[i], baseline_avgs[i])

        # Delta annotation
        ax.annotate(f'+{delta:.1f}s',
                    xy=(x[i] + width/2, full_avgs[i]),
                    xytext=(x[i] + width/2 + 0.15, full_avgs[i] + 3),
                    fontsize=10, fontweight='bold', color='#CC3333',
                    ha='left')

        # Per-call API latency annotation
        ax.annotate(f'{per_call_lats[i]:.0f}s/call',
                    xy=(x[i], 0),
                    xytext=(x[i], -8),
                    fontsize=9, fontweight='bold', color='#555555',
                    ha='center', va='top',
                    annotation_clip=False)

    ax.set_xticks(x)
    ax.set_xticklabels([AGENT_LABELS[c] for c in SINGLE_AGENT_CATS])
    ax.set_ylabel("Gemiddelde latency (s)")
    ax.set_title("Latency baseline vs. full per single-agent categorie")
    ax.legend(loc='upper left')

    # Add secondary label
    ax.text(0.5, -0.15, "Gemiddelde API-latency per tool call",
            transform=ax.transAxes, ha='center', fontsize=9,
            color='#555555', style='italic')

    fig.tight_layout()
    fig.savefig(output / "cross_agent_delta.png")
    plt.close(fig)


# ── Figure 2: Phase breakdown per agent ───────────────────────────────────────

def plot_phase_breakdown_agents(phase_data: dict, output: Path):
    """
    Stacked bar: plan + execute + synthesize per single-agent category.
    Shows that execute dominates and plan+synthesize is constant overhead.
    """
    fig, ax = plt.subplots(figsize=(7, 5))

    x = np.arange(len(SINGLE_AGENT_CATS))
    width = 0.5

    plan_avgs = []
    exec_avgs = []
    synth_avgs = []

    for cat in SINGLE_AGENT_CATS:
        pd = phase_data.get(cat, {"plan": [], "execute": [], "synthesize": []})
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

    # Annotate overhead (plan + synthesize)
    for i, cat in enumerate(SINGLE_AGENT_CATS):
        overhead = plan_avgs[i] + synth_avgs[i]
        total = plan_avgs[i] + exec_avgs[i] + synth_avgs[i]
        ax.text(x[i], total + 1.5,
                f'overhead: {overhead:.1f}s\nexecute: {exec_avgs[i]:.1f}s',
                ha='center', fontsize=8, color='#333333')

    ax.set_xticks(x)
    ax.set_xticklabels([AGENT_LABELS[c] for c in SINGLE_AGENT_CATS])
    ax.set_ylabel("Gemiddelde latency (s)")
    ax.set_title("Fasedecompositie per single-agent categorie (full-versie)")
    ax.legend(loc='upper left')

    fig.tight_layout()
    fig.savefig(output / "phase_breakdown_agents.png")
    plt.close(fig)


# ── Figure 3: Sequential penalty explanation ──────────────────────────────────

def plot_sequential_penalty(runs: dict, step_data: dict, output: Path):
    """
    Shows why the gap scales with per-call API latency.

    For each agent: compare avg LLM turns (baseline=1, full=N).
    At 33s/call, N sequential turns cost much more than at 6s/call.
    """
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4.5))

    cats = SINGLE_AGENT_CATS
    x = np.arange(len(cats))
    width = 0.35

    # -- Left panel: LLM turns baseline vs full --
    b_turns = []
    f_turns = []
    for cat in cats:
        b_runs = runs[BASELINE_VERSION].get(cat, [])
        f_runs = runs[FULL_VERSION].get(cat, [])
        # Baseline turns (from avg_llm_turns metric)
        b_t = np.mean([r['llm_turns'] for r in b_runs]) if b_runs else 0
        f_t = np.mean([r['llm_turns'] for r in f_runs]) if f_runs else 0
        b_turns.append(b_t)
        f_turns.append(f_t)

    ax1.bar(x - width/2, b_turns, width, label='Baseline', color='#AACCEE',
            edgecolor='white')
    ax1.bar(x + width/2, f_turns, width, label='Full', color='#EE6677',
            edgecolor='white')

    for i in range(len(cats)):
        ax1.text(x[i] - width/2, b_turns[i] + 0.1, f'{b_turns[i]:.1f}',
                ha='center', fontsize=9, fontweight='bold')
        ax1.text(x[i] + width/2, f_turns[i] + 0.1, f'{f_turns[i]:.1f}',
                ha='center', fontsize=9, fontweight='bold')

    ax1.set_xticks(x)
    ax1.set_xticklabels([AGENT_LABELS[c] for c in cats])
    ax1.set_ylabel("Gemiddeld aantal LLM-beurten")
    ax1.set_title("LLM-beurten per query")
    ax1.legend()

    # -- Right panel: scatter per-call latency vs delta --
    deltas = []
    per_call_lats = []
    for cat in cats:
        b_avg = np.mean([r['latency_s'] for r in runs[BASELINE_VERSION].get(cat, [])])
        f_avg = np.mean([r['latency_s'] for r in runs[FULL_VERSION].get(cat, [])])
        deltas.append(f_avg - b_avg)

        sd = step_data.get(cat, {})
        total_lat = sum(sd.get("step_latencies", []))
        total_tc = sum(sd.get("tool_calls", []))
        pcl = total_lat / total_tc if total_tc > 0 else 0
        per_call_lats.append(pcl)

    for i, cat in enumerate(cats):
        ax2.scatter(per_call_lats[i], deltas[i], s=120,
                   color=AGENT_COLORS[cat], zorder=5, edgecolors='white',
                   linewidth=1.5)
        ax2.annotate(AGENT_LABELS[cat],
                    (per_call_lats[i], deltas[i]),
                    textcoords="offset points", xytext=(10, 5),
                    fontsize=10, fontweight='bold',
                    color=AGENT_COLORS[cat])

    # Simple line from origin through data to show proportional relationship
    if per_call_lats and deltas:
        # Draw line from (0,0) through the mean of all points
        mean_x = np.mean(per_call_lats)
        mean_y = np.mean(deltas)
        slope = mean_y / mean_x if mean_x > 0 else 0
        x_line = np.linspace(0, max(per_call_lats) * 1.15, 50)
        ax2.plot(x_line, slope * x_line, '--', color='gray', alpha=0.4, linewidth=1)

    ax2.set_xlabel("Gemiddelde API-latency per tool call (s)")
    ax2.set_ylabel("Latency-gap full - baseline (s)")
    ax2.set_title("API-snelheid vs. latency-gap")
    ax2.set_xlim(0, max(per_call_lats) * 1.2)
    ax2.set_ylim(0, max(deltas) * 1.2)

    fig.tight_layout()
    fig.savefig(output / "sequential_penalty.png")
    plt.close(fig)


# ── Figure 4: Matched query comparison ────────────────────────────────────────

def plot_matched_queries(runs: dict, output: Path):
    """
    For each agent: side-by-side bars per matched query showing
    baseline vs full latency. SmartSales gap is visibly wider.
    """
    fig, axes = plt.subplots(1, 3, figsize=(14, 5), sharey=True)

    for ax, cat in zip(axes, SINGLE_AGENT_CATS):
        b_by_name = {}
        for r in runs[BASELINE_VERSION].get(cat, []):
            b_by_name[r['name']] = r
        f_by_name = {}
        for r in runs[FULL_VERSION].get(cat, []):
            # Take first occurrence if duplicates
            if r['name'] not in f_by_name:
                f_by_name[r['name']] = r

        common = sorted(set(b_by_name.keys()) & set(f_by_name.keys()))
        if not common:
            continue

        # Sort by full latency descending
        common.sort(key=lambda n: f_by_name[n]['latency_s'], reverse=True)

        y = np.arange(len(common))
        height = 0.35

        b_lats = [b_by_name[n]['latency_s'] for n in common]
        f_lats = [f_by_name[n]['latency_s'] for n in common]

        ax.barh(y - height/2, b_lats, height, label='Baseline',
                color='#AACCEE', edgecolor='white', linewidth=0.5)
        ax.barh(y + height/2, f_lats, height, label='Full',
                color='#EE6677', edgecolor='white', linewidth=0.5)

        # Short labels
        labels = [n.replace(f'_{cat}_', ' ').replace('tc', 'Q') for n in common]
        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontsize=7)
        ax.invert_yaxis()
        ax.set_xlabel("Latency (s)")
        ax.set_title(AGENT_LABELS[cat])

        if ax == axes[0]:
            ax.legend(loc='lower right', fontsize=8)

        # Annotate average delta
        avg_delta = np.mean([f - b for f, b in zip(f_lats, b_lats)])
        ax.text(0.97, 0.03, f'gem. $\\Delta$: +{avg_delta:.1f}s',
                transform=ax.transAxes, ha='right', va='bottom',
                fontsize=9, fontweight='bold',
                bbox=dict(boxstyle='round,pad=0.3', facecolor='white',
                          edgecolor='#CC3333', alpha=0.9),
                color='#CC3333')

    fig.suptitle("Baseline vs. full latency per query (single-agent categorieën)",
                 fontsize=12, y=1.02)
    fig.tight_layout()
    fig.savefig(output / "matched_query_comparison.png")
    plt.close(fig)


# ── Figure 5: SmartSales sequential execution comparison ──────────────────────

def plot_sequential_execution(runs: dict, output: Path):
    """
    For matched SmartSales queries: compare LLM turns and tool calls
    between baseline and full. Shows that tool calls are similar but
    LLM turns explode in the full version (= sequential execution).
    """
    b_by_name = {r['name']: r for r in runs[BASELINE_VERSION].get('smartsales', [])}
    f_by_name = {}
    for r in runs[FULL_VERSION].get('smartsales', []):
        if r['name'] not in f_by_name:
            f_by_name[r['name']] = r

    common = sorted(set(b_by_name.keys()) & set(f_by_name.keys()))
    # Sort by full LLM turns descending
    common.sort(key=lambda n: f_by_name[n]['llm_turns'], reverse=True)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 6), sharey=True)

    y = np.arange(len(common))
    height = 0.35
    labels = [n.replace('_smartsales_', ' ').replace('tc', 'Q') for n in common]

    # -- Left panel: LLM turns --
    b_turns = [b_by_name[n]['llm_turns'] for n in common]
    f_turns = [f_by_name[n]['llm_turns'] for n in common]

    ax1.barh(y - height/2, b_turns, height, label='Baseline',
             color='#AACCEE', edgecolor='white', linewidth=0.5)
    ax1.barh(y + height/2, f_turns, height, label='Full',
             color='#EE6677', edgecolor='white', linewidth=0.5)

    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=8)
    ax1.invert_yaxis()
    ax1.set_xlabel("Aantal LLM-beurten")
    ax1.set_title("LLM-beurten per query")
    ax1.legend(loc='lower right', fontsize=9)

    # Annotate averages
    ax1.axvline(np.mean(b_turns), color='#4477AA', linestyle='--',
                linewidth=1, alpha=0.6)
    ax1.axvline(np.mean(f_turns), color='#CC3333', linestyle='--',
                linewidth=1, alpha=0.6)

    # -- Right panel: Tool calls --
    b_tc = [b_by_name[n]['tool_calls_total'] for n in common]
    f_tc = [f_by_name[n]['tool_calls_total'] for n in common]

    ax2.barh(y - height/2, b_tc, height, label='Baseline',
             color='#AACCEE', edgecolor='white', linewidth=0.5)
    ax2.barh(y + height/2, f_tc, height, label='Full',
             color='#EE6677', edgecolor='white', linewidth=0.5)

    ax2.invert_yaxis()
    ax2.set_xlabel("Aantal tool calls")
    ax2.set_title("Tool calls per query")
    ax2.legend(loc='lower right', fontsize=9)

    # Clip x-axes and annotate outliers
    max_turns_display = 12
    max_tc_display = 12

    ax1.set_xlim(0, max_turns_display)
    ax2.set_xlim(0, max_tc_display)

    # Annotate clipped bars
    for i, n in enumerate(common):
        ft = f_by_name[n]['llm_turns']
        if ft > max_turns_display:
            ax1.text(max_turns_display - 0.2, i + height/2,
                     f' {int(ft)}', va='center', ha='right',
                     fontsize=7, fontweight='bold', color='#CC3333')
        bt = b_by_name[n]['tool_calls_total']
        ft_tc = f_by_name[n]['tool_calls_total']
        if bt > max_tc_display:
            ax2.text(max_tc_display - 0.2, i - height/2,
                     f' {int(bt)}', va='center', ha='right',
                     fontsize=7, fontweight='bold', color='#4477AA')
        if ft_tc > max_tc_display:
            ax2.text(max_tc_display - 0.2, i + height/2,
                     f' {int(ft_tc)}', va='center', ha='right',
                     fontsize=7, fontweight='bold', color='#CC3333')

    fig.suptitle("SmartSales: uitvoeringsmodel baseline vs. full", fontsize=12)
    fig.tight_layout()
    fig.savefig(output / "ss_sequential_execution.png")
    plt.close(fig)


# ── Summary table ─────────────────────────────────────────────────────────────

def print_summary(runs: dict, phase_data: dict, step_data: dict):
    print("\n" + "=" * 100)
    print("CROSS-AGENT LATENCY GAP ANALYSIS")
    print("=" * 100)

    print(f"\n{'Agent':<12} {'B lat':>7} {'F lat':>7} {'Delta':>7} "
          f"{'B TC':>5} {'F TC':>5} {'B turns':>8} {'F turns':>8} "
          f"{'s/call':>7} {'Overhead':>9}")
    print("-" * 90)

    for cat in SINGLE_AGENT_CATS:
        b_runs = runs[BASELINE_VERSION].get(cat, [])
        f_runs = runs[FULL_VERSION].get(cat, [])

        b_lat = np.mean([r['latency_s'] for r in b_runs]) if b_runs else 0
        f_lat = np.mean([r['latency_s'] for r in f_runs]) if f_runs else 0
        b_tc = np.mean([r['tool_calls_total'] for r in b_runs]) if b_runs else 0
        f_tc = np.mean([r['tool_calls_total'] for r in f_runs]) if f_runs else 0
        b_turns = np.mean([r['llm_turns'] for r in b_runs]) if b_runs else 0
        f_turns = np.mean([r['llm_turns'] for r in f_runs]) if f_runs else 0

        # Per-call latency
        sd = step_data.get(cat, {})
        total_lat = sum(sd.get("step_latencies", []))
        total_tc = sum(sd.get("tool_calls", []))
        pcl = total_lat / total_tc if total_tc > 0 else 0

        # Plan + synthesize overhead
        pd = phase_data.get(cat, {"plan": [], "synthesize": []})
        overhead = (np.mean(pd["plan"]) if pd["plan"] else 0) + \
                   (np.mean(pd["synthesize"]) if pd["synthesize"] else 0)

        print(f"{AGENT_LABELS[cat]:<12} {b_lat:>6.1f}s {f_lat:>6.1f}s "
              f"{f_lat - b_lat:>+6.1f}s {b_tc:>5.1f} {f_tc:>5.1f} "
              f"{b_turns:>7.1f} {f_turns:>7.1f} {pcl:>6.1f}s {overhead:>8.1f}s")

    print("\nKey insight: de gap schaalt met de per-call API-latency.")
    print("Bij 33s/call (SmartSales) kost stapsgewijs redeneren ~36s extra.")
    print("Bij  6s/call (Salesforce) kost dezelfde overhead slechts ~2s extra.")


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading single-agent runs from MLflow...")
    runs, phase_data, step_data = load_single_agent_runs()

    for cat in SINGLE_AGENT_CATS:
        b_n = len(runs[BASELINE_VERSION].get(cat, []))
        f_n = len(runs[FULL_VERSION].get(cat, []))
        print(f"  {cat}: baseline={b_n}, full={f_n}")

    print("\nGenerating plots...")

    plot_cross_agent_delta(runs, step_data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'cross_agent_delta.png'}")

    plot_phase_breakdown_agents(phase_data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'phase_breakdown_agents.png'}")

    plot_sequential_penalty(runs, step_data, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'sequential_penalty.png'}")

    plot_matched_queries(runs, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'matched_query_comparison.png'}")

    plot_sequential_execution(runs, OUTPUT_DIR)
    print(f"  Saved: {OUTPUT_DIR / 'ss_sequential_execution.png'}")

    print_summary(runs, phase_data, step_data)

"""08_sequential_execution.py - Schematic timeline comparing baseline vs full execution.

Shows the internal structure of agent execution for representative SmartSales
queries: LLM inference blocks vs API/tool-call blocks, to illustrate that
both versions execute tool calls sequentially, but the full version adds
LLM reasoning between each call.

Usage:
    python eval/scripts_for_thesis_plots/08_sequential_execution.py
"""

import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
from pathlib import Path

OUTPUT_DIR = Path("eval/scripts_for_thesis_plots/output/8_sequential_execution")

# ── Colors ────────────────────────────────────────────────────────────────────

C_LLM = "#6366f1"       # indigo - LLM inference
C_API = "#f59e0b"       # amber - API/tool call
C_PLAN = "#8b5cf6"      # purple - planning phase
C_SYNTH = "#a78bfa"     # light purple - synthesis phase
C_BG_BASE = "#f0f4ff"   # light blue bg
C_BG_FULL = "#fef3f2"   # light red bg


# ── Data from MLflow runs ────────────────────────────────────────────────────
#
# Reconstructed from routing traces + phase timings.
# We know total step time, n_turns, n_tc. We estimate the split:
#   total = n_turns * llm_time + n_tc * api_time
# where api_time is estimated from baseline (fewer LLM turns → cleaner signal).

QUERIES = [
    {
        "label": "tc01 - 'List SmartSales locations' (1 tool call) - 22s vs 31s",
        "baseline": {
            "total": 22.0,
            # 1 turn, 1 tc: inv_lat=15.0s. Orchestrator overhead = 22-15 = 7s
            # Estimate: LLM ~2s (read task + generate call + read result + answer), API ~13s
            "blocks": [
                ("LLM", 2.0), ("Tool call\nlist_locations", 13.0),
            ],
            "inv_lat": 15.0,
        },
        "full": {
            "total": 31.2,
            # plan=2.2, step: 2 turns, 1 tc, lat=26.4s, synth=2.5
            # Estimate: Turn 1 LLM ~5s + API ~13s + Turn 2 LLM ~8.4s (process result)
            "blocks": [
                ("Plan", 2.2),
                ("LLM", 5.0), ("Tool call\nlist_locations", 13.0), ("LLM", 8.4),
                ("Synth", 2.5),
            ],
            "inv_lat": 26.4,
        },
    },
    {
        "label": "tc08 - 'List all catalog items sorted by name' (2 tool calls) - 10s vs 35s",
        "baseline": {
            "total": 10.4,
            # 1 turn, 2 tc, inv_lat=7.1s. Orch overhead = 3.3s
            # Estimate: LLM ~1s, API1 ~3s, API2 ~3s (sequential, 2x3=6, +1=7)
            "blocks": [
                ("LLM", 1.0), ("Tool call\nlist_catalog_items", 3.0), ("Tool call\nlist_catalog_items", 3.0),
            ],
            "inv_lat": 7.1,
        },
        "full": {
            "total": 34.6,
            # plan=2.7, step: 3 turns, 2 tc, lat=26.1s, synth=5.6
            # total_llm = 26.1 - 6 = ~20s over 3 turns ≈ 6.7s/turn
            # Turn 1: LLM reads task, calls list_catalog_items
            # Turn 2: LLM reads result, calls list_catalog_items again (next page?)
            # Turn 3: LLM reads result, generates answer
            "blocks": [
                ("Plan", 2.7),
                ("LLM", 5.0), ("Tool call\nlist_catalog_items", 3.0),
                ("LLM", 7.5), ("Tool call\nlist_catalog_items", 3.0),
                ("LLM", 7.5),
                ("Synth", 5.6),
            ],
            "inv_lat": 26.1,
        },
    },
    {
        "label": "tc17 - 'List all approbation statuses' (paginering: 11 vs 40 calls) - 52s vs 130s",
        "baseline": {
            "total": 52.0,
            # 1 turn, 11 tc, inv_lat=47.3s → 4.3s/call sequential
            # Estimate: LLM ~2s + 11 × API ~4.1s = 47.1 ≈ 47.3
            "blocks": [
                ("LLM", 2.0),
            ] + [("Tool call", 4.1)] * 11,
            "inv_lat": 47.3,
        },
        "full": {
            "total": 129.8,
            # plan=2.3, step: 41 turns, 40 tc, lat=122.2s, synth=4.7
            # 122.2s / 40 calls = 3.1s/call. With 41 turns: 1 extra LLM turn (final)
            # Each cycle: LLM ~0.5s + API ~2.6s ≈ 3.1s. Final LLM turn ~2s
            "blocks": [
                ("Plan", 2.3),
            ] + [("LLM", 0.5), ("Tool call", 2.6)] * 40 + [
                ("LLM", 2.0),
                ("Synth", 4.7),
            ],
            "inv_lat": 122.2,
        },
    },
]

# ── Cross-agent comparison data (2-TC queries per agent) ─────────────────────

CROSS_AGENT = [
    {
        "label": "Graph tc04 - 'What does my most recent email say?' (2 tool calls) - 14s vs 25s",
        "baseline": {
            "total": 13.8,
            # 1 turn, 2 tc, inv_lat=8.7s. LLM ~2.0, list_email ~3.0, read_email ~3.7
            "blocks": [
                ("LLM", 2.0), ("Tool call\nlist_email", 3.0), ("Tool call\nread_email", 3.7),
            ],
            "inv_lat": 8.7,
        },
        "full": {
            "total": 24.6,
            # plan=2.3, 3 turns, 2 tc, inv_lat=13.7, synth=8.4
            # LLM = 13.7 - 6.7 = 7.0 over 3 turns
            "blocks": [
                ("Plan", 2.3),
                ("LLM", 2.3), ("Tool call\nlist_email", 3.0),
                ("LLM", 2.3), ("Tool call\nread_email", 3.7),
                ("LLM", 2.4),
                ("Synth", 8.4),
            ],
            "inv_lat": 13.7,
        },
    },
    {
        "label": "Salesforce tc20 - 'Find accounts in France + contacts' (2 tool calls) - 9s vs 15s",
        "baseline": {
            "total": 8.6,
            # 1 turn, 2 tc, inv_lat=5.7. LLM ~1.0, find_accounts ~2.3, find_contacts ~2.4
            "blocks": [
                ("LLM", 1.0), ("Tool call\nfind_accounts", 2.3), ("Tool call\nfind_contacts", 2.4),
            ],
            "inv_lat": 5.7,
        },
        "full": {
            "total": 15.2,
            # plan=2.4, 3 turns, 2 tc, inv_lat=9.6, synth=3.1
            # LLM = 9.6 - 4.7 = 4.9 over 3 turns
            "blocks": [
                ("Plan", 2.4),
                ("LLM", 1.6), ("Tool call\nfind_accounts", 2.3),
                ("LLM", 1.6), ("Tool call\nfind_contacts", 2.4),
                ("LLM", 1.6),
                ("Synth", 3.1),
            ],
            "inv_lat": 9.6,
        },
    },
    {
        "label": "SmartSales tc08 - 'List catalog items sorted by name' (2 tool calls) - 10s vs 35s",
        "baseline": {
            "total": 10.4,
            "blocks": [
                ("LLM", 1.0), ("Tool call\nlist_catalog_items", 3.0), ("Tool call\nlist_catalog_items", 3.0),
            ],
            "inv_lat": 7.1,
        },
        "full": {
            "total": 34.6,
            "blocks": [
                ("Plan", 2.7),
                ("LLM", 5.0), ("Tool call\nlist_catalog_items", 3.0),
                ("LLM", 7.5), ("Tool call\nlist_catalog_items", 3.0),
                ("LLM", 7.5),
                ("Synth", 5.6),
            ],
            "inv_lat": 26.1,
        },
    },
]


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
    })


def _block_color(label):
    if label.startswith("Plan"):
        return C_PLAN
    elif label.startswith("Synth"):
        return C_SYNTH
    elif label.startswith("Tool call") or label.startswith("API"):
        return C_API
    else:
        return C_LLM


# ── Figure 1: Side-by-side timelines for tc01 and tc08 ──────────────────────

def plot_timelines(queries, output: Path):
    """One figure with all queries, each showing baseline vs full."""
    n_queries = len(queries)
    fig, axes = plt.subplots(n_queries, 1, figsize=(14, 2.8 * n_queries + 0.5))
    if n_queries == 1:
        axes = [axes]

    bar_h = 0.5
    y_base = 1.2
    y_full = 0.0

    for ax, qdata in zip(axes, queries):
        ax.set_facecolor("white")

        for version, y, bg_color, label_prefix in [
            ("baseline", y_base, C_BG_BASE, "Baseline"),
            ("full", y_full, C_BG_FULL, "Full"),
        ]:
            blocks = qdata[version]["blocks"]
            t = 0.0
            for blabel, dur in blocks:
                color = _block_color(blabel)
                ax.barh(y, dur, left=t, height=bar_h,
                        color=color, edgecolor="white", linewidth=0.8,
                        zorder=3)
                # Label blocks — adapt font to width
                display = blabel.split("\n")[0]
                if dur >= 2.5:
                    ax.text(t + dur / 2, y, display,
                            ha="center", va="center",
                            fontsize=7, color="white", fontweight="bold",
                            zorder=4)
                elif dur >= 0.8:
                    ax.text(t + dur / 2, y, display,
                            ha="center", va="center",
                            fontsize=5, color="white", fontweight="bold",
                            zorder=4)
                t += dur

            total = qdata[version]["total"]
            ax.text(t + 1.5, y, f"{total:.0f}s totaal",
                    ha="left", va="center", fontsize=9,
                    fontweight="bold", color="#333")
            ax.text(-1.5, y, label_prefix,
                    ha="right", va="center", fontsize=10,
                    fontweight="bold", color="#555")

        # Query label
        ax.set_title(qdata["label"], fontsize=10, loc="left", pad=8)

        ax.set_yticks([])
        ax.set_xlabel("Tijd (s)")
        ax.set_xlim(-2, None)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(False)
        ax.grid(axis="x", alpha=0.3, linestyle="--")

    # Legend
    patches = [
        mpatches.Patch(color=C_PLAN, label="Planning"),
        mpatches.Patch(color=C_LLM, label="LLM-inferentie"),
        mpatches.Patch(color=C_API, label="Tool call"),
        mpatches.Patch(color=C_SYNTH, label="Synthese"),
    ]
    fig.legend(handles=patches, loc="upper center", ncol=4,
               framealpha=0.9, bbox_to_anchor=(0.5, 1.02))

    fig.tight_layout()
    fig.subplots_adjust(top=0.92, hspace=0.55)
    fig.savefig(output / "sequential_timeline.png")
    print(f"  Saved: {output / 'sequential_timeline.png'}")
    plt.close(fig)


# ── Figure 2: Zoomed-in comparison for tc08 only (thesis figure) ─────────

def plot_tc08_detail(queries, output: Path):
    """Clean comparison of tc08 for thesis: shows the LLM overhead clearly."""
    qdata = queries[1]  # tc08

    fig, ax = plt.subplots(figsize=(12, 3))

    bar_h = 0.6
    y_base = 1.4
    y_full = 0.0

    for version, y, label_prefix in [
        ("baseline", y_base, "Baseline"),
        ("full", y_full, "Full"),
    ]:
        blocks = qdata[version]["blocks"]
        t = 0.0
        for blabel, dur in blocks:
            color = _block_color(blabel)
            ax.barh(y, dur, left=t, height=bar_h,
                    color=color, edgecolor="white", linewidth=1.0,
                    zorder=3)
            # Label — adapt to block width
            display = blabel.replace("\n", " ")
            if dur >= 4.0:
                ax.text(t + dur / 2, y, f"{display}\n{dur:.1f}s",
                        ha="center", va="center",
                        fontsize=8, color="white", fontweight="bold",
                        zorder=4)
            elif dur >= 2.0:
                # Short label: just duration
                ax.text(t + dur / 2, y, f"{dur:.0f}s",
                        ha="center", va="center",
                        fontsize=7, color="white", fontweight="bold",
                        zorder=4)
            t += dur

        total = qdata[version]["total"]
        ax.text(t + 0.8, y, f"= {total:.0f}s",
                ha="left", va="center", fontsize=11,
                fontweight="bold", color="#333")
        ax.text(-0.8, y, label_prefix,
                ha="right", va="center", fontsize=11,
                fontweight="bold", color="#555")

    # Braces / annotations showing the difference
    # API time is the same in both
    ax.annotate("", xy=(34, -0.8), xytext=(7, -0.8),
                arrowprops=dict(arrowstyle="<->", color="#666", lw=1.5))
    ax.text(20.5, -1.1, "Extra LLM-inferentie tussen tool calls (+20s)",
            ha="center", fontsize=9, color="#666", style="italic")

    ax.set_yticks([])
    ax.set_xlabel("Tijd (s)")
    ax.set_title("tc08: List all catalog items sorted by name - 2 tool calls, zelfde werk",
                 fontsize=11, loc="left")
    ax.set_xlim(-1, 42)
    ax.set_ylim(-1.5, 2.2)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.grid(axis="x", alpha=0.3, linestyle="--")

    patches = [
        mpatches.Patch(color=C_PLAN, label="Planning"),
        mpatches.Patch(color=C_LLM, label="LLM-inferentie"),
        mpatches.Patch(color=C_API, label="Tool call"),
        mpatches.Patch(color=C_SYNTH, label="Synthese"),
    ]
    ax.legend(handles=patches, loc="upper right", framealpha=0.9, ncol=4)

    fig.tight_layout()
    fig.savefig(output / "tc08_detail.png")
    print(f"  Saved: {output / 'tc08_detail.png'}")
    plt.close(fig)


# ── Figure 3: tc17 extreme case (pagination) ────────────────────────────────

def plot_tc17_summary(queries, output: Path):
    """Summarized version of tc17 - too many blocks for individual labels."""
    qdata = queries[2]  # tc17

    fig, ax = plt.subplots(figsize=(14, 3))

    bar_h = 0.6
    y_base = 1.4
    y_full = 0.0

    for version, y, label_prefix in [
        ("baseline", y_base, "Baseline"),
        ("full", y_full, "Full"),
    ]:
        blocks = qdata[version]["blocks"]
        t = 0.0
        for blabel, dur in blocks:
            color = _block_color(blabel)
            ax.barh(y, dur, left=t, height=bar_h,
                    color=color, edgecolor="white", linewidth=0.3,
                    zorder=3)
            t += dur

        total = qdata[version]["total"]
        n_tc = sum(1 for b, _ in blocks if b.startswith("Tool call"))
        n_llm = sum(1 for b, _ in blocks if b.startswith("LLM"))
        api_total = sum(d for b, d in blocks if b.startswith("Tool call"))
        llm_total = sum(d for b, d in blocks if b.startswith("LLM"))

        ax.text(t + 1.5, y,
                f"= {total:.0f}s\n({n_tc} tool calls: {api_total:.0f}s, {n_llm} LLM: {llm_total:.0f}s)",
                ha="left", va="center", fontsize=9,
                fontweight="bold", color="#333")
        ax.text(-1.5, y, label_prefix,
                ha="right", va="center", fontsize=11,
                fontweight="bold", color="#555")

    ax.set_yticks([])
    ax.set_xlabel("Tijd (s)")
    ax.set_title("tc17: List all approbation statuses - paginering (11 vs 40 tool calls)",
                 fontsize=11, loc="left")
    ax.set_xlim(-2, 175)
    ax.set_ylim(-0.8, 2.2)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(False)
    ax.grid(axis="x", alpha=0.3, linestyle="--")

    patches = [
        mpatches.Patch(color=C_PLAN, label="Planning"),
        mpatches.Patch(color=C_LLM, label="LLM-inferentie"),
        mpatches.Patch(color=C_API, label="Tool call"),
        mpatches.Patch(color=C_SYNTH, label="Synthese"),
    ]
    ax.legend(handles=patches, loc="upper right", framealpha=0.9, ncol=4)

    fig.tight_layout()
    fig.savefig(output / "tc17_pagination.png")
    print(f"  Saved: {output / 'tc17_pagination.png'}")
    plt.close(fig)


# ── Figure 4: Cross-agent comparison (2-TC queries) ─────────────────────────

def plot_cross_agent(queries, output: Path):
    """Compare 2-TC queries across all 3 agents: same structure, different overhead."""
    n_queries = len(queries)
    fig, axes = plt.subplots(n_queries, 1, figsize=(14, 2.8 * n_queries + 0.5))
    if n_queries == 1:
        axes = [axes]

    bar_h = 0.5
    y_base = 1.2
    y_full = 0.0

    for ax, qdata in zip(axes, queries):
        ax.set_facecolor("white")

        for version, y, label_prefix in [
            ("baseline", y_base, "Baseline"),
            ("full", y_full, "Full"),
        ]:
            blocks = qdata[version]["blocks"]
            t = 0.0
            for blabel, dur in blocks:
                color = _block_color(blabel)
                ax.barh(y, dur, left=t, height=bar_h,
                        color=color, edgecolor="white", linewidth=0.8,
                        zorder=3)
                # Label blocks — adapt font to width
                display = blabel.split("\n")[0]
                if dur >= 2.5:
                    ax.text(t + dur / 2, y, display,
                            ha="center", va="center",
                            fontsize=7, color="white", fontweight="bold",
                            zorder=4)
                elif dur >= 0.8:
                    ax.text(t + dur / 2, y, display,
                            ha="center", va="center",
                            fontsize=5, color="white", fontweight="bold",
                            zorder=4)
                t += dur

            total = qdata[version]["total"]
            ax.text(t + 1.0, y, f"{total:.0f}s totaal",
                    ha="left", va="center", fontsize=9,
                    fontweight="bold", color="#333")
            ax.text(-1.0, y, label_prefix,
                    ha="right", va="center", fontsize=10,
                    fontweight="bold", color="#555")

        # Query label
        ax.set_title(qdata["label"], fontsize=10, loc="left", pad=8)

        ax.set_yticks([])
        ax.set_xlabel("Tijd (s)")
        ax.set_xlim(-1.5, None)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(False)
        ax.grid(axis="x", alpha=0.3, linestyle="--")

    # Legend
    patches = [
        mpatches.Patch(color=C_PLAN, label="Planning"),
        mpatches.Patch(color=C_LLM, label="LLM-inferentie"),
        mpatches.Patch(color=C_API, label="Tool call"),
        mpatches.Patch(color=C_SYNTH, label="Synthese"),
    ]
    fig.legend(handles=patches, loc="upper center", ncol=4,
               framealpha=0.9, bbox_to_anchor=(0.5, 1.02))

    fig.tight_layout()
    fig.subplots_adjust(top=0.92, hspace=0.55)
    fig.savefig(output / "cross_agent_2tc.png")
    print(f"  Saved: {output / 'cross_agent_2tc.png'}")
    plt.close(fig)


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Generating sequential execution timelines...")
    plot_timelines(QUERIES, OUTPUT_DIR)
    plot_tc08_detail(QUERIES, OUTPUT_DIR)
    plot_tc17_summary(QUERIES, OUTPUT_DIR)
    plot_cross_agent(CROSS_AGENT, OUTPUT_DIR)
    print("Done.")

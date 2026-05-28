"""06_scalability.py — Thesis plots for scalability / load test results.

Generates five figures:
  1. Bar chart: latency vs configured users (scaling sweep, loops=1)
     with annotations showing actual peak concurrent threads.
  2. Timeline: 50 concurrent users (loops=10) — scatter + rolling avg + threads.
  3. Box plot: response time per query category under load (50 concurrent).
  4. Timeline: 100 concurrent users (loops=10) — scatter + rolling avg + threads.
  5. Error analysis: SmartSales step errors per thread bucket + timeline.

Usage:
    python eval/scripts_for_thesis_plots/06_scalability.py
"""

import re
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

JMETER_DIR = Path(__file__).parent.parent / "jmeter"
OUTPUT_DIR = Path(__file__).parent / "output" / "6_scalability"

CATEGORY_LABELS = {
    "graph":        "Graph",
    "salesforce":   "Salesforce",
    "smartsales":   "SmartSales",
    "onedrive-rag": "OneDrive RAG",
    "cross-system": "Cross-system",
}

CATEGORY_ORDER = ["cross-system", "smartsales", "graph", "salesforce", "onedrive-rag"]

COLORS = {
    "avg":    "#4477AA",
    "median": "#228833",
    "p95":    "#EE6677",
    "p99":    "#CC3311",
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

def _load_jtl(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    chat = df[df["label"] == "SSE Chat Request"].copy()
    chat["elapsed_s"] = chat["elapsed"] / 1000
    return chat


def _load_scaling_sweep() -> pd.DataFrame:
    """Load loops=1 runs (results_10..results_100) — NOT the concurrent one."""
    rows = []
    for f in sorted(JMETER_DIR.glob("results_*.jtl")):
        if "concurrent" in f.name or "small" in f.name or "debug" in f.name or "responses" in f.name:
            continue
        m = re.search(r"results_(\d+)", f.name)
        if not m:
            continue
        configured_users = int(m.group(1))
        chat = _load_jtl(f)
        if chat.empty:
            continue
        success = chat[chat["success"] == True]
        elapsed = success["elapsed_s"]
        rows.append({
            "configured_users": configured_users,
            "peak_threads": int(chat["allThreads"].max()),
            "n_requests": len(success),
            "avg": elapsed.mean(),
            "median": elapsed.median(),
            "p95": elapsed.quantile(0.95),
            "p99": elapsed.quantile(0.99),
            "error_pct": (chat["success"] == False).sum() / len(chat) * 100,
        })
    return pd.DataFrame(rows).sort_values("configured_users")


# ── Figure 1: Scaling sweep ──────────────────────────────────────────────────

def plot_scaling_sweep(output: Path):
    df = _load_scaling_sweep()
    if df.empty:
        print("  No scaling sweep data found.")
        return

    x = np.arange(len(df))
    labels = [str(u) for u in df["configured_users"]]

    fig, ax = plt.subplots(figsize=(10, 5.5))

    bar_w = 0.22
    bars_avg = ax.bar(x - bar_w, df["avg"], bar_w, label="Gemiddelde",
                      color=COLORS["avg"], edgecolor="white", linewidth=0.5, zorder=3)
    bars_med = ax.bar(x, df["median"], bar_w, label="Mediaan (p50)",
                      color=COLORS["median"], edgecolor="white", linewidth=0.5, zorder=3)
    bars_p95 = ax.bar(x + bar_w, df["p95"], bar_w, label="p95",
                      color=COLORS["p95"], edgecolor="white", linewidth=0.5, zorder=3)

    # Annotate with actual peak threads
    for i, (_, row) in enumerate(df.iterrows()):
        ax.text(i, max(row["avg"], row["median"], row["p95"]) + 2,
                f"piek: {row['peak_threads']}",
                ha="center", va="bottom", fontsize=7.5, fontstyle="italic",
                color="#666666")

    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_xlabel("Geconfigureerd aantal gebruikers (loops=1)")
    ax.set_ylabel("Responstijd (s)")
    ax.set_title("Responstijd bij oplopend aantal gebruikers (scaling sweep)")
    ax.legend(loc="upper left", framealpha=0.9)
    ax.set_ylim(0, None)

    fig.tight_layout()
    fig.savefig(output / "scaling_sweep.png")
    plt.close(fig)
    print(f"  Saved: {output / 'scaling_sweep.png'}")


# ── Figure 2: 50 concurrent users timeline ───────────────────────────────────

def plot_concurrent_timeline(output: Path):
    path = JMETER_DIR / "results_50_concurrent_v4.jtl"
    if not path.exists():
        print("  results_50_concurrent_v4.jtl not found.")
        return

    df = pd.read_csv(path)
    chat = df[df["label"] == "SSE Chat Request"].copy()
    chat = chat[chat["success"] == True]
    if chat.empty:
        print("  No successful chat samples.")
        return

    t0 = df["timeStamp"].min()
    chat["time_min"] = (chat["timeStamp"] - t0) / 60_000
    chat["elapsed_s"] = chat["elapsed"] / 1000

    # Trim tail + sub-1s (token issues)
    cutoff = chat["time_min"].quantile(0.98)
    chat = chat[(chat["time_min"] <= cutoff) & (chat["elapsed_s"] > 1)]

    # Smooth active threads
    all_samples = df.copy()
    all_samples["time_min"] = (all_samples["timeStamp"] - t0) / 60_000
    all_samples = all_samples[all_samples["time_min"] <= cutoff]
    bins = np.arange(0, cutoff + 0.15, 0.15)
    all_samples["bin"] = pd.cut(all_samples["time_min"], bins=bins)
    threads_smooth = all_samples.groupby("bin", observed=True)["allThreads"].max()
    bin_centers = [(b.left + b.right) / 2 for b in threads_smooth.index]

    # Rolling average
    chat_sorted = chat.sort_values("time_min")
    chat_sorted["rolling_avg"] = chat_sorted["elapsed_s"].rolling(20, min_periods=5).mean()

    fig, ax1 = plt.subplots(figsize=(12, 5.5))

    ax1.scatter(chat_sorted["time_min"], chat_sorted["elapsed_s"], alpha=0.25, s=15,
                color="#90CAF9", label="Individuele requests", zorder=2)
    ax1.plot(chat_sorted["time_min"], chat_sorted["rolling_avg"], color="#1565C0",
             lw=2.5, label="Voortschrijdend gemiddelde (20 req)", zorder=3)
    ax1.set_xlabel("Tijd (minuten)")
    ax1.set_ylabel("Responstijd (s)", color="#1565C0")
    ax1.tick_params(axis="y", labelcolor="#1565C0")
    ax1.set_ylim(bottom=0)

    ax2 = ax1.twinx()
    ax2.fill_between(bin_centers, threads_smooth.values, alpha=0.08, color="#F44336")
    ax2.plot(bin_centers, threads_smooth.values, color="#F44336",
             alpha=0.8, lw=2, label="Actieve threads")
    ax2.set_ylabel("Actieve threads", color="#F44336")
    ax2.tick_params(axis="y", labelcolor="#F44336")
    ax2.set_ylim(0, 60)  # headroom above 50 so plateau is visible

    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper right", framealpha=0.9)

    n = len(chat)
    avg = chat["elapsed_s"].mean()
    p95 = chat["elapsed_s"].quantile(0.95)
    peak = int(all_samples["allThreads"].max())
    ax1.set_title(f"Tijdlijn bij {peak} gelijktijdige gebruikers — "
                  f"{n} requests, gem. {avg:.1f}s, p95 {p95:.1f}s")

    fig.tight_layout()
    fig.savefig(output / "concurrent_timeline.png")
    plt.close(fig)
    print(f"  Saved: {output / 'concurrent_timeline.png'}")


# ── Figure 3: Box plot per category under load ───────────────────────────────

def plot_category_boxplot(output: Path):
    path = JMETER_DIR / "results_50_concurrent_v4.jtl"
    prompts_csv = JMETER_DIR / "prompts.csv"
    if not path.exists() or not prompts_csv.exists():
        print("  Missing results_50_concurrent_v4.jtl or prompts.csv.")
        return

    chat = _load_jtl(path)
    pcsv = pd.read_csv(prompts_csv, sep="\t")
    cat_list = pcsv["category"].tolist()
    n_prompts = len(cat_list)

    chat_sorted = chat.sort_values(["threadName", "timeStamp"])
    chat_sorted["seq"] = chat_sorted.groupby("threadName").cumcount()
    chat_sorted["category"] = chat_sorted["seq"].apply(lambda i: cat_list[i % n_prompts])

    valid = chat_sorted[(chat_sorted["success"] == True) & (chat_sorted["elapsed_s"] > 1)]
    if valid.empty:
        print("  No valid samples for boxplot.")
        return

    # Order categories by median descending
    cats = [c for c in CATEGORY_ORDER if c in valid["category"].values]

    fig, ax = plt.subplots(figsize=(10, 5))

    data_by_cat = [valid[valid["category"] == c]["elapsed_s"].values for c in cats]
    cat_labels = [CATEGORY_LABELS.get(c, c) for c in cats]

    bp = ax.boxplot(data_by_cat, labels=cat_labels, patch_artist=True,
                    widths=0.5, showfliers=True,
                    flierprops=dict(marker="o", markersize=4, alpha=0.5))

    box_colors = ["#4477AA", "#EE6677", "#228833", "#66CCEE", "#CCBB44"]
    for patch, color in zip(bp["boxes"], box_colors[:len(cats)]):
        patch.set_facecolor(color)
        patch.set_alpha(0.6)

    # Add count + median annotation
    for i, c in enumerate(cats):
        vals = valid[valid["category"] == c]["elapsed_s"]
        ax.text(i + 1, vals.max() + 2,
                f"n={len(vals)}, med={vals.median():.0f}s",
                ha="center", va="bottom", fontsize=7.5)

    ax.set_ylabel("Responstijd (s)")
    ax.set_title("Verdeling van de responstijd per querycategorie onder belasting (50 gelijktijdige gebruikers)")
    ax.set_ylim(bottom=0)

    fig.tight_layout()
    fig.savefig(output / "category_boxplot_load.png")
    plt.close(fig)
    print(f"  Saved: {output / 'category_boxplot_load.png'}")


# ── Figure 4: 100 concurrent users timeline ──────────────────────────────────

def plot_concurrent_timeline_100(output: Path):
    path = JMETER_DIR / "results_100_concurrent_v6.jtl"
    if not path.exists():
        print("  results_100_concurrent_v6.jtl not found.")
        return

    df = pd.read_csv(path)
    chat = df[df["label"] == "SSE Chat Request"].copy()
    chat = chat[chat["success"] == True]
    if chat.empty:
        print("  No successful chat samples.")
        return

    t0 = df["timeStamp"].min()
    chat["time_min"] = (chat["timeStamp"] - t0) / 60_000
    chat["elapsed_s"] = chat["elapsed"] / 1000

    # Trim sub-1s (token issues) + tail
    chat = chat[chat["elapsed_s"] > 1]
    cutoff = chat["time_min"].quantile(0.98)
    chat = chat[chat["time_min"] <= cutoff]

    # Thread curve
    all_samples = df.copy()
    all_samples["time_min"] = (all_samples["timeStamp"] - t0) / 60_000
    all_samples = all_samples[all_samples["time_min"] <= cutoff]

    bins = np.arange(0, all_samples["time_min"].max() + 0.15, 0.15)
    all_samples["bin"] = pd.cut(all_samples["time_min"], bins=bins)
    threads_smooth = all_samples.groupby("bin", observed=True)["allThreads"].max()
    bin_centers = [(b.left + b.right) / 2 for b in threads_smooth.index]

    chat_sorted = chat.sort_values("time_min")
    chat_sorted["rolling_avg"] = chat_sorted["elapsed_s"].rolling(30, min_periods=5).mean()

    fig, ax1 = plt.subplots(figsize=(12, 5.5))

    ax1.scatter(chat_sorted["time_min"], chat_sorted["elapsed_s"], alpha=0.25, s=15,
                color="#90CAF9", label="Individuele requests", zorder=2)
    ax1.plot(chat_sorted["time_min"], chat_sorted["rolling_avg"], color="#1565C0",
             lw=2.5, label="Voortschrijdend gemiddelde (30 req)", zorder=3)
    ax1.set_xlabel("Tijd (minuten)")
    ax1.set_ylabel("Responstijd (s)", color="#1565C0")
    ax1.tick_params(axis="y", labelcolor="#1565C0")
    ax1.set_ylim(bottom=0)

    ax2 = ax1.twinx()
    ax2.fill_between(bin_centers, threads_smooth.values, alpha=0.08, color="#F44336")
    ax2.plot(bin_centers, threads_smooth.values, color="#F44336",
             alpha=0.8, lw=2, label="Actieve threads")
    ax2.set_ylabel("Actieve threads", color="#F44336")
    ax2.tick_params(axis="y", labelcolor="#F44336")
    ax2.set_ylim(0, 120)

    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper right", framealpha=0.9)

    n = len(chat)
    avg = chat["elapsed_s"].mean()
    p95 = chat["elapsed_s"].quantile(0.95)
    peak = int(all_samples["allThreads"].max())
    ax1.set_title(f"Tijdlijn bij {peak} gelijktijdige gebruikers — "
                  f"{n} requests, gem. {avg:.1f}s, p95 {p95:.1f}s")

    fig.tight_layout()
    fig.savefig(output / "concurrent_timeline_100.png")
    plt.close(fig)
    print(f"  Saved: {output / 'concurrent_timeline_100.png'}")


# ── Figure 5: SmartSales error analysis (100 concurrent) ─────────────────────

def plot_error_analysis_100(output: Path):
    jtl_path = JMETER_DIR / "results_100_concurrent_v6.jtl"
    xml_path = Path(__file__).parent.parent.parent / "results_responses.xml"
    if not jtl_path.exists() or not xml_path.exists():
        print("  Missing results_100_concurrent_v6.jtl or results_responses.xml.")
        return

    df = pd.read_csv(jtl_path)
    t0 = df["timeStamp"].min()

    with open(xml_path, "r", encoding="utf-8") as f:
        xml = f.read()

    samples = re.findall(
        r'<httpSample\s+t="(\d+)".*?ts="(\d+)".*?lb="SSE Chat Request".*?na="(\d+)".*?'
        r'<responseData.*?>(.*?)</responseData>',
        xml, re.DOTALL,
    )

    rows = []
    for elapsed_ms, ts, active_threads, body in samples:
        body_dec = body.replace("&quot;", '"')
        rows.append({
            "time_min": (int(ts) - t0) / 60_000,
            "active_threads": int(active_threads),
            "ss_error": "(smartsales) failed" in body_dec,
            "graph_error": "(graph) failed" in body_dec,
            "sf_error": "(salesforce) failed" in body_dec,
        })

    edf = pd.DataFrame(rows)
    if edf.empty:
        print("  No samples parsed from XML.")
        return

    bins = [0, 20, 40, 60, 80, 100, 110]
    edf["thread_bin"] = pd.cut(edf["active_threads"], bins=bins)
    summary = edf.groupby("thread_bin", observed=True).agg(
        total=("ss_error", "count"),
        ss_errors=("ss_error", "sum"),
        graph_errors=("graph_error", "sum"),
        sf_errors=("sf_error", "sum"),
    ).reset_index()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 5))

    # Left: absolute counts per thread bucket (stacked)
    x = range(len(summary))
    ax1.bar(x, summary["ss_errors"], color="#EE6677", alpha=0.7,
            edgecolor="white", label="SmartSales")
    ax1.bar(x, summary["graph_errors"], bottom=summary["ss_errors"],
            color="#4477AA", alpha=0.7, edgecolor="white", label="Graph")
    ax1.bar(x, summary["sf_errors"],
            bottom=summary["ss_errors"] + summary["graph_errors"],
            color="#228833", alpha=0.7, edgecolor="white", label="Salesforce")
    ax1.set_xticks(x)
    ax1.set_xticklabels([str(b) for b in summary["thread_bin"]], rotation=45)
    ax1.set_xlabel("Actieve threads (bereik)")
    ax1.set_ylabel("Aantal stepfouten")
    ax1.set_title("Aantal stepfouten per thread-bereik")
    ax1.legend(loc="upper left")
    for i, row in summary.iterrows():
        total_err = int(row["ss_errors"] + row["graph_errors"] + row["sf_errors"])
        if total_err > 0:
            ax1.text(i, total_err + 1, f"{total_err}\n(n={row['total']})",
                     ha="center", va="bottom", fontsize=8)

    # Right: timeline with errors highlighted
    clean = edf[~edf["ss_error"]]
    errors = edf[edf["ss_error"]]
    ax2.scatter(clean["time_min"], clean["active_threads"], alpha=0.3, s=10,
                color="#4477AA", label="Succesvol")
    ax2.scatter(errors["time_min"], errors["active_threads"], alpha=0.6, s=20,
                color="#CC3311", marker="x", label="SmartSales fout", zorder=3)
    ax2.set_xlabel("Tijd (minuten)")
    ax2.set_ylabel("Actieve threads")
    ax2.set_title("SmartSales-fouten op de tijdlijn")
    ax2.legend(loc="lower right")

    fig.tight_layout()
    fig.savefig(output / "smartsales_error_analysis.png")
    plt.close(fig)
    print(f"  Saved: {output / 'smartsales_error_analysis.png'}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Generating scaling sweep chart...")
    plot_scaling_sweep(OUTPUT_DIR)

    print("Generating 50-user concurrent timeline...")
    plot_concurrent_timeline(OUTPUT_DIR)

    print("Generating category boxplot...")
    plot_category_boxplot(OUTPUT_DIR)

    print("Generating 100-user concurrent timeline...")
    plot_concurrent_timeline_100(OUTPUT_DIR)

    print("Generating SmartSales error analysis...")
    plot_error_analysis_100(OUTPUT_DIR)


if __name__ == "__main__":
    main()

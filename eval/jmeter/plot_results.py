"""Plot JMeter load test results.

Usage:
    python plot_results.py                          # compare all results_*.jtl
    python plot_results.py results_50_concurrent.jtl # single-run timeline
"""
import re
import sys
import pandas as pd
import matplotlib.pyplot as plt
from pathlib import Path

RESULTS_DIR = Path(__file__).parent


def load_chat_data(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    return df[df["label"] == "SSE Chat Request"].copy()


def plot_single_run(path: Path):
    """Timeline chart for a single run: response time + active threads over time."""
    import numpy as np

    df = pd.read_csv(path)
    chat = df[df["label"] == "SSE Chat Request"].copy()
    chat = chat[chat["success"] == True]
    if chat.empty:
        print("No successful chat samples found.")
        return

    t0 = df["timeStamp"].min()
    chat["time_min"] = (chat["timeStamp"] - t0) / 60_000
    chat["elapsed_s"] = chat["elapsed"] / 1000

    # Trim: drop timeout tail + suspiciously fast responses (expired tokens)
    cutoff = chat["time_min"].quantile(0.98)
    chat = chat[(chat["time_min"] <= cutoff) & (chat["elapsed_s"] > 1)]

    # Smooth active threads: resample into 10s bins
    all_samples = df.copy()
    all_samples["time_min"] = (all_samples["timeStamp"] - t0) / 60_000
    all_samples = all_samples[all_samples["time_min"] <= cutoff]
    bins = np.arange(0, cutoff + 0.15, 0.15)  # ~9s bins
    all_samples["bin"] = pd.cut(all_samples["time_min"], bins=bins)
    threads_smooth = all_samples.groupby("bin", observed=True)["allThreads"].max()
    bin_centers = [(b.left + b.right) / 2 for b in threads_smooth.index]

    # Rolling avg response time (window of 20 samples)
    chat_sorted = chat.sort_values("time_min")
    chat_sorted["rolling_avg"] = chat_sorted["elapsed_s"].rolling(20, min_periods=5).mean()

    fig, ax1 = plt.subplots(figsize=(11, 6))

    # Response time scatter + rolling average
    ax1.scatter(chat_sorted["time_min"], chat_sorted["elapsed_s"], alpha=0.3, s=20,
                color="#90CAF9", label="Individual requests", zorder=2)
    ax1.plot(chat_sorted["time_min"], chat_sorted["rolling_avg"], color="#1565C0",
             lw=2.5, label="Rolling avg (20 req)", zorder=3)
    ax1.set_xlabel("Time (minutes)", fontsize=13)
    ax1.set_ylabel("Response Time (s)", fontsize=13, color="#1565C0")
    ax1.tick_params(axis="y", labelcolor="#1565C0")
    ax1.set_ylim(bottom=0)
    ax1.grid(True, alpha=0.2)

    # Active threads on secondary axis (smoothed)
    ax2 = ax1.twinx()
    ax2.fill_between(bin_centers, threads_smooth.values, alpha=0.15, color="#F44336")
    ax2.plot(bin_centers, threads_smooth.values, color="#F44336",
             alpha=0.8, lw=2, label="Active Threads")
    ax2.set_ylabel("Active Threads", fontsize=13, color="#F44336")
    ax2.tick_params(axis="y", labelcolor="#F44336")

    # Combined legend
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper right", fontsize=11)

    n = len(chat)
    avg = chat["elapsed_s"].mean()
    p95 = chat["elapsed_s"].quantile(0.95)
    peak = int(all_samples["allThreads"].max())
    ax1.set_title(f"{peak} Concurrent Users — {n} requests, avg {avg:.1f}s, p95 {p95:.1f}s",
                  fontsize=14)

    plt.tight_layout()
    out = path.with_suffix(".png")
    fig.savefig(out, dpi=150)
    print(f"Saved {out.name}")

    # ── Per-prompt breakdown ───────────────────────────────────────────
    # Map prompts to categories from prompts.csv
    prompts_csv = RESULTS_DIR / "prompts.csv"
    prompt_to_cat = {}
    if prompts_csv.exists():
        pcsv = pd.read_csv(prompts_csv, sep="\t")
        prompt_to_cat = dict(zip(pcsv["prompt"], pcsv["category"]))

    # Extract prompt from request body in full dataframe
    full_chat = pd.read_csv(path)
    full_chat = full_chat[full_chat["label"] == "SSE Chat Request"].copy()
    full_chat["elapsed_s"] = full_chat["elapsed"] / 1000

    def extract_prompt(url_or_body):
        """Try to extract message from request body stored in JTL."""
        s = str(url_or_body)
        m = re.search(r'"message"\s*:\s*"([^"]+)"', s)
        return m.group(1) if m else "unknown"

    # JTL doesn't store request body by default, but we can match by elapsed time
    # to the XML results. For now, just show top-N slowest requests.
    print(f"\n{'=' * 80}")
    print(f"Top 15 slowest requests:")
    print(f"{'-' * 80}")
    print(f"{'Time(s)':>8}  {'Success':>7}  {'Threads':>7}")
    print(f"{'-' * 80}")
    top = full_chat.nlargest(15, "elapsed")
    for _, r in top.iterrows():
        print(f"{r['elapsed_s']:>8.1f}  {str(r['success']):>7}  {r['allThreads']:>7}")
    print(f"{'=' * 80}")

    # ── Box plot per category ─────────────────────────────────────────
    # Map each chat sample to a prompt via thread-local CSV cycling:
    # each thread reads prompts in order, so we can assign by sequence per thread.
    prompts_csv = RESULTS_DIR / "prompts.csv"
    if prompts_csv.exists():
        pcsv = pd.read_csv(prompts_csv, sep="\t")
        prompt_list = pcsv["prompt"].tolist()
        cat_list = pcsv["category"].tolist()
        n_prompts = len(prompt_list)

        # Sort by thread name + timestamp to get per-thread order
        full_chat_sorted = full_chat.sort_values(["threadName", "timeStamp"])
        full_chat_sorted["seq"] = full_chat_sorted.groupby("threadName").cumcount()
        full_chat_sorted["category"] = full_chat_sorted["seq"].apply(lambda i: cat_list[i % n_prompts])
        full_chat_sorted["prompt"] = full_chat_sorted["seq"].apply(lambda i: prompt_list[i % n_prompts])

        # Filter successful + > 1s
        valid = full_chat_sorted[(full_chat_sorted["success"] == True) & (full_chat_sorted["elapsed_s"] > 1)]

        if not valid.empty:
            # Summary table
            print(f"\n{'=' * 80}")
            print("Response time per category:")
            print(f"{'-' * 80}")
            grp = valid.groupby("category")["elapsed_s"]
            summary = grp.agg(["count", "mean", "median"]).sort_values("mean", ascending=False)
            summary.columns = ["Count", "Avg(s)", "Median(s)"]
            print(summary.to_string())
            print(f"{'=' * 80}")

            # Box plot
            fig2, ax3 = plt.subplots(figsize=(10, 5))
            order = summary.index.tolist()
            valid["category"] = pd.Categorical(valid["category"], categories=order, ordered=True)
            valid.boxplot(column="elapsed_s", by="category", ax=ax3, grid=False)
            ax3.set_xlabel("Query Category", fontsize=13)
            ax3.set_ylabel("Response Time (s)", fontsize=13)
            ax3.set_title("Response Time by Query Category", fontsize=14)
            plt.suptitle("")
            plt.tight_layout()
            fig2.savefig(RESULTS_DIR / "chart_latency_per_category.png", dpi=150)
            print(f"Saved chart_latency_per_category.png")

    plt.show()


def plot_comparison():
    """Compare latency across multiple runs (results_*.jtl)."""
    rows = []
    for f in sorted(RESULTS_DIR.glob("results_*.jtl")):
        m = re.search(r"results_(\d+)", f.name)
        if not m:
            continue
        users = int(m.group(1))
        chat = load_chat_data(f)
        if chat.empty:
            continue
        elapsed = chat["elapsed"] / 1000
        rows.append({
            "users": users,
            "avg": elapsed.mean(),
            "median": elapsed.median(),
            "p95": elapsed.quantile(0.95),
            "p99": elapsed.quantile(0.99),
            "max": elapsed.max(),
            "error_pct": (chat["success"] == False).sum() / len(chat) * 100,
        })

    if not rows:
        print("No results_*.jtl files found.")
        return

    df = pd.DataFrame(rows).sort_values("users")
    print(df.to_string(index=False))

    fig, ax = plt.subplots(figsize=(9, 5.5))
    x = df["users"]
    ax.plot(x, df["avg"], "o-", color="#2196F3", lw=2, ms=8, label="Average")
    ax.plot(x, df["median"], "s--", color="#4CAF50", lw=2, ms=8, label="Median (p50)")
    ax.plot(x, df["p95"], "^--", color="#FF9800", lw=2, ms=8, label="p95")
    ax.plot(x, df["p99"], "d--", color="#F44336", lw=2, ms=8, label="p99")

    ax.set_xlabel("Concurrent Users", fontsize=13)
    ax.set_ylabel("Response Time (s)", fontsize=13)
    ax.set_title("Chat Latency vs. Concurrent Users", fontsize=15)
    ax.set_xticks(x)
    ax.legend(fontsize=11)
    ax.grid(True, alpha=0.3)
    ax.set_ylim(bottom=0)

    plt.tight_layout()
    fig.savefig(RESULTS_DIR / "chart_latency_vs_users.png", dpi=150)
    print("\nSaved chart_latency_vs_users.png")
    plt.show()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        plot_single_run(Path(sys.argv[1]))
    else:
        plot_comparison()

"""02_difficulty_scores.py — Thesis plot: scores per difficulty level.

Generates a grouped bar chart showing average LLM score per difficulty
(simple/medium/hard), grouped by system version, with 95% CI.

Usage:
    python eval/scripts_for_thesis_plots/02_difficulty_scores.py
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import mlflow
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from collections import defaultdict
from pathlib import Path

# ── Config ────────────────────────────────────────────────────────────────────

MLFLOW_DB = "sqlite:///mlflow.db"
EXPERIMENT = "graphxmaf-eval"
OUTPUT_DIR = Path(__file__).parent / "output" / "2_difficulty"

VERSIONS = {
    "baseline-full3":    "Baseline",
    "v5-dedup-prompts": "Full",
}

DIFFICULTY_ORDER = ["simple", "medium", "hard"]
DIFFICULTY_LABELS = {"simple": "Simple", "medium": "Medium", "hard": "Hard"}

# tc00_smartsales_simple duplicates to exclude
_SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

COLORS = ["#4477AA", "#EE6677"]

# ── Data loading ──────────────────────────────────────────────────────────────

def load_scores_by_difficulty() -> dict[str, dict[str, list[float]]]:
    """Return {version_tag: {difficulty: [llm_scores]}}."""
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    if exp is None:
        raise RuntimeError(f"Experiment '{EXPERIMENT}' not found in {MLFLOW_DB}")

    runs = client.search_runs(exp.experiment_id, max_results=5000)
    children = [r for r in runs if "mlflow.parentRunId" in r.data.tags]

    children = [r for r in children if r.info.run_id not in _SKIP_RUN_IDS]

    data: dict[str, dict[str, list[float]]] = {}
    for vtag in VERSIONS:
        diffs: dict[str, list[float]] = defaultdict(list)
        for r in children:
            if r.data.tags.get("version") != vtag:
                continue
            score = r.data.metrics.get("llm_score", 0)
            if score <= 0:
                continue
            diff = r.data.tags.get("difficulty", "unknown")
            diffs[diff].append(score)
        data[vtag] = dict(diffs)
    return data


# ── Plot helpers ──────────────────────────────────────────────────────────────

def _ci95(scores: list[float]) -> float:
    if len(scores) < 2:
        return 0.0
    return 1.96 * np.std(scores, ddof=1) / np.sqrt(len(scores))


def _setup_style():
    plt.rcParams.update({
        "font.family": "serif",
        "font.size": 10,
        "axes.titlesize": 12,
        "axes.labelsize": 11,
        "xtick.labelsize": 10,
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


# ── Figure: per-difficulty grouped bar chart ─────────────────────────────────

def plot_scores_per_difficulty(data: dict, output: Path):
    fig, ax = plt.subplots(figsize=(7, 5))

    vtags = list(VERSIONS.keys())
    diffs = DIFFICULTY_ORDER
    n_diffs = len(diffs)
    n_vers = len(vtags)
    bar_w = 0.35
    x = np.arange(n_diffs)

    for i, vtag in enumerate(vtags):
        means = []
        cis = []
        for d in diffs:
            scores = data[vtag].get(d, [])
            means.append(np.mean(scores) if scores else 0)
            cis.append(_ci95(scores))
        offset = (i - (n_vers - 1) / 2) * bar_w
        bars = ax.bar(
            x + offset, means, bar_w,
            yerr=cis, capsize=4,
            label=VERSIONS[vtag], color=COLORS[i], edgecolor="white",
            linewidth=0.5, zorder=3,
        )
        for bar, m in zip(bars, means):
            if m > 0:
                ax.text(
                    bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.1,
                    f"{m:.2f}", ha="center", va="bottom", fontsize=9,
                )

    ax.set_xticks(x)
    ax.set_xticklabels([DIFFICULTY_LABELS[d] for d in diffs])
    ax.set_ylabel("Gemiddelde LLM-score (1–5)")
    ax.set_ylim(0, 5.5)
    ax.yaxis.set_major_locator(mticker.MultipleLocator(1))
    ax.yaxis.set_minor_locator(mticker.MultipleLocator(0.5))
    ax.set_title("Antwoordkwaliteit per moeilijkheidsgraad en systeemversie")
    ax.legend(loc="upper right", framealpha=0.9)

    fig.tight_layout()
    fig.savefig(output / "scores_per_difficulty.png")
    plt.close(fig)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    _setup_style()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading MLflow data...")
    data = load_scores_by_difficulty()

    for vtag, label in VERSIONS.items():
        total = sum(len(s) for s in data[vtag].values())
        print(f"  {label}: {total} scored runs")
        for d in DIFFICULTY_ORDER:
            scores = data[vtag].get(d, [])
            print(f"    {d}: n={len(scores)}, avg={np.mean(scores):.2f}")

    print("\nGenerating plot...")
    plot_scores_per_difficulty(data, OUTPUT_DIR)
    print(f"Saved: {OUTPUT_DIR / 'scores_per_difficulty.png'}")


if __name__ == "__main__":
    main()

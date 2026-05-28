"""Export all MLflow run data to Excel for baseline-full3 and v5-dedup-prompts.

Sheet 1: per-query overview (metrics + tags)
Sheet 2: per-step breakdown (from phase_timings.json artifacts)
Sheet 3: routing traces (from routing_trace.json artifacts)

Usage:
    python eval/scripts_for_thesis_plots/export_runs_to_excel.py
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

SQLITE_DB = "mlflow.db"
MLFLOW_DB = "sqlite:///mlflow.db"
VERSIONS = ["baseline-full3", "v5-dedup-prompts"]
ALL_VERSIONS = VERSIONS  # GraphRAG v6 data goes into graphrag_strategies sheet only
CATEGORY_MERGE = {"graph-extra": "graph"}
SKIP_RUN_IDS = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}
OUTPUT = Path("eval/scripts_for_thesis_plots/output/mlflow_export.xlsx")


def load_all_data():
    """Load everything from MLflow: metrics, tags, artifacts."""
    import mlflow
    mlflow.set_tracking_uri(MLFLOW_DB)
    client = mlflow.tracking.MlflowClient()
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()

    # ── Sheet 1: per-query rows ──────────────────────────────────────────
    query_rows = []

    for version in ALL_VERSIONS:
        c.execute('''
            SELECT r.run_uuid
            FROM runs r
            JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
            JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
            WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
        ''', (version,))
        run_ids = [row[0] for row in c.fetchall()]

        for run_id in run_ids:
            # Get all tags
            c.execute('SELECT key, value FROM tags WHERE run_uuid=?', (run_id,))
            tags = dict(c.fetchall())

            # Get all metrics
            c.execute('SELECT key, value FROM latest_metrics WHERE run_uuid=?', (run_id,))
            metrics = {k: v for k, v in c.fetchall()}

            cat = tags.get('category', '')
            cat = CATEGORY_MERGE.get(cat, cat)

            # Read response text
            response_text = ""
            art_dir = Path(f"mlruns/1/{run_id}/artifacts")
            if art_dir.exists():
                for f in art_dir.iterdir():
                    if f.name.endswith("_response.txt"):
                        try:
                            response_text = f.read_text(encoding="utf-8")[:500]
                        except Exception:
                            pass

            if run_id in SKIP_RUN_IDS:
                continue

            query_rows.append({
                "version": version,
                "run_name": tags.get("mlflow.runName", ""),
                "category": cat,
                "difficulty": tags.get("difficulty", ""),
                "expected_agents": tags.get("expected_agents", ""),
                "llm_score": metrics.get("llm_score", 0),
                "routing_score": metrics.get("routing_score", 0),
                "routing_precision": metrics.get("routing_precision", 0),
                "routing_recall": metrics.get("routing_recall", 0),
                "latency_s": metrics.get("latency_s", 0),
                "input_tokens": metrics.get("input_tokens", 0),
                "output_tokens": metrics.get("output_tokens", 0),
                "total_tokens": metrics.get("total_tokens", 0),
                "rag_total_tokens": metrics.get("rag_total_tokens", 0),
                "plan_steps": metrics.get("plan_steps", 0),
                "parallel_ratio": metrics.get("parallel_ratio", 0),
                "n_tool_calls_total": metrics.get("n_tool_calls_total", 0),
                "avg_llm_turns": metrics.get("avg_llm_turns", 0),
                "max_llm_turns": metrics.get("max_llm_turns", 0),
                "critical_path_length": metrics.get("critical_path_length", 0),
                "max_parallel_steps": metrics.get("max_parallel_steps", 0),
                "llm_comments": tags.get("llm_comments", ""),
                "llm_rationale": tags.get("llm_rationale", ""),
                "routing_rationale": tags.get("routing_rationale", ""),
                "response_preview": response_text[:300],
                "run_id": run_id,
            })

    # ── Swap onedrive-rag: replace v5-dedup-prompts with v6-vector-v5 ─────
    # v6-vector-v5 has 12 original runs + 5 reruns (from rag_rerun.json).
    # The reruns got tc00-tc04 numbering; rename to correct all_prompts.json order.

    # Step 1: build rerun rename map (rag_rerun tc name -> all_prompts tc name)
    rerun_rename = {}
    rerun_path = Path("eval/prompts/rag_rerun.json")
    all_path = Path("eval/prompts/all_prompts.json")
    if rerun_path.exists() and all_path.exists():
        with open(rerun_path, encoding="utf-8") as f:
            rerun_prompts = json.load(f)
        with open(all_path, encoding="utf-8") as f:
            all_prompts = json.load(f)
        rag_queries = [p for p in all_prompts if p["category"] == "onedrive-rag"]
        text_to_name = {
            p["text"]: f"tc{i:02d}_onedrive-rag_{p['difficulty']}"
            for i, p in enumerate(rag_queries)
        }
        for i, p in enumerate(rerun_prompts):
            rerun_name = f"tc{i:02d}_onedrive-rag_{p['difficulty']}"
            correct = text_to_name.get(p["text"])
            if correct and correct != rerun_name:
                rerun_rename[rerun_name] = correct

    # Step 2: load v6-vector-v5 onedrive-rag runs with parent ID
    c.execute('''
        SELECT r.run_uuid, t_par.value
        FROM runs r
        JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid
             AND t_ver.key='version' AND t_ver.value='v6-vector-v5'
        JOIN tags t_par ON r.run_uuid = t_par.run_uuid
             AND t_par.key='mlflow.parentRunId'
        JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid
             AND t_cat.key='category' AND t_cat.value='onedrive-rag'
        WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
    ''')
    v6_runs_raw = c.fetchall()

    # Step 3: detect rerun parent (the one with exactly len(rag_rerun) children)
    from collections import Counter
    parent_counts = Counter(par for _, par in v6_runs_raw)
    rerun_parent = None
    if rerun_rename:
        for par, cnt in parent_counts.items():
            if cnt == len(rerun_rename) + 1 or cnt == len(rerun_rename):
                # rerun parent has ~5 children (or 5+1 if one name didn't need rename)
                rerun_parent = par
                break

    # Step 4: build rows, renaming rerun children
    v6_rows = []
    for run_id, parent_id in v6_runs_raw:
        c.execute('SELECT key, value FROM tags WHERE run_uuid=?', (run_id,))
        tags = dict(c.fetchall())
        c.execute('SELECT key, value FROM latest_metrics WHERE run_uuid=?', (run_id,))
        metrics = {k: v for k, v in c.fetchall()}
        if metrics.get("llm_score", 0) <= 0:
            continue

        run_name = tags.get("mlflow.runName", "")
        # Rename rerun children to correct all_prompts tc numbers
        if parent_id == rerun_parent and run_name in rerun_rename:
            run_name = rerun_rename[run_name]

        response_text = ""
        art_dir = Path(f"mlruns/1/{run_id}/artifacts")
        if art_dir.exists():
            for f in art_dir.iterdir():
                if f.name.endswith("_response.txt"):
                    try:
                        response_text = f.read_text(encoding="utf-8")[:500]
                    except Exception:
                        pass

        v6_rows.append({
            "version": "v5-dedup-prompts",  # relabel for thesis pipeline
            "run_name": run_name,
            "category": "onedrive-rag",
            "difficulty": tags.get("difficulty", ""),
            "expected_agents": tags.get("expected_agents", ""),
            "llm_score": metrics.get("llm_score", 0),
            "routing_score": metrics.get("routing_score", 0),
            "routing_precision": metrics.get("routing_precision", 0),
            "routing_recall": metrics.get("routing_recall", 0),
            "latency_s": metrics.get("latency_s", 0),
            "input_tokens": metrics.get("input_tokens", 0),
            "output_tokens": metrics.get("output_tokens", 0),
            "total_tokens": metrics.get("total_tokens", 0),
            "rag_total_tokens": metrics.get("rag_total_tokens", 0),
            "plan_steps": metrics.get("plan_steps", 0),
            "parallel_ratio": metrics.get("parallel_ratio", 0),
            "n_tool_calls_total": metrics.get("n_tool_calls_total", 0),
            "avg_llm_turns": metrics.get("avg_llm_turns", 0),
            "max_llm_turns": metrics.get("max_llm_turns", 0),
            "critical_path_length": metrics.get("critical_path_length", 0),
            "max_parallel_steps": metrics.get("max_parallel_steps", 0),
            "llm_comments": tags.get("llm_comments", ""),
            "llm_rationale": tags.get("llm_rationale", ""),
            "routing_rationale": tags.get("routing_rationale", ""),
            "response_preview": response_text[:300],
            "run_id": run_id,
        })

    # Remove old v5-dedup-prompts onedrive-rag, add v6-vector-v5
    old_rag_count = len([r for r in query_rows
                         if r["version"] == "v5-dedup-prompts" and r["category"] == "onedrive-rag"])
    query_rows = [r for r in query_rows
                  if not (r["version"] == "v5-dedup-prompts" and r["category"] == "onedrive-rag")]
    query_rows.extend(v6_rows)
    renamed = [v for v in rerun_rename.values()] if rerun_rename else []
    print(f"  Swapped onedrive-rag: {old_rag_count} v5-dedup-prompts -> {len(v6_rows)} v6-vector-v5"
          f" (renamed {len(rerun_rename)}: {', '.join(renamed)})")

    df_queries = pd.DataFrame(query_rows)
    df_queries.sort_values(["version", "category", "run_name"], inplace=True)

    # ── Sheet 2: per-step breakdown (from phase_timings) ─────────────────
    step_rows = []

    for version in ALL_VERSIONS:
        run_ids = df_queries[df_queries["version"] == version]["run_id"].tolist()
        for run_id in run_ids:
            art_dir = Path(f"mlruns/1/{run_id}/artifacts")
            if not art_dir.exists():
                continue

            run_name = df_queries[df_queries["run_id"] == run_id]["run_name"].values[0]
            cat = df_queries[df_queries["run_id"] == run_id]["category"].values[0]

            # Find phase_timings
            for f in art_dir.iterdir():
                if f.name.endswith("_phase_timings.json"):
                    try:
                        timings = json.loads(f.read_text(encoding="utf-8"))
                    except Exception:
                        continue

                    plan = timings.get("plan", {})
                    step_rows.append({
                        "version": version,
                        "run_name": run_name,
                        "category": cat,
                        "phase": "plan",
                        "step_id": 0,
                        "agent": "planner",
                        "latency_s": plan.get("latency_s", 0),
                        "llm_turns": 1,
                        "n_tool_calls": 0,
                        "tool_calls": "",
                        "input_tokens": plan.get("input_tokens", 0),
                        "output_tokens": plan.get("output_tokens", 0),
                        "total_tokens": plan.get("total_tokens", 0),
                    })

                    for step in timings.get("steps", []):
                        step_rows.append({
                            "version": version,
                            "run_name": run_name,
                            "category": cat,
                            "phase": "execute",
                            "step_id": step.get("step_id", 0),
                            "agent": step.get("agent", ""),
                            "latency_s": step.get("latency_s", 0),
                            "llm_turns": step.get("llm_turns", 0),
                            "n_tool_calls": step.get("n_tool_calls", 0),
                            "tool_calls": ", ".join(step.get("tool_calls", [])),
                            "input_tokens": step.get("input_tokens", 0),
                            "output_tokens": step.get("output_tokens", 0),
                            "total_tokens": step.get("total_tokens", 0),
                        })

                    synth = timings.get("synthesis", {})
                    step_rows.append({
                        "version": version,
                        "run_name": run_name,
                        "category": cat,
                        "phase": "synthesize",
                        "step_id": 99,
                        "agent": "synthesizer",
                        "latency_s": synth.get("latency_s", 0),
                        "llm_turns": 1,
                        "n_tool_calls": 0,
                        "tool_calls": "",
                        "input_tokens": synth.get("input_tokens", 0),
                        "output_tokens": synth.get("output_tokens", 0),
                        "total_tokens": synth.get("total_tokens", 0),
                    })
                    break

    df_steps = pd.DataFrame(step_rows)

    # ── Sheet 3: routing traces ──────────────────────────────────────────
    trace_rows = []

    for version in ALL_VERSIONS:
        run_ids = df_queries[df_queries["version"] == version]["run_id"].tolist()
        for run_id in run_ids:
            art_dir = Path(f"mlruns/1/{run_id}/artifacts")
            if not art_dir.exists():
                continue

            run_name = df_queries[df_queries["run_id"] == run_id]["run_name"].values[0]
            cat = df_queries[df_queries["run_id"] == run_id]["category"].values[0]

            for f in art_dir.iterdir():
                if "routing_trace" in f.name:
                    try:
                        trace = json.loads(f.read_text(encoding="utf-8"))
                    except Exception:
                        continue

                    for inv in trace.get("invoked_agents", []):
                        started = inv.get("started_at", "")
                        ended = inv.get("ended_at", "")
                        inv_lat = 0
                        if started and ended:
                            try:
                                t0 = datetime.fromisoformat(started)
                                t1 = datetime.fromisoformat(ended)
                                inv_lat = (t1 - t0).total_seconds()
                            except Exception:
                                pass

                        trace_rows.append({
                            "version": version,
                            "run_name": run_name,
                            "category": cat,
                            "agent": inv.get("agent_name", ""),
                            "order": inv.get("order", 0),
                            "invocation_latency_s": inv_lat,
                            "llm_turns": inv.get("llm_turns", 0),
                            "n_tool_calls": len(inv.get("tool_calls", [])),
                            "tool_calls": ", ".join(inv.get("tool_calls", [])),
                            "success": inv.get("success", False),
                            "error": inv.get("error", ""),
                            "started_at": started,
                            "ended_at": ended,
                        })
                    break

    df_traces = pd.DataFrame(trace_rows)

    conn.close()
    return df_queries, df_steps, df_traces


if __name__ == "__main__":
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    print("Loading all MLflow data...")
    df_queries, df_steps, df_traces = load_all_data()

    print(f"  Queries: {len(df_queries)} rows")
    print(f"  Steps:   {len(df_steps)} rows")
    print(f"  Traces:  {len(df_traces)} rows")

    print(f"\nWriting to {OUTPUT}...")
    with pd.ExcelWriter(OUTPUT, engine="openpyxl") as writer:
        df_queries.to_excel(writer, sheet_name="queries", index=False)
        df_steps.to_excel(writer, sheet_name="steps", index=False)
        df_traces.to_excel(writer, sheet_name="routing_traces", index=False)

    print("Done.")

    # Quick summary
    for v in VERSIONS:
        dq = df_queries[df_queries["version"] == v]
        print(f"\n{v}: {len(dq)} queries")
        print(f"  avg_llm_score:  {dq['llm_score'].mean():.2f}")
        print(f"  avg_latency:    {dq['latency_s'].mean():.1f}s")
        print(f"  avg_input_tok:  {dq['input_tokens'].mean():.0f}")
        print(f"  avg_total_tok:  {dq['total_tokens'].mean():.0f}")
        print(f"  sum_total_tok:  {dq['total_tokens'].sum():.0f}")

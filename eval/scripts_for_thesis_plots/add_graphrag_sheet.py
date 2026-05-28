"""Add a 'graphrag_strategies' sheet to mlflow_export.xlsx.

Summarizes the 3×2 GraphRAG strategy comparison:
- Vector / Local / Global × Factoid (n=17) / Thematic (n=5)
- Best-of scores per query (max across runs+reruns)
- Token cost comparison

Uses routing_trace artifacts to match queries by text (not by tc_id in run_name,
which is sequential per eval batch and doesn't match across reruns).

Usage:
    python eval/scripts_for_thesis_plots/add_graphrag_sheet.py
"""

import json
import sqlite3
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

XLSX = Path(__file__).parent / "output" / "mlflow_export.xlsx"
SQLITE_DB = "mlflow.db"

# Strategy → version mappings
VECTOR_FACTOID = ["v6-vector-v5"]
VECTOR_THEMATIC = ["v6-vector-global-en"]
LOCAL_FACTOID = ["v6-local", "v6-local-rerun1"]
LOCAL_THEMATIC = ["v6-local-global-en"]
GLOBAL_FACTOID = ["v6-global"]
GLOBAL_THEMATIC = ["v6-global-global-en"]

# Reference runs for canonical tc_id mapping (full 17/5 query runs)
FACTOID_REF = "v6-vector-v3"       # 17 factoid queries, tc00..tc16 (canonical mapping only)
THEMATIC_REF = "v6-vector-global-en"  # 5 thematic queries, tc00..tc04

FACTOID_TC_IDS = [f"tc{i:02d}" for i in range(17)]
THEMATIC_TC_IDS = [f"tc{i:02d}" for i in range(5)]

THEMATIC_LABELS = {
    "tc00": "HR themes & employee benefits",
    "tc01": "Supplier obligations & requirements",
    "tc02": "IT risks & security procedures",
    "tc03": "Compliance & governance",
    "tc04": "Career lifecycle (onboarding→offboarding)",
}


def _build_query_map(ref_version, category):
    """Build query_text → canonical_tc_id mapping from a reference run."""
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()
    c.execute('''
        SELECT r.run_uuid, t_name.value
        FROM runs r
        JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
        JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
        JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid AND t_cat.key='category' AND t_cat.value=?
        JOIN tags t_name ON r.run_uuid = t_name.run_uuid AND t_name.key='mlflow.runName'
        WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
        ORDER BY t_name.value
    ''', (ref_version, category))
    rows = c.fetchall()
    conn.close()

    query_to_tc = {}
    tc_to_query = {}
    for run_id, run_name in rows:
        tc_id = run_name[:4]
        arts = Path(f"mlruns/1/{run_id}/artifacts")
        if not arts.exists():
            continue
        for f in arts.iterdir():
            if "routing_trace" in f.name:
                rt = json.loads(f.read_text(encoding="utf-8"))
                query = rt.get("user_query", "")
                query_to_tc[query] = tc_id
                tc_to_query[tc_id] = query
                break
    return query_to_tc, tc_to_query


def _resolve_tc_for_run(run_id, query_to_tc):
    """Get the canonical tc_id for a run by matching its query text."""
    arts = Path(f"mlruns/1/{run_id}/artifacts")
    if not arts.exists():
        return None
    for f in arts.iterdir():
        if "routing_trace" in f.name:
            rt = json.loads(f.read_text(encoding="utf-8"))
            query = rt.get("user_query", "")
            return query_to_tc.get(query)
    return None


def _best_of_by_query(versions, category, query_to_tc):
    """Compute best-of LLM/routing score per canonical tc_id using query text matching."""
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()

    best = {}  # tc_id → {"best_llm": x, "best_routing": y, "n_runs": n}

    for version in versions:
        c.execute('''
            SELECT r.run_uuid
            FROM runs r
            JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
            JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
            JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid AND t_cat.key='category' AND t_cat.value=?
            WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
        ''', (version, category))
        run_ids = [row[0] for row in c.fetchall()]

        for run_id in run_ids:
            tc_id = _resolve_tc_for_run(run_id, query_to_tc)
            if tc_id is None:
                continue

            c.execute('SELECT key, value FROM latest_metrics WHERE run_uuid=?', (run_id,))
            metrics = dict(c.fetchall())
            llm = metrics.get("llm_score", 0)
            routing = metrics.get("routing_score", 0)
            tokens = metrics.get("total_tokens", 0)
            rag_tokens = metrics.get("rag_total_tokens", 0)

            if tc_id not in best:
                best[tc_id] = {"best_llm": llm, "best_routing": routing, "n_runs": 1,
                               "avg_tokens": tokens, "tok_count": 1,
                               "avg_rag_tokens": rag_tokens, "rag_tok_count": 1 if rag_tokens else 0}
            else:
                best[tc_id]["best_llm"] = max(best[tc_id]["best_llm"], llm)
                best[tc_id]["best_routing"] = max(best[tc_id]["best_routing"], routing)
                best[tc_id]["n_runs"] += 1
                best[tc_id]["avg_tokens"] += tokens
                best[tc_id]["tok_count"] += 1
                best[tc_id]["avg_rag_tokens"] += rag_tokens
                if rag_tokens:
                    best[tc_id]["rag_tok_count"] += 1

    conn.close()

    # Compute avg tokens
    for tc_id in best:
        cnt = best[tc_id]["tok_count"]
        best[tc_id]["avg_tokens"] = best[tc_id]["avg_tokens"] / cnt if cnt > 0 else 0
        rag_cnt = best[tc_id]["rag_tok_count"]
        best[tc_id]["avg_rag_tokens"] = best[tc_id]["avg_rag_tokens"] / rag_cnt if rag_cnt > 0 else 0

    return best


# Metrics to include in the detailed per-combo tables
DETAIL_METRICS = [
    "llm_score", "routing_score", "routing_precision", "routing_recall",
    "latency_s", "input_tokens", "output_tokens", "total_tokens",
    "rag_total_tokens",
    "plan_steps", "parallel_ratio", "n_tool_calls_total",
    "avg_llm_turns", "max_llm_turns",
]
DETAIL_TAGS = ["llm_rationale", "llm_comments", "difficulty"]


def _best_run_details(versions, category, query_to_tc):
    """For each query, get ALL metrics+tags from the run with the highest llm_score.

    Returns: dict[tc_id] -> {metric_name: value, ..., "version": str, "run_id": str}
    """
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()

    # Collect all (tc_id, run_id, llm_score, has_rag_tokens, version) pairs
    candidates = []  # (tc_id, run_id, llm_score, has_rag_tokens, version)
    for version in versions:
        c.execute('''
            SELECT r.run_uuid
            FROM runs r
            JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
            JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
            JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid AND t_cat.key='category' AND t_cat.value=?
            WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
        ''', (version, category))
        for (run_id,) in c.fetchall():
            tc_id = _resolve_tc_for_run(run_id, query_to_tc)
            if tc_id is None:
                continue
            c.execute('SELECT key, value FROM latest_metrics WHERE run_uuid=?', (run_id,))
            metrics = dict(c.fetchall())
            llm = metrics.get("llm_score", 0)
            has_rag = 1 if metrics.get("rag_total_tokens", 0) > 0 else 0
            candidates.append((tc_id, run_id, llm, has_rag, version))

    # Pick the best run per tc_id (highest llm_score, tie-break: prefer run with rag_tokens)
    best_runs = {}  # tc_id -> (run_id, llm_score, has_rag, version)
    for tc_id, run_id, llm, has_rag, version in candidates:
        if tc_id not in best_runs:
            best_runs[tc_id] = (run_id, llm, has_rag, version)
        else:
            _, prev_llm, prev_rag, _ = best_runs[tc_id]
            if llm > prev_llm or (llm == prev_llm and has_rag > prev_rag):
                best_runs[tc_id] = (run_id, llm, has_rag, version)

    # Now fetch all metrics + tags for each best run
    details = {}
    for tc_id, (run_id, _, _, version) in best_runs.items():
        c.execute('SELECT key, value FROM latest_metrics WHERE run_uuid=?', (run_id,))
        metrics = dict(c.fetchall())
        c.execute("SELECT key, value FROM tags WHERE run_uuid=? AND key NOT LIKE 'mlflow.%'", (run_id,))
        tags = dict(c.fetchall())

        row_data = {"version": version, "run_id": run_id}
        for m in DETAIL_METRICS:
            row_data[m] = metrics.get(m, "")
        for t in DETAIL_TAGS:
            row_data[t] = tags.get(t, "")
        details[tc_id] = row_data

    conn.close()
    return details


def _avg_tokens(versions, category, metric_key="total_tokens"):
    """Average of a token metric per query from MLflow DB directly."""
    conn = sqlite3.connect(SQLITE_DB)
    c = conn.cursor()
    totals = []
    for version in versions:
        c.execute('''
            SELECT m.value
            FROM runs r
            JOIN tags t_ver ON r.run_uuid = t_ver.run_uuid AND t_ver.key='version' AND t_ver.value=?
            JOIN tags t_par ON r.run_uuid = t_par.run_uuid AND t_par.key='mlflow.parentRunId'
            JOIN tags t_cat ON r.run_uuid = t_cat.run_uuid AND t_cat.key='category' AND t_cat.value=?
            JOIN latest_metrics m ON r.run_uuid = m.run_uuid AND m.key=?
            WHERE r.status = 'FINISHED' AND r.lifecycle_stage = 'active'
        ''', (version, category, metric_key))
        totals.extend([row[0] for row in c.fetchall() if row[0]])
    conn.close()
    return sum(totals) / len(totals) if totals else 0


def main():
    print("Building query text -> tc_id mappings...")
    factoid_q2tc, factoid_tc2q = _build_query_map(FACTOID_REF, "onedrive-rag")
    thematic_q2tc, thematic_tc2q = _build_query_map(THEMATIC_REF, "onedrive-rag-global")
    print(f"  Factoid: {len(factoid_q2tc)} queries mapped")
    print(f"  Thematic: {len(thematic_q2tc)} queries mapped")

    print("Computing best-of scores per strategy...")
    vec_fact = _best_of_by_query(VECTOR_FACTOID, "onedrive-rag", factoid_q2tc)
    loc_fact = _best_of_by_query(LOCAL_FACTOID, "onedrive-rag", factoid_q2tc)
    glo_fact = _best_of_by_query(GLOBAL_FACTOID, "onedrive-rag", factoid_q2tc)
    vec_them = _best_of_by_query(VECTOR_THEMATIC, "onedrive-rag-global", thematic_q2tc)
    loc_them = _best_of_by_query(LOCAL_THEMATIC, "onedrive-rag-global", thematic_q2tc)
    glo_them = _best_of_by_query(GLOBAL_THEMATIC, "onedrive-rag-global", thematic_q2tc)

    # Quick summary
    for name, d, n in [("Vector factoid", vec_fact, 17), ("Local factoid", loc_fact, 17),
                        ("Global factoid", glo_fact, 17), ("Vector thematic", vec_them, 5),
                        ("Local thematic", loc_them, 5), ("Global thematic", glo_them, 5)]:
        if d:
            avg = sum(v["best_llm"] for v in d.values()) / len(d)
            print(f"  {name}: {len(d)}/{n} queries, avg_llm={avg:.2f}")

    wb = load_workbook(XLSX)
    if "graphrag_strategies" in wb.sheetnames:
        del wb["graphrag_strategies"]
    ws = wb.create_sheet("graphrag_strategies")

    # Styles
    bold = Font(bold=True, size=11)
    section_font = Font(bold=True, size=12, color="2F5496")
    header_font = Font(bold=True, size=13)
    note_font = Font(italic=True, size=9)
    header_fill = PatternFill(start_color="D6E4F0", end_color="D6E4F0", fill_type="solid")
    best_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    worst_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")

    row = 1

    # ═══ TITLE ═══
    ws.cell(row=row, column=1, value="GRAPHRAG STRATEGY COMPARISON — Thesis Chapter 7").font = header_font
    row += 1
    ws.cell(row=row, column=1, value="Best-of scores per query: max(llm_score) across all runs+reruns per strategy.").font = note_font
    row += 1
    ws.cell(row=row, column=1, value="Vector = custom embed+LanceDB+1 LLM call | Local = graphrag local_search | Global = graphrag global_search").font = note_font
    row += 1
    ws.cell(row=row, column=1, value="Query matching uses routing_trace artifact text (not run_name tc_id, which is sequential per eval batch).").font = note_font
    row += 2

    # ═══ SECTION 1: GRAND SUMMARY ═══
    ws.cell(row=row, column=1, value="1. OVERZICHT STRATEGIEEN").font = section_font
    row += 1

    headers = ["Strategy", "Category", "n", "avg_llm (best-of)", "avg_routing (best-of)", "avg_orch_tokens", "avg_rag_tokens", "avg_total_tokens", "Runs used"]
    for c, h in enumerate(headers, 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    summary_configs = [
        ("Vector", "Factoid (onedrive-rag)", 17, vec_fact, VECTOR_FACTOID, "onedrive-rag",
         "v3 + v5 + rerun2 + rerun3"),
        ("Vector", "Thematic (onedrive-rag-global)", 5, vec_them, VECTOR_THEMATIC, "onedrive-rag-global",
         "global-en"),
        ("Local", "Factoid (onedrive-rag)", 17, loc_fact, LOCAL_FACTOID, "onedrive-rag",
         "local + rerun1"),
        ("Local", "Thematic (onedrive-rag-global)", 5, loc_them, LOCAL_THEMATIC, "onedrive-rag-global",
         "local-global-en"),
        ("Global", "Factoid (onedrive-rag)", 17, glo_fact, GLOBAL_FACTOID, "onedrive-rag",
         "global (single run)"),
        ("Global", "Thematic (onedrive-rag-global)", 5, glo_them, GLOBAL_THEMATIC, "onedrive-rag-global",
         "global-global-en"),
    ]

    for strat, cat_label, n, best_dict, versions, category, runs_desc in summary_configs:
        if best_dict:
            avg_llm = sum(v["best_llm"] for v in best_dict.values()) / len(best_dict)
            avg_routing = sum(v["best_routing"] for v in best_dict.values()) / len(best_dict)
        else:
            avg_llm = avg_routing = 0
        avg_orch_tok = _avg_tokens(versions, category, "total_tokens")
        avg_rag_tok = _avg_tokens(versions, category, "rag_total_tokens")
        avg_combined = avg_orch_tok + avg_rag_tok

        ws.cell(row=row, column=1, value=strat)
        ws.cell(row=row, column=2, value=cat_label)
        ws.cell(row=row, column=3, value=n)
        ws.cell(row=row, column=4, value=round(avg_llm, 2))
        ws.cell(row=row, column=5, value=round(avg_routing, 2))
        ws.cell(row=row, column=6, value=round(avg_orch_tok))
        ws.cell(row=row, column=7, value=round(avg_rag_tok))
        ws.cell(row=row, column=8, value=round(avg_combined))
        ws.cell(row=row, column=9, value=runs_desc)

        if avg_llm >= 4.0:
            ws.cell(row=row, column=4).fill = best_fill
        elif avg_llm < 3.0:
            ws.cell(row=row, column=4).fill = worst_fill
        row += 1
    row += 1

    # ═══ SECTION 2: FACTOID BEST-OF PER QUERY ═══
    ws.cell(row=row, column=1, value="2. FACTOID QUERIES — Best-Of Per Query (n=17)").font = section_font
    row += 1

    headers = ["tc", "Query", "Vector llm", "Vector routing",
               "Local llm", "Local routing", "Global llm", "Global routing"]
    for c, h in enumerate(headers, 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    factoid_data_start = row
    for tc_id in FACTOID_TC_IDS:
        query_text = factoid_tc2q.get(tc_id, "")
        # Truncate query for display
        short_query = query_text[:80] + ("..." if len(query_text) > 80 else "")

        ws.cell(row=row, column=1, value=tc_id)
        ws.cell(row=row, column=2, value=short_query)

        for col_offset, best_dict in [(3, vec_fact), (5, loc_fact), (7, glo_fact)]:
            tc_data = best_dict.get(tc_id, {})
            llm_val = tc_data.get("best_llm", "")
            rout_val = tc_data.get("best_routing", "")
            ws.cell(row=row, column=col_offset, value=llm_val)
            ws.cell(row=row, column=col_offset + 1, value=rout_val)

            if isinstance(llm_val, (int, float)):
                if llm_val >= 5:
                    ws.cell(row=row, column=col_offset).fill = best_fill
                elif llm_val <= 2:
                    ws.cell(row=row, column=col_offset).fill = worst_fill
        row += 1

    # Averages row
    ws.cell(row=row, column=1, value="GEMIDDELDE").font = bold
    for col in [3, 4, 5, 6, 7, 8]:
        col_letter = chr(ord('A') + col - 1)
        ws.cell(row=row, column=col).value = f"=AVERAGE({col_letter}{factoid_data_start}:{col_letter}{row-1})"
        ws.cell(row=row, column=col).font = bold
    row += 2

    # ═══ SECTION 3: THEMATIC BEST-OF PER QUERY ═══
    ws.cell(row=row, column=1, value="3. THEMATIC QUERIES — Best-Of Per Query (n=5)").font = section_font
    row += 1

    headers = ["tc", "Query theme", "Vector llm", "Vector routing",
               "Local llm", "Local routing", "Global llm", "Global routing"]
    for c, h in enumerate(headers, 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    them_start = row
    for tc_id in THEMATIC_TC_IDS:
        ws.cell(row=row, column=1, value=tc_id)
        ws.cell(row=row, column=2, value=THEMATIC_LABELS.get(tc_id, ""))

        for col_offset, best_dict in [(3, vec_them), (5, loc_them), (7, glo_them)]:
            tc_data = best_dict.get(tc_id, {})
            llm_val = tc_data.get("best_llm", "")
            rout_val = tc_data.get("best_routing", "")
            ws.cell(row=row, column=col_offset, value=llm_val)
            ws.cell(row=row, column=col_offset + 1, value=rout_val)

            if isinstance(llm_val, (int, float)):
                if llm_val >= 5:
                    ws.cell(row=row, column=col_offset).fill = best_fill
                elif llm_val <= 2:
                    ws.cell(row=row, column=col_offset).fill = worst_fill
        row += 1

    ws.cell(row=row, column=1, value="GEMIDDELDE").font = bold
    for col in [3, 4, 5, 6, 7, 8]:
        col_letter = chr(ord('A') + col - 1)
        ws.cell(row=row, column=col).value = f"=AVERAGE({col_letter}{them_start}:{col_letter}{row-1})"
        ws.cell(row=row, column=col).font = bold
    row += 2

    # ═══ SECTION 4: TOKEN COST COMPARISON ═══
    ws.cell(row=row, column=1, value="4. TOKEN COST COMPARISON").font = section_font
    row += 1

    headers = ["Strategy", "Factoid orch_tok", "Factoid rag_tok", "Factoid total",
                "Thematic orch_tok", "Thematic rag_tok", "Thematic total", "Factor vs Vector"]
    for c, h in enumerate(headers, 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    tok_data = []
    for strat, fact_vers, them_vers, fact_cat, them_cat in [
        ("Vector", VECTOR_FACTOID, VECTOR_THEMATIC, "onedrive-rag", "onedrive-rag-global"),
        ("Local", LOCAL_FACTOID, LOCAL_THEMATIC, "onedrive-rag", "onedrive-rag-global"),
        ("Global", GLOBAL_FACTOID, GLOBAL_THEMATIC, "onedrive-rag", "onedrive-rag-global"),
    ]:
        f_orch = _avg_tokens(fact_vers, fact_cat, "total_tokens")
        f_rag = _avg_tokens(fact_vers, fact_cat, "rag_total_tokens")
        t_orch = _avg_tokens(them_vers, them_cat, "total_tokens")
        t_rag = _avg_tokens(them_vers, them_cat, "rag_total_tokens")
        tok_data.append((strat, f_orch, f_rag, f_orch + f_rag, t_orch, t_rag, t_orch + t_rag))

    vec_total = tok_data[0][3]  # vector factoid total for multiplier
    for strat, f_orch, f_rag, f_total, t_orch, t_rag, t_total in tok_data:
        ws.cell(row=row, column=1, value=strat)
        ws.cell(row=row, column=2, value=round(f_orch))
        ws.cell(row=row, column=3, value=round(f_rag))
        ws.cell(row=row, column=4, value=round(f_total))
        ws.cell(row=row, column=5, value=round(t_orch))
        ws.cell(row=row, column=6, value=round(t_rag))
        ws.cell(row=row, column=7, value=round(t_total))
        ws.cell(row=row, column=8, value=round(f_total / vec_total, 1) if vec_total > 0 else "")
        row += 1
    row += 1


    # ═══ SECTIONS 5-10: DETAILED PER-COMBO TABLES ═══
    print("Computing detailed best-run metrics per combo...")
    combo_configs = [
        (5, "VECTOR x FACTOID", VECTOR_FACTOID, "onedrive-rag", factoid_q2tc, factoid_tc2q, FACTOID_TC_IDS),
        (6, "VECTOR x THEMATIC", VECTOR_THEMATIC, "onedrive-rag-global", thematic_q2tc, thematic_tc2q, THEMATIC_TC_IDS),
        (7, "LOCAL x FACTOID", LOCAL_FACTOID, "onedrive-rag", factoid_q2tc, factoid_tc2q, FACTOID_TC_IDS),
        (8, "LOCAL x THEMATIC", LOCAL_THEMATIC, "onedrive-rag-global", thematic_q2tc, thematic_tc2q, THEMATIC_TC_IDS),
        (9, "GLOBAL x FACTOID", GLOBAL_FACTOID, "onedrive-rag", factoid_q2tc, factoid_tc2q, FACTOID_TC_IDS),
        (10, "GLOBAL x THEMATIC", GLOBAL_THEMATIC, "onedrive-rag-global", thematic_q2tc, thematic_tc2q, THEMATIC_TC_IDS),
    ]

    detail_headers = ["tc", "query", "version", "llm_score", "routing_score",
                       "routing_prec", "routing_rec", "latency_s",
                       "input_tok", "output_tok", "total_tok", "rag_tok",
                       "plan_steps", "parallel_ratio", "tool_calls",
                       "avg_llm_turns", "max_llm_turns", "difficulty",
                       "llm_rationale", "llm_comments"]

    for sec_num, title, versions, category, q2tc, tc2q, tc_ids in combo_configs:
        details = _best_run_details(versions, category, q2tc)
        n = len(tc_ids)
        n_found = len(details)

        ws.cell(row=row, column=1, value=f"{sec_num}. {title} (n={n}) -- beste run per query").font = section_font
        row += 1

        for c_idx, h in enumerate(detail_headers, 1):
            ws.cell(row=row, column=c_idx, value=h).font = bold
            ws.cell(row=row, column=c_idx).fill = header_fill
        row += 1

        data_start = row
        for tc_id in tc_ids:
            d = details.get(tc_id, {})
            query_text = tc2q.get(tc_id, THEMATIC_LABELS.get(tc_id, ""))
            short_q = query_text[:80] + ("..." if len(query_text) > 80 else "")

            vals = [
                tc_id,
                short_q,
                d.get("version", ""),
                d.get("llm_score", ""),
                d.get("routing_score", ""),
                d.get("routing_precision", ""),
                d.get("routing_recall", ""),
                round(d["latency_s"], 1) if isinstance(d.get("latency_s"), (int, float)) else "",
                round(d["input_tokens"]) if isinstance(d.get("input_tokens"), (int, float)) else "",
                round(d["output_tokens"]) if isinstance(d.get("output_tokens"), (int, float)) else "",
                round(d["total_tokens"]) if isinstance(d.get("total_tokens"), (int, float)) else "",
                round(d["rag_total_tokens"]) if isinstance(d.get("rag_total_tokens"), (int, float)) and d.get("rag_total_tokens") else "",
                d.get("plan_steps", ""),
                d.get("parallel_ratio", ""),
                d.get("n_tool_calls_total", ""),
                d.get("avg_llm_turns", ""),
                d.get("max_llm_turns", ""),
                d.get("difficulty", ""),
                d.get("llm_rationale", ""),
                d.get("llm_comments", ""),
            ]
            for c_idx, v in enumerate(vals, 1):
                ws.cell(row=row, column=c_idx, value=v)

            llm_val = d.get("llm_score", "")
            if isinstance(llm_val, (int, float)):
                if llm_val >= 5:
                    ws.cell(row=row, column=4).fill = best_fill
                elif llm_val <= 2:
                    ws.cell(row=row, column=4).fill = worst_fill
            row += 1

        # Averages row
        ws.cell(row=row, column=1, value="GEMIDDELDE").font = bold
        for c_idx, col_letter in [(4, "D"), (5, "E"), (6, "F"), (7, "G"),
                                    (8, "H"), (9, "I"), (10, "J"), (11, "K"), (12, "L"),
                                    (15, "O")]:
            ws.cell(row=row, column=c_idx).value = f"=AVERAGE({col_letter}{data_start}:{col_letter}{row-1})"
            ws.cell(row=row, column=c_idx).font = bold
        row += 2

        print(f"  {title}: {n_found}/{n} queries")

    # ── Column widths ──
    ws.column_dimensions["A"].width = 8
    ws.column_dimensions["B"].width = 55
    ws.column_dimensions["C"].width = 22
    ws.column_dimensions["D"].width = 12
    ws.column_dimensions["E"].width = 14
    ws.column_dimensions["F"].width = 13
    ws.column_dimensions["G"].width = 13
    ws.column_dimensions["H"].width = 12
    ws.column_dimensions["I"].width = 12
    ws.column_dimensions["J"].width = 12
    ws.column_dimensions["K"].width = 12
    ws.column_dimensions["L"].width = 12
    ws.column_dimensions["M"].width = 14
    ws.column_dimensions["N"].width = 12
    ws.column_dimensions["O"].width = 14
    ws.column_dimensions["P"].width = 14
    ws.column_dimensions["Q"].width = 12
    ws.column_dimensions["R"].width = 60
    ws.column_dimensions["S"].width = 60

    wb.save(XLSX)
    print(f"\nDone! Added 'graphrag_strategies' sheet ({row} rows) to {XLSX}")


if __name__ == "__main__":
    main()

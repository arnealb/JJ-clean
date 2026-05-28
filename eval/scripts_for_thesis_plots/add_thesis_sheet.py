"""Add a 'thesis_data' sheet to mlflow_export.xlsx with Excel formulas.

All values the thesis references are computed via formulas referencing the queries/steps sheets.
This ensures values stay in sync if the underlying data changes.

MEDIAN and PERCENTILE values are computed with pandas and written as static numbers,
because openpyxl cannot write CSE array formulas (MEDIAN(IF(...))) that Excel recognizes.

Usage:
    python eval/scripts_for_thesis_plots/add_thesis_sheet.py
"""

import numpy as np
import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from pathlib import Path

XLSX = Path(__file__).parent / "output" / "mlflow_export.xlsx"

# Pre-compute MEDIAN/PERCENTILE values that can't be done via openpyxl formulas
def _compute_stats(xlsx_path):
    """Compute median/percentile values from the queries sheet using pandas."""
    df = pd.read_excel(xlsx_path, sheet_name="queries")

    base = df[df["version"] == "baseline-full3"]
    full = df[df["version"] == "v5-dedup-prompts"]

    stats = {}

    # Section 4: global latency
    stats["base_median_lat"] = base["latency_s"].median()
    stats["full_median_lat"] = full["latency_s"].median()
    stats["base_p95_lat"] = np.percentile(base["latency_s"].dropna(), 95)
    stats["full_p95_lat"] = np.percentile(full["latency_s"].dropna(), 95)

    # Multi-agent subset
    multi_cats = ["cross-system", "entity-centric1", "entity-centric2", "implicit-cross-system"]
    full_multi = full[full["category"].isin(multi_cats)]
    stats["multi_median_lat"] = full_multi["latency_s"].median()

    # Section 5: per-category full median/max/min latency
    cats = ["graph", "salesforce", "smartsales", "cross-system",
            "entity-centric1", "entity-centric2", "implicit-cross-system", "onedrive-rag"]
    for cat in cats:
        cat_rows = full[full["category"] == cat]
        cat_data = cat_rows["latency_s"]
        stats[f"full_median_lat_{cat}"] = cat_data.median() if len(cat_data) > 0 else None
        if len(cat_rows) > 0:
            idx_max = cat_data.idxmax()
            idx_min = cat_data.idxmin()
            stats[f"full_max_lat_{cat}"] = cat_data.loc[idx_max]
            stats[f"full_max_prompt_{cat}"] = cat_rows.loc[idx_max, "prompt"] if "prompt" in cat_rows.columns else cat_rows.loc[idx_max, "run_name"]
            stats[f"full_min_lat_{cat}"] = cat_data.loc[idx_min]
            stats[f"full_min_prompt_{cat}"] = cat_rows.loc[idx_min, "prompt"] if "prompt" in cat_rows.columns else cat_rows.loc[idx_min, "run_name"]
            # Tokens: baseline avg, full min/max + prompts
            cat_base = base[base["category"] == cat]["total_tokens"]
            stats[f"base_avg_tok_{cat}"] = cat_base.mean() if len(cat_base) > 0 else 0
            rag_col = cat_rows["rag_total_tokens"].fillna(0) if "rag_total_tokens" in cat_rows.columns else 0
            tok_data = cat_rows["total_tokens"] + rag_col
            tok_idx_max = tok_data.idxmax()
            tok_idx_min = tok_data.idxmin()
            stats[f"full_max_tok_{cat}"] = tok_data.loc[tok_idx_max]
            stats[f"full_max_tok_prompt_{cat}"] = cat_rows.loc[tok_idx_max, "prompt"] if "prompt" in cat_rows.columns else cat_rows.loc[tok_idx_max, "run_name"]
            stats[f"full_min_tok_{cat}"] = tok_data.loc[tok_idx_min]
            stats[f"full_min_tok_prompt_{cat}"] = cat_rows.loc[tok_idx_min, "prompt"] if "prompt" in cat_rows.columns else cat_rows.loc[tok_idx_min, "run_name"]

    # Token phase breakdown per category (same logic as script 10)
    sdf = pd.read_excel(xlsx_path, sheet_name="steps")
    full_steps = sdf[sdf["version"] == "v5-dedup-prompts"]
    for cat in cats:
        cat_q = full[full["category"] == cat]
        cat_s = full_steps[full_steps["category"] == cat]
        plan_tok = cat_s[cat_s["phase"] == "plan"]["total_tokens"].mean() if len(cat_s) > 0 else 0
        synth_tok = cat_s[cat_s["phase"] == "synthesize"]["total_tokens"].mean() if len(cat_s) > 0 else 0
        total_tok = cat_q["total_tokens"].mean() if len(cat_q) > 0 else 0
        exec_tok = max(0, total_tok - plan_tok - synth_tok)
        stats[f"tok_plan_{cat}"] = plan_tok if not pd.isna(plan_tok) else 0
        stats[f"tok_exec_{cat}"] = exec_tok
        stats[f"tok_synth_{cat}"] = synth_tok if not pd.isna(synth_tok) else 0

    # Phase breakdown wall-clock (wave-based: parallel steps → max, sequential waves → sum)
    # Need dependency info from MLflow routing_trace artifacts
    import mlflow, json as _json
    mlflow.set_tracking_uri("sqlite:///mlflow.db")
    _client = mlflow.tracking.MlflowClient()
    _exp = _client.get_experiment_by_name("graphxmaf-eval")
    _all_runs = _client.search_runs(_exp.experiment_id, max_results=5000)
    _SKIP = {"4e77b1db9b834b099c2b7f4ff18d74ae", "b69eb9402955414fb2aab94e0c80bd8f"}

    def _wallclock_execute(steps, dep_map):
        if not steps:
            return 0
        step_lat = {s["step_id"]: s.get("latency_s", 0) for s in steps}
        completed, remaining, total = set(), set(step_lat.keys()), 0
        while remaining:
            wave = {sid for sid in remaining
                    if all(d in completed for d in dep_map.get(sid, []))}
            if not wave:
                wave = {next(iter(remaining))}
            total += max(step_lat[sid] for sid in wave)
            completed |= wave
            remaining -= wave
        return total

    # Collect per-run wall-clock execute times
    _wc_data = {}  # run_name → {"cat": ..., "plan": ..., "exec": ..., "synth": ...}
    for r in _all_runs:
        if "mlflow.parentRunId" not in r.data.tags:
            continue
        if r.info.run_id in _SKIP:
            continue
        if r.data.tags.get("version") != "v5-dedup-prompts":
            continue
        if r.data.metrics.get("llm_score", 0) <= 0:
            continue
        arts = _client.list_artifacts(r.info.run_id)
        pt_path = next((a.path for a in arts if a.path.endswith("_phase_timings.json")), None)
        rt_path = next((a.path for a in arts if a.path.endswith("_routing_trace.json")), None)
        if not pt_path:
            continue
        local_pt = _client.download_artifacts(r.info.run_id, pt_path)
        with open(local_pt, "r", encoding="utf-8") as f:
            timings = _json.load(f)
        dep_map = {}
        if rt_path:
            local_rt = _client.download_artifacts(r.info.run_id, rt_path)
            with open(local_rt, "r", encoding="utf-8") as f:
                rt = _json.load(f)
            for s in rt.get("plan", {}).get("steps", []):
                dep_map[s["id"]] = s.get("depends_on", [])
        cat = r.data.tags.get("category", "unknown")
        cat = {"graph-extra": "graph"}.get(cat, cat)
        steps = timings.get("steps", [])
        _wc_data[r.info.run_id] = {
            "cat": cat,
            "plan": timings.get("plan", {}).get("latency_s", 0),
            "exec": _wallclock_execute(steps, dep_map),
            "synth": timings.get("synthesis", {}).get("latency_s", 0),
        }

    _wc_df = pd.DataFrame(_wc_data.values())
    stats["plan_wallclock"] = _wc_df["plan"].mean()
    stats["exec_wallclock"] = _wc_df["exec"].mean()
    stats["synth_wallclock"] = _wc_df["synth"].mean()

    cats = ["graph", "salesforce", "smartsales", "cross-system",
            "entity-centric1", "entity-centric2", "implicit-cross-system", "onedrive-rag"]
    for cat in cats:
        cat_wc = _wc_df[_wc_df["cat"] == cat]
        stats[f"plan_wc_{cat}"] = cat_wc["plan"].mean() if len(cat_wc) > 0 else 0
        stats[f"exec_wc_{cat}"] = cat_wc["exec"].mean() if len(cat_wc) > 0 else 0
        stats[f"synth_wc_{cat}"] = cat_wc["synth"].mean() if len(cat_wc) > 0 else 0

    return stats

def main():
    stats = _compute_stats(XLSX)
    wb = load_workbook(XLSX)

    if "thesis_data" in wb.sheetnames:
        del wb["thesis_data"]

    ws = wb.create_sheet("thesis_data")

    # Styles
    bold = Font(bold=True, size=11)
    section_font = Font(bold=True, size=11, color="2F5496")
    header_font = Font(bold=True, size=12)
    note_font = Font(italic=True, size=9)
    header_fill = PatternFill(start_color="D6E4F0", end_color="D6E4F0", fill_type="solid")

    row = 1

    # ── Title ──
    ws.cell(row=row, column=1, value="THESIS DATA — Berekende waarden voor de scriptie").font = header_font
    row += 1
    ws.cell(row=row, column=1, value="Bron: queries + steps sheets. Alle formules refereren daarnaar.").font = note_font
    row += 1
    ws.cell(row=row, column=1, value='Thesis dataset = v5-dedup-prompts EXCLUSIEF rij 228 (tc00_ss score=1) en rij 230 (tc00_ss score=5). Zie sectie 1 formules.').font = note_font
    row += 2

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 1: GLOBALE SCORES
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="1. GLOBALE SCORES").font = section_font
    row += 1

    for c, h in enumerate(["Metriek", "Baseline", "Full (thesis n=122)", "Delta"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    # Gem. LLM-score
    ws.cell(row=row, column=1, value="Gem. LLM-score")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!F:F,queries!A:A,"baseline-full3")'
    # Full thesis: (sum - 1 - 5) / (count - 2) to exclude tc00 score=1 and score=5
    ws.cell(row=row, column=3).value = '=(SUMIFS(queries!F:F,queries!A:A,"v5-dedup-prompts")-1-5)/(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!F:F,">0")-2)'
    ws.cell(row=row, column=4).value = f"=C{row}-B{row}"
    score_row = row
    row += 1

    # Slagingspercentage
    ws.cell(row=row, column=1, value="Slagingspercentage (score>=4)")
    ws.cell(row=row, column=2).value = '=COUNTIFS(queries!A:A,"baseline-full3",queries!F:F,">=4")/COUNTIFS(queries!A:A,"baseline-full3",queries!F:F,">0")'
    ws.cell(row=row, column=3).value = '=(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!F:F,">=4")-1)/(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!F:F,">0")-2)'
    row += 1

    # Onvoldoende
    ws.cell(row=row, column=1, value="Onvoldoende (score<=2)")
    ws.cell(row=row, column=2).value = '=COUNTIFS(queries!A:A,"baseline-full3",queries!F:F,"<=2")/COUNTIFS(queries!A:A,"baseline-full3",queries!F:F,">0")'
    ws.cell(row=row, column=3).value = '=(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!F:F,"<=2")-1)/(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!F:F,">0")-2)'
    row += 1

    # Routing
    ws.cell(row=row, column=1, value="Gem. routing precision")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!H:H,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!H:H,queries!A:A,"v5-dedup-prompts")'
    ws.cell(row=row, column=4).value = f"=C{row}-B{row}"
    row += 1

    ws.cell(row=row, column=1, value="Gem. routing recall")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!I:I,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!I:I,queries!A:A,"v5-dedup-prompts")'
    ws.cell(row=row, column=4).value = f"=C{row}-B{row}"
    row += 1

    # Verbetering %
    ws.cell(row=row, column=1, value="Verbetering % (full vs base)")
    ws.cell(row=row, column=3).value = f"=(C{score_row}-B{score_row})/B{score_row}"
    row += 2

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 2: PER CATEGORY SCORES
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="2. LLM-SCORE PER CATEGORIE").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "n", "Baseline", "Full", "Delta"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    cats = ["graph", "salesforce", "smartsales", "cross-system",
            "entity-centric1", "entity-centric2", "implicit-cross-system", "onedrive-rag"]

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=COUNTIFS(queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!F:F,queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        if cat == "smartsales":
            ws.cell(row=row, column=4).value = '=(SUMIFS(queries!F:F,queries!A:A,"v5-dedup-prompts",queries!C:C,"smartsales")-1-5)/(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!C:C,"smartsales")-2)'
        else:
            ws.cell(row=row, column=4).value = f'=AVERAGEIFS(queries!F:F,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=5).value = f"=D{row}-C{row}"
        row += 1

    ws.cell(row=row, column=1, value="TOTAAL").font = bold
    ws.cell(row=row, column=2, value=122).font = bold
    ws.cell(row=row, column=3).value = f"=B{score_row}"
    ws.cell(row=row, column=4).value = f"=C{score_row}"
    ws.cell(row=row, column=5).value = f"=D{score_row}"
    row += 2

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 3: PER DIFFICULTY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="3. LLM-SCORE PER MOEILIJKHEIDSGRAAD").font = section_font
    row += 1

    for c, h in enumerate(["Difficulty", "n", "Baseline", "Full", "Delta"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for diff in ["simple", "medium", "hard"]:
        ws.cell(row=row, column=1, value=diff)
        ws.cell(row=row, column=2).value = f'=COUNTIFS(queries!A:A,"baseline-full3",queries!D:D,"{diff}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!F:F,queries!A:A,"baseline-full3",queries!D:D,"{diff}")'
        if diff == "simple":
            # tc00_smartsales is simple difficulty
            ws.cell(row=row, column=4).value = '=(SUMIFS(queries!F:F,queries!A:A,"v5-dedup-prompts",queries!D:D,"simple")-1-5)/(COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!D:D,"simple")-2)'
        else:
            ws.cell(row=row, column=4).value = f'=AVERAGEIFS(queries!F:F,queries!A:A,"v5-dedup-prompts",queries!D:D,"{diff}")'
        ws.cell(row=row, column=5).value = f"=D{row}-C{row}"
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 4: LATENCY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="4. LATENCY (alle runs incl. tc00, verschil verwaarloosbaar)").font = section_font
    row += 1

    for c, h in enumerate(["Metriek", "Baseline", "Full"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    ws.cell(row=row, column=1, value="Gemiddelde (s)")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!J:J,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!J:J,queries!A:A,"v5-dedup-prompts")'
    lat_avg_row = row
    row += 1

    ws.cell(row=row, column=1, value="Mediaan (s)")
    ws.cell(row=row, column=2, value=round(stats["base_median_lat"], 2))
    ws.cell(row=row, column=3, value=round(stats["full_median_lat"], 2))
    row += 1

    ws.cell(row=row, column=1, value="p95 (s)")
    ws.cell(row=row, column=2, value=round(stats["base_p95_lat"], 2))
    ws.cell(row=row, column=3, value=round(stats["full_p95_lat"], 2))
    row += 1

    ws.cell(row=row, column=1, value="Max (s)")
    ws.cell(row=row, column=2).value = '=_xlfn.MAXIFS(queries!J:J,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=_xlfn.MAXIFS(queries!J:J,queries!A:A,"v5-dedup-prompts")'
    row += 1

    ws.cell(row=row, column=1, value="% trager (full vs base)")
    ws.cell(row=row, column=3).value = f"=(C{lat_avg_row}-B{lat_avg_row})/B{lat_avg_row}"
    row += 2

    # Multi-agent subset
    ws.cell(row=row, column=1, value="MULTI-AGENT SUBSET").font = section_font
    row += 1
    ws.cell(row=row, column=1, value="(cross-system + entity-centric1 + entity-centric2 + implicit-cross-system, full)").font = note_font
    row += 1

    ws.cell(row=row, column=1, value="n")
    ws.cell(row=row, column=2).value = '=COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!C:C,"cross-system")+COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!C:C,"entity-centric1")+COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!C:C,"entity-centric2")+COUNTIFS(queries!A:A,"v5-dedup-prompts",queries!C:C,"implicit-cross-system")'
    n_multi_row = row
    row += 1

    ws.cell(row=row, column=1, value="Mediaan (s)")
    ws.cell(row=row, column=2, value=round(stats["multi_median_lat"], 2))
    row += 1

    ws.cell(row=row, column=1, value="Gemiddelde (s)")
    # Weighted average via SUM/COUNT per category
    ws.cell(row=row, column=2).value = (
        '=(SUMIFS(queries!J:J,queries!A:A,"v5-dedup-prompts",queries!C:C,"cross-system")'
        '+SUMIFS(queries!J:J,queries!A:A,"v5-dedup-prompts",queries!C:C,"entity-centric1")'
        '+SUMIFS(queries!J:J,queries!A:A,"v5-dedup-prompts",queries!C:C,"entity-centric2")'
        '+SUMIFS(queries!J:J,queries!A:A,"v5-dedup-prompts",queries!C:C,"implicit-cross-system"))'
        f'/B{n_multi_row}'
    )
    row += 2

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 5: LATENCY PER CATEGORY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="5. LATENCY PER CATEGORIE").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Base gem.", "Full gem.", "Delta", "Full mediaan",
                            "Full max", "Max prompt", "Full min", "Min prompt"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(queries!J:J,queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!J:J,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=4).value = f"=C{row}-B{row}"
        median_val = stats.get(f"full_median_lat_{cat}")
        ws.cell(row=row, column=5, value=round(median_val, 2) if median_val is not None else None)
        # Full max latency + prompt (static, computed via pandas)
        max_lat = stats.get(f"full_max_lat_{cat}")
        ws.cell(row=row, column=6, value=round(max_lat, 2) if max_lat is not None else None)
        ws.cell(row=row, column=7, value=stats.get(f"full_max_prompt_{cat}", ""))
        # Full min latency + prompt (static, computed via pandas)
        min_lat = stats.get(f"full_min_lat_{cat}")
        ws.cell(row=row, column=8, value=round(min_lat, 2) if min_lat is not None else None)
        ws.cell(row=row, column=9, value=stats.get(f"full_min_prompt_{cat}", ""))
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 6: TOKENS
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="6. TOKENVERBRUIK").font = section_font
    row += 1

    for c, h in enumerate(["Metriek", "Baseline", "Full"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    ws.cell(row=row, column=1, value="Gem. tokens/query (orch+rag)")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!M:M,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!M:M,queries!A:A,"v5-dedup-prompts")+AVERAGEIFS(queries!N:N,queries!A:A,"v5-dedup-prompts")'
    tok_avg_row = row
    row += 1

    ws.cell(row=row, column=1, value="Totaal input")
    ws.cell(row=row, column=2).value = '=SUMIFS(queries!K:K,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=SUMIFS(queries!K:K,queries!A:A,"v5-dedup-prompts")'
    row += 1

    ws.cell(row=row, column=1, value="Totaal output")
    ws.cell(row=row, column=2).value = '=SUMIFS(queries!L:L,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=SUMIFS(queries!L:L,queries!A:A,"v5-dedup-prompts")'
    row += 1

    ws.cell(row=row, column=1, value="Totaal tokens (orch+rag)")
    ws.cell(row=row, column=2).value = '=SUMIFS(queries!M:M,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=SUMIFS(queries!M:M,queries!A:A,"v5-dedup-prompts")+SUMIFS(queries!N:N,queries!A:A,"v5-dedup-prompts")'
    row += 1

    ws.cell(row=row, column=1, value="Token multiplier")
    ws.cell(row=row, column=3).value = f"=C{tok_avg_row}/B{tok_avg_row}"
    row += 1

    ws.cell(row=row, column=1, value="Gem. tool calls")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!P:P,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!P:P,queries!A:A,"v5-dedup-prompts")'
    row += 1

    ws.cell(row=row, column=1, value="Gem. LLM-turns")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(queries!Q:Q,queries!A:A,"baseline-full3")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(queries!Q:Q,queries!A:A,"v5-dedup-prompts")'
    row += 2

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 7: TOKENS PER CATEGORY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="7. TOKENS PER CATEGORIE (full)").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Full gem.", "Full max", "Base gem.",
                            "Full min", "Min prompt", "Full max (dup)", "Max prompt"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(queries!M:M,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")+AVERAGEIFS(queries!N:N,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=_xlfn.MAXIFS(queries!M:M,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")+_xlfn.MAXIFS(queries!N:N,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        # Baseline avg (static)
        ws.cell(row=row, column=4, value=round(stats.get(f"base_avg_tok_{cat}", 0), 1))
        # Full min tokens + prompt (static)
        min_tok = stats.get(f"full_min_tok_{cat}")
        ws.cell(row=row, column=5, value=int(min_tok) if min_tok is not None else None)
        ws.cell(row=row, column=6, value=stats.get(f"full_min_tok_prompt_{cat}", ""))
        # Full max tokens + prompt (static)
        max_tok = stats.get(f"full_max_tok_{cat}")
        ws.cell(row=row, column=7, value=int(max_tok) if max_tok is not None else None)
        ws.cell(row=row, column=8, value=stats.get(f"full_max_tok_prompt_{cat}", ""))
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 8: TOOL CALLS PER CATEGORY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="8. TOOL CALLS PER CATEGORIE").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Full gem.", "Base gem."], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(queries!P:P,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!P:P,queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 9: ROUTING PER CATEGORY
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="9. ROUTING PER CATEGORIE").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Base prec.", "Full prec.", "Base recall", "Full recall"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(queries!H:H,queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!H:H,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=4).value = f'=AVERAGEIFS(queries!I:I,queries!A:A,"baseline-full3",queries!C:C,"{cat}")'
        ws.cell(row=row, column=5).value = f'=AVERAGEIFS(queries!I:I,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 10: STEPS (execution phase)
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="10. UITVOERINGSSTATISTIEKEN PER AGENT (steps sheet)").font = section_font
    row += 1

    for c, h in enumerate(["Agent", "Stappen", "Gem. latency (s)", "Gem. LLM-rondes", "Gem. tool calls"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for agent in ["graph", "salesforce", "smartsales"]:
        ws.cell(row=row, column=1, value=agent)
        ws.cell(row=row, column=2).value = f'=COUNTIFS(steps!A:A,"v5-dedup-prompts",steps!D:D,"execute",steps!F:F,"{agent}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(steps!G:G,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute",steps!F:F,"{agent}")'
        ws.cell(row=row, column=4).value = f'=AVERAGEIFS(steps!H:H,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute",steps!F:F,"{agent}")'
        ws.cell(row=row, column=5).value = f'=AVERAGEIFS(steps!I:I,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute",steps!F:F,"{agent}")'
        row += 1

    ws.cell(row=row, column=1, value="TOTAAL").font = bold
    ws.cell(row=row, column=2).value = '=COUNTIFS(steps!A:A,"v5-dedup-prompts",steps!D:D,"execute")'
    ws.cell(row=row, column=3).value = '=AVERAGEIFS(steps!G:G,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute")'
    ws.cell(row=row, column=4).value = '=AVERAGEIFS(steps!H:H,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute")'
    ws.cell(row=row, column=5).value = '=AVERAGEIFS(steps!I:I,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute")'
    row += 2

    # ── Phase breakdown ──
    ws.cell(row=row, column=1, value="FASE-BREAKDOWN").font = section_font
    row += 1

    for c, h in enumerate(["Fase", "Gem. latency (s)", "Gem. tokens", "% latency"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    phase_rows = {}
    for phase in ["plan", "execute", "synthesize"]:
        ws.cell(row=row, column=1, value=phase)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(steps!G:G,steps!A:A,"v5-dedup-prompts",steps!D:D,"{phase}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(steps!M:M,steps!A:A,"v5-dedup-prompts",steps!D:D,"{phase}")'
        phase_rows[phase] = row
        row += 1

    ws.cell(row=row, column=1, value="Totaal").font = bold
    ws.cell(row=row, column=2).value = f"=B{phase_rows['plan']}+B{phase_rows['execute']}+B{phase_rows['synthesize']}"
    total_phase_row = row
    row += 1

    # Percentages
    for phase, pr in phase_rows.items():
        ws.cell(row=pr, column=4).value = f"=B{pr}/B{total_phase_row}"

    # Plan + synth overhead
    ws.cell(row=row, column=1, value="Plan+Synth token overhead")
    ws.cell(row=row, column=2).value = f"=C{phase_rows['plan']}+C{phase_rows['synthesize']}"
    row += 1

    ws.cell(row=row, column=1, value="Gem. input tokens per exec step")
    ws.cell(row=row, column=2).value = '=AVERAGEIFS(steps!K:K,steps!A:A,"v5-dedup-prompts",steps!D:D,"execute")'
    row += 2

    # ── Phase breakdown WALL-CLOCK (thesis waarden) ──
    ws.cell(row=row, column=1, value="FASE-BREAKDOWN WALL-CLOCK (thesis §7.4)").font = section_font
    row += 1
    ws.cell(row=row, column=1, value="Execute = max(parallelle stappen) per query, dan gemiddelde over alle queries").font = note_font
    row += 1

    for c, h in enumerate(["Fase", "Wall-clock (s)", "% latency"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    plan_wc = stats["plan_wallclock"]
    exec_wc = stats["exec_wallclock"]
    synth_wc = stats["synth_wallclock"]
    total_wc = plan_wc + exec_wc + synth_wc

    ws.cell(row=row, column=1, value="plan")
    ws.cell(row=row, column=2, value=round(plan_wc, 1))
    ws.cell(row=row, column=3, value=round(plan_wc / total_wc, 3))
    row += 1

    ws.cell(row=row, column=1, value="execute (wall-clock)")
    ws.cell(row=row, column=2, value=round(exec_wc, 1))
    ws.cell(row=row, column=3, value=round(exec_wc / total_wc, 3))
    row += 1

    ws.cell(row=row, column=1, value="synthesize")
    ws.cell(row=row, column=2, value=round(synth_wc, 1))
    ws.cell(row=row, column=3, value=round(synth_wc / total_wc, 3))
    row += 1

    ws.cell(row=row, column=1, value="Totaal").font = bold
    ws.cell(row=row, column=2, value=round(total_wc, 1))
    row += 2

    # ── Phase breakdown WALL-CLOCK PER CATEGORIE ──
    ws.cell(row=row, column=1, value="FASE-BREAKDOWN WALL-CLOCK PER CATEGORIE").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Plan (s)", "Execute (s)", "Synthese (s)", "Totaal (s)"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2, value=round(stats[f"plan_wc_{cat}"], 1))
        ws.cell(row=row, column=3, value=round(stats[f"exec_wc_{cat}"], 1))
        ws.cell(row=row, column=4, value=round(stats[f"synth_wc_{cat}"], 1))
        ws.cell(row=row, column=5, value=round(stats[f"plan_wc_{cat}"] + stats[f"exec_wc_{cat}"] + stats[f"synth_wc_{cat}"], 1))
        row += 1
    row += 1

    # ── Token phase breakdown per category ──
    ws.cell(row=row, column=1, value="TOKEN-FASEDECOMPOSITIE PER CATEGORIE (full)").font = section_font
    row += 1
    ws.cell(row=row, column=1, value="Plan/Synth = gem. tokens uit steps sheet; Execute = totaal (queries) - plan - synth").font = note_font
    row += 1

    for c, h in enumerate(["Categorie", "Plan (tok)", "Execute (tok)", "Synthese (tok)", "Totaal (tok)", "Exec %"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        plan_t = stats.get(f"tok_plan_{cat}", 0)
        exec_t = stats.get(f"tok_exec_{cat}", 0)
        synth_t = stats.get(f"tok_synth_{cat}", 0)
        total_t = plan_t + exec_t + synth_t
        pct = exec_t / total_t if total_t > 0 else 0
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2, value=round(plan_t))
        ws.cell(row=row, column=3, value=round(exec_t))
        ws.cell(row=row, column=4, value=round(synth_t))
        ws.cell(row=row, column=5, value=round(total_t))
        ws.cell(row=row, column=6, value=round(pct, 3))
        row += 1
    row += 1

    # ══════════════════════════════════════════════════════════════════════
    # SECTION 11: PLAN STRUCTURE
    # ══════════════════════════════════════════════════════════════════════
    ws.cell(row=row, column=1, value="11. PLANSTRUCTUUR (full)").font = section_font
    row += 1

    for c, h in enumerate(["Categorie", "Gem. plan_steps", "Gem. parallel_ratio"], 1):
        ws.cell(row=row, column=c, value=h).font = bold
        ws.cell(row=row, column=c).fill = header_fill
    row += 1

    for cat in cats:
        ws.cell(row=row, column=1, value=cat)
        ws.cell(row=row, column=2).value = f'=AVERAGEIFS(queries!N:N,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        ws.cell(row=row, column=3).value = f'=AVERAGEIFS(queries!O:O,queries!A:A,"v5-dedup-prompts",queries!C:C,"{cat}")'
        row += 1

    # ── Column widths ──
    ws.column_dimensions["A"].width = 42
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 20
    ws.column_dimensions["D"].width = 16
    ws.column_dimensions["E"].width = 16
    ws.column_dimensions["F"].width = 14
    ws.column_dimensions["G"].width = 60
    ws.column_dimensions["H"].width = 14
    ws.column_dimensions["I"].width = 60

    wb.save(XLSX)
    print(f"Done! Added 'thesis_data' sheet ({row} rows) to {XLSX}")


if __name__ == "__main__":
    main()

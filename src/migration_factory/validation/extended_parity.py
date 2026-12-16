"""
Expanded Live Numeric Parity Engine covering:
  1. Filtered & Unfiltered KPI Cards (DAX CALCULATE + TREATAS filters vs Databricks SQL)
  2. Charts & Tables at Grouped Grain (DAX SUMMARIZECOLUMNS vs Databricks GROUP BY)
  3. Slicers & Global Filters (Distinct option-list domain parity + sampled slice parity)
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

from migration_factory.models import CheckStatus
from migration_factory.packager.lvdash_builder import (
    _extract_select_fields,
    _extract_visual_filters,
    _extract_visual_title,
    _resolve_projection_col,
)
from migration_factory.validation.parity_engine import compare_numeric_value


def _dax_table(name: str) -> str:
    clean = name.replace("'", "''")
    return f"'{clean}'"


def _dax_literal(sql_lit: str) -> str:
    s = sql_lit.strip()
    if s.startswith("'") and s.endswith("'"):
        inner = s[1:-1].replace("''", "'").replace('"', '""')
        return f'"{inner}"'
    if s.lower() == "true":
        return "TRUE()"
    if s.lower() == "false":
        return "FALSE()"
    return s


def build_dax_filter_args(filters: list[tuple[str, str, str, list[str]]]) -> list[str]:
    """Converts parsed Power BI visual filters into DAX KEEPFILTERS(TREATAS(...)) arguments."""
    args: list[str] = []
    for ent, col, op, vals in filters:
        if not ent or not col or not vals:
            continue
        dax_vals = [_dax_literal(v) for v in vals]
        if op in ("IN", "=") and dax_vals:
            args.append(f"KEEPFILTERS(TREATAS({{{', '.join(dax_vals)}}}, {_dax_table(ent)}[{col}]))")
    return args


def build_dax_kpi_query(measure_name: str, filters: list[tuple[str, str, str, list[str]]] | None = None) -> str:
    f_args = build_dax_filter_args(filters or [])
    if f_args:
        return f'EVALUATE ROW("val", CALCULATE([{measure_name}], {", ".join(f_args)}))'
    return f'EVALUATE ROW("val", [{measure_name}])'


def build_dax_grouped_query(
    dim_entity: str,
    dim_col: str,
    measure_name: str,
    series_entity: str = "",
    series_col: str = "",
    filters: list[tuple[str, str, str, list[str]]] | None = None,
    top_n: int = 25,
) -> str:
    cols = [f"{_dax_table(dim_entity)}[{dim_col}]"]
    if series_entity and series_col:
        cols.append(f"{_dax_table(series_entity)}[{series_col}]")
    f_args = build_dax_filter_args(filters or [])
    inner_args = [*cols, *f_args, f'"val", [{measure_name}]']
    return f'EVALUATE TOPN({top_n}, SUMMARIZECOLUMNS({", ".join(inner_args)}), [val], DESC)'


def build_dax_slicer_values_query(entity: str, col: str, top_n: int = 100) -> str:
    return f"EVALUATE TOPN({top_n}, VALUES({_dax_table(entity)}[{col}]), {_dax_table(entity)}[{col}], ASC)"


def _norm_key_val(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip().lower()


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except Exception:
        return None


def compare_grouped_rows(
    visual_title: str,
    measure_name: str,
    grain_label: str,
    pbi_rows: list[dict[str, Any]],
    dbx_rows: list[dict[str, Any]],
    key_count: int = 1,
    metric_kind: str = "currency",
) -> tuple[CheckStatus, str, list[dict[str, Any]]]:
    """Compares row-by-row grouped results from Power BI SUMMARIZECOLUMNS vs Databricks GROUP BY."""
    def _extract_map(rows: list[dict[str, Any]]) -> dict[tuple[str, ...], tuple[str, float | None]]:
        out: dict[tuple[str, ...], tuple[str, float | None]] = {}
        for r in rows:
            vals = list(r.values())
            if len(vals) < key_count + 1:
                continue
            raw_keys = vals[:key_count]
            norm_k = tuple(_norm_key_val(k) for k in raw_keys)
            if not any(norm_k):
                continue
            disp_k = " / ".join(str(k) for k in raw_keys)
            num_val = _to_float(vals[key_count])
            out[norm_k] = (disp_k, num_val)
        return out

    pbi_map = _extract_map(pbi_rows)
    dbx_map = _extract_map(dbx_rows)
    if not dbx_map:
        return CheckStatus.REVIEW, f"Databricks returned 0 grouped rows for {visual_title}.", []
    if not pbi_map:
        return (
            CheckStatus.REVIEW,
            f"Not compared ({visual_title}): Databricks returned {len(dbx_map)} row(s); Power BI grouped DAX unavailable.",
            [],
        )

    all_keys = list(dict.fromkeys([*dbx_map.keys(), *pbi_map.keys()]))
    matched_cnt = 0
    mismatched_cnt = 0
    diffs: list[dict[str, Any]] = []

    for k in all_keys[:30]:
        p_entry = pbi_map.get(k)
        d_entry = dbx_map.get(k)
        label = (d_entry or p_entry or ("", None))[0]
        p_val = p_entry[1] if p_entry else None
        d_val = d_entry[1] if d_entry else None
        ok, detail = compare_numeric_value(p_val, d_val, metric_kind)
        if ok:
            matched_cnt += 1
        else:
            mismatched_cnt += 1
        diffs.append(
            {
                "measure": f"{measure_name} [{label}]",
                "grain": grain_label,
                "pbi": p_val,
                "dbx": d_val,
                "status": "pass" if ok else "fail",
                "detail": detail,
            }
        )

    total_checked = matched_cnt + mismatched_cnt
    if mismatched_cnt == 0 and total_checked > 0:
        return (
            CheckStatus.PASS,
            f"Grouped Chart/Table Parity ({visual_title}): {matched_cnt}/{total_checked} category row(s) matched within tolerance.",
            diffs[:15],
        )
    return (
        CheckStatus.FAIL,
        f"Grouped Chart/Table Parity ({visual_title}): {matched_cnt}/{total_checked} matched, {mismatched_cnt} row(s) differed.",
        [d for d in diffs if d["status"] != "pass"][:10] + [d for d in diffs if d["status"] == "pass"][:5],
    )


def compare_slicer_domain(
    slicer_label: str,
    pbi_values: list[str],
    dbx_values: list[str],
) -> tuple[CheckStatus, str, list[dict[str, Any]]]:
    """Compares distinct filter/slicer dropdown values between Power BI and Databricks."""
    p_set = {_norm_key_val(v) for v in pbi_values if _norm_key_val(v)}
    d_set = {_norm_key_val(v) for v in dbx_values if _norm_key_val(v)}
    if not d_set:
        return CheckStatus.REVIEW, f"Slicer '{slicer_label}': Databricks returned 0 distinct values.", []
    if not p_set:
        return (
            CheckStatus.REVIEW,
            f"Slicer '{slicer_label}': Databricks has {len(d_set)} distinct value(s); Power BI VALUES() unavailable.",
            [],
        )
    missing_in_dbx = sorted(p_set - d_set)
    extra_in_dbx = sorted(d_set - p_set)
    diffs = [
        {
            "measure": f"Slicer Domain ({slicer_label})",
            "grain": "distinct_values",
            "pbi": len(p_set),
            "dbx": len(d_set),
            "status": "pass" if not missing_in_dbx and not extra_in_dbx else "review",
            "detail": (
                "Exact option match"
                if not missing_in_dbx and not extra_in_dbx
                else f"missing_in_dbx={missing_in_dbx[:5]}, extra_in_dbx={extra_in_dbx[:5]}"
            ),
        }
    ]
    if not missing_in_dbx and not extra_in_dbx:
        return (
            CheckStatus.PASS,
            f"Slicer Parity ({slicer_label}): all {len(d_set)} distinct filter option(s) match exactly.",
            diffs,
        )
    return (
        CheckStatus.REVIEW,
        f"Slicer Parity ({slicer_label}): PBI={len(p_set)} vs DBX={len(d_set)} option(s) ({len(missing_in_dbx)} missing, {len(extra_in_dbx)} extra).",
        diffs,
    )


def extract_parity_targets_from_pbit(pbit_path: str | Path) -> dict[str, Any]:
    """
    Extracts structured parity specs from a sanitized .pbit:
      - `cards`: [{title, measure, entity, filters}]
      - `charts`: [{title, visual_type, dim_entity, dim_col, series_entity, series_col, measure, measure_entity, filters}]
      - `slicers`: [{title, entity, col}]
      - `model_measures`: [measure_name, ...]
    """
    cards: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    slicers: list[dict[str, Any]] = []
    model_measures: list[str] = []
    seen_slicers: set[tuple[str, str]] = set()

    p = Path(pbit_path)
    if not p.exists():
        return {"cards": cards, "charts": charts, "slicers": slicers, "model_measures": model_measures}

    CARD_TYPES = {"card", "multiRowCard", "kpi", "gauge"}
    CHART_TYPES = {
        "barChart", "clusteredBarChart", "stackedBarChart", "hundredPercentStackedBarChart",
        "clusteredColumnChart", "stackedColumnChart", "hundredPercentStackedColumnChart",
        "lineClusteredColumnComboChart", "lineStackedColumnComboChart",
        "lineChart", "areaChart", "stackedAreaChart",
        "pieChart", "donutChart", "treemap", "tableEx", "pivotTable",
    }

    try:
        with zipfile.ZipFile(p, "r") as zf:
            if "DataModelSchema" in zf.namelist():
                dm = json.loads(zf.read("DataModelSchema").decode("utf-16-le", errors="ignore").lstrip("\ufeff"))
                for t in (dm.get("model") or {}).get("tables") or []:
                    for m in t.get("measures") or []:
                        if m.get("name"):
                            model_measures.append(str(m["name"]))
            if "Report/Layout" not in zf.namelist():
                return {"cards": cards, "charts": charts, "slicers": slicers, "model_measures": model_measures}
            layout = json.loads(zf.read("Report/Layout").decode("utf-16-le", errors="ignore").lstrip("\ufeff"))
            for sec in layout.get("sections") or []:
                if str(sec.get("displayName") or "").lower() == "tooltip":
                    continue
                for vc in sec.get("visualContainers") or []:
                    try:
                        cfg = json.loads(vc.get("config") or "{}")
                    except Exception:
                        continue
                    sv = cfg.get("singleVisual") or {}
                    if str((sv.get("display") or {}).get("mode") or "").lower() == "hidden":
                        continue
                    vt = str(sv.get("visualType") or "")
                    _, cols, meas = _extract_select_fields(sv)
                    v_filters = _extract_visual_filters(vc)

                    if vt == "slicer" and cols:
                        _, s_ent, s_col = cols[0]
                        if (s_ent, s_col) not in seen_slicers:
                            seen_slicers.add((s_ent, s_col))
                            slicers.append({"title": _extract_visual_title(sv, s_col), "entity": s_ent, "col": s_col})
                    elif vt in CARD_TYPES and meas:
                        if vt == "multiRowCard" and float(vc.get("height") or 0) < 40:
                            continue
                        _, m_ent, m_name = meas[0]
                        cards.append(
                            {
                                "title": _extract_visual_title(sv, m_name),
                                "entity": m_ent,
                                "measure": m_name,
                                "filters": v_filters,
                            }
                        )
                    elif vt in CHART_TYPES and cols and meas:
                        cat_cols = _resolve_projection_col(sv, ("Category", "Axis", "X", "Group", "Rows"), cols)
                        ser_cols = _resolve_projection_col(sv, ("Series", "Legend", "Details", "Columns"), cols)
                        dim_t = cat_cols[0] if cat_cols else cols[0]
                        ser_t = ser_cols[0] if ser_cols and (ser_cols[0][1], ser_cols[0][2]) != (dim_t[1], dim_t[2]) else None
                        _, m_ent, m_name = meas[0]
                        charts.append(
                            {
                                "title": _extract_visual_title(sv, f"{m_name} by {dim_t[2]}"),
                                "visual_type": vt,
                                "dim_entity": dim_t[1],
                                "dim_col": dim_t[2],
                                "series_entity": ser_t[1] if ser_t else "",
                                "series_col": ser_t[2] if ser_t else "",
                                "measure_entity": m_ent,
                                "measure": m_name,
                                "filters": v_filters,
                            }
                        )
    except Exception:
        pass

    return {"cards": cards, "charts": charts, "slicers": slicers, "model_measures": model_measures}


"""
Layer 1 (Deterministic Structural Visual Audit) & Layer 2 (Optional Multimodal Screen QA)
for post-migration Validation Reports.

Compares:
  - Source Power BI visual spec (`_visual_spec.json` extracted from `.pbit`)
  - Live Deployed Databricks Lakeview dashboard (`serialized_dashboard` JSON)
  - Live Numeric Parity results (`V4`, `V4_CHART`, `V4_SLICER`)

Produces an executive Validation Report with:
  - Overall Accuracy Score (0–100%) + per-dimension breakdown (Pages, Visuals, Filters, Colors, Data Parity)
  - Exact lists of Matched, Substituted, and Missing pages / visuals / filters / colors
  - Optional Layer 2 Multimodal Vision AI QA comparing source PDF/PNG vs. pasted/uploaded target screenshot
"""

from __future__ import annotations

import json
import re
from typing import Any

from migration_factory.models import CheckStatus, ValidationResultRecord

_PBI_TO_LAKEVIEW_TYPE: dict[str, str] = {
    "barChart": "bar",
    "clusteredBarChart": "bar",
    "stackedBarChart": "bar",
    "hundredPercentStackedBarChart": "bar",
    "clusteredColumnChart": "bar",
    "stackedColumnChart": "bar",
    "hundredPercentStackedColumnChart": "bar",
    "lineClusteredColumnComboChart": "bar",
    "lineStackedColumnComboChart": "bar",
    "lineChart": "line",
    "areaChart": "area",
    "stackedAreaChart": "area",
    "pieChart": "pie",
    "donutChart": "pie",
    "treemap": "pie",
    "card": "counter",
    "multiRowCard": "counter",
    "kpi": "counter",
    "gauge": "counter",
    "tableEx": "table",
    "pivotTable": "table",
    "scatterChart": "scatter",
    "slicer": "filter",
}

_DECORATIVE_PBI = {"textbox", "shape", "basicShape", "image", "actionButton", "pageNavigator", "bookmarkNavigator"}
_NON_NATIVE_AI_PBI = {"keyDriversVisual", "decompositionTreeVisual", "qnaVisual", "narrativeVisual"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _lakeview_widget_category(widget: dict[str, Any]) -> str:
    if "multilineTextboxSpec" in widget:
        return "text"
    wtype = str((widget.get("spec") or {}).get("widgetType") or "").lower()
    if wtype.startswith("filter"):
        return "filter"
    if wtype in ("text",):
        return "text"
    return wtype or "unknown"


def _lakeview_widget_title(widget: dict[str, Any]) -> str:
    frame = (widget.get("spec") or {}).get("frame") or {}
    return str(frame.get("title") or widget.get("name") or "").strip()


def build_structural_visual_audit(
    *,
    report_name: str,
    source_visual_spec: dict[str, Any],
    target_serialized_dashboard: str | dict[str, Any] | None,
    parity_records: list[ValidationResultRecord],
    target_dashboard_id: str = "",
    target_dashboard_name: str = "",
) -> dict[str, Any]:
    """Computes a deterministic structural & fidelity scorecard comparing Power BI vs. live Lakeview JSON."""
    src_pages = source_visual_spec.get("pages") or []
    src_palette = [c.upper() for c in (source_visual_spec.get("color_palette") or []) if isinstance(c, str)]

    target_doc: dict[str, Any] = {}
    if isinstance(target_serialized_dashboard, dict):
        target_doc = target_serialized_dashboard
    elif isinstance(target_serialized_dashboard, str) and target_serialized_dashboard.strip():
        try:
            target_doc = json.loads(target_serialized_dashboard)
        except Exception:
            target_doc = {}

    has_target = bool(target_doc.get("pages"))

    # 1. Pages Comparison
    tgt_canvas_pages = [
        p for p in (target_doc.get("pages") or [])
        if str(p.get("pageType") or "PAGE_TYPE_CANVAS") != "PAGE_TYPE_GLOBAL_FILTERS"
    ]
    tgt_page_names = [str(p.get("displayName") or p.get("name") or "") for p in tgt_canvas_pages]
    tgt_page_norms = {_norm(n): n for n in tgt_page_names}

    src_page_names = [str(p.get("name") or f"Page {i + 1}") for i, p in enumerate(src_pages)]
    matched_pages: list[str] = []
    missing_pages: list[str] = []
    for sp in src_page_names:
        sn = _norm(sp)
        if sn in tgt_page_norms or any(sn and (sn in tn or tn in sn) for tn in tgt_page_norms):
            matched_pages.append(sp)
        else:
            missing_pages.append(sp)

    # If target has >= source page count (renamed tabs), credit proportionally while still listing name diffs
    if not src_page_names:
        pages_score = 100 if has_target else 0
    elif has_target and not matched_pages and tgt_canvas_pages:
        pages_score = min(100, round(100 * min(len(tgt_canvas_pages), len(src_page_names)) / len(src_page_names)))
    else:
        pages_score = round(100 * len(matched_pages) / len(src_page_names)) if src_page_names else 100

    # 2. Visuals & Filters Inventory
    src_data_visuals: list[dict[str, str]] = []
    src_slicers: list[dict[str, str]] = []
    for pg in src_pages:
        pg_name = str(pg.get("name") or "")
        for sl in pg.get("slicers") or []:
            src_slicers.append({"page": pg_name, "label": str(sl.get("title") or sl.get("field") or "Slicer")})
        for v in pg.get("visuals") or []:
            vt = str(v.get("type") or "")
            if vt in _DECORATIVE_PBI:
                continue
            if vt == "slicer":
                if not any(s["page"] == pg_name and s["label"] == str(v.get("title") or "") for s in src_slicers):
                    src_slicers.append({"page": pg_name, "label": str(v.get("title") or "Slicer")})
                continue
            src_data_visuals.append(
                {
                    "page": pg_name,
                    "title": str(v.get("title") or vt),
                    "pbi_type": vt,
                    "expected_lakeview_type": _PBI_TO_LAKEVIEW_TYPE.get(vt, "bar" if vt in _NON_NATIVE_AI_PBI else "other"),
                }
            )

    tgt_data_widgets: list[dict[str, str]] = []
    tgt_filter_widgets: list[dict[str, str]] = []
    for pg in target_doc.get("pages") or []:
        pg_name = str(pg.get("displayName") or pg.get("name") or "")
        for item in pg.get("layout") or []:
            w = item.get("widget") or {}
            cat = _lakeview_widget_category(w)
            title = _lakeview_widget_title(w)
            if cat == "text":
                continue
            if cat == "filter":
                tgt_filter_widgets.append({"page": pg_name, "title": title})
            else:
                tgt_data_widgets.append({"page": pg_name, "title": title, "lakeview_type": cat})

    # Match source data visuals against target Lakeview widgets (by title + type first, then by type pool)
    remaining_tgt = list(tgt_data_widgets)
    matched_visuals: list[dict[str, str]] = []
    substituted_visuals: list[dict[str, str]] = []
    missing_visuals: list[dict[str, str]] = []

    for sv in src_data_visuals:
        sv_norm = _norm(sv["title"])
        exp_t = sv["expected_lakeview_type"]
        hit_idx = next(
            (
                idx
                for idx, tw in enumerate(remaining_tgt)
                if sv_norm and _norm(tw["title"]) and (sv_norm == _norm(tw["title"]) or sv_norm in _norm(tw["title"]) or _norm(tw["title"]) in sv_norm)
            ),
            None,
        )
        if hit_idx is None:
            hit_idx = next((idx for idx, tw in enumerate(remaining_tgt) if tw["lakeview_type"] == exp_t), None)

        if hit_idx is not None:
            tw = remaining_tgt.pop(hit_idx)
            if sv["pbi_type"] in _NON_NATIVE_AI_PBI or tw["lakeview_type"] != exp_t:
                substituted_visuals.append(
                    {
                        "page": sv["page"],
                        "source_title": sv["title"],
                        "source_type": sv["pbi_type"],
                        "target_title": tw["title"],
                        "target_type": tw["lakeview_type"],
                        "reason": (
                            f"Power BI AI visual '{sv['pbi_type']}' has no 1:1 native Lakeview type; translated to '{tw['lakeview_type']}'."
                            if sv["pbi_type"] in _NON_NATIVE_AI_PBI
                            else f"Rendered as Lakeview '{tw['lakeview_type']}' (expected '{exp_t}')."
                        ),
                    }
                )
            else:
                matched_visuals.append(
                    {
                        "page": sv["page"],
                        "source_title": sv["title"],
                        "source_type": sv["pbi_type"],
                        "target_title": tw["title"],
                        "target_type": tw["lakeview_type"],
                    }
                )
        else:
            missing_visuals.append(
                {
                    "page": sv["page"],
                    "source_title": sv["title"],
                    "source_type": sv["pbi_type"],
                    "reason": (
                        f"Power BI visual '{sv['pbi_type']}' was not found on the live Databricks dashboard."
                    ),
                }
            )

    if not src_data_visuals:
        visuals_score = 100 if has_target else 0
    else:
        # Full credit for exact matches, 75% credit for clean substitutions
        earned = len(matched_visuals) + 0.75 * len(substituted_visuals)
        visuals_score = min(100, round(100 * earned / len(src_data_visuals)))

    # 3. Filters / Slicers Score
    if not src_slicers:
        filters_score = 100
    elif not has_target:
        filters_score = 0
    else:
        filters_score = min(100, round(100 * len(tgt_filter_widgets) / len(src_slicers)))

    # 4. Brand Color Theme Fidelity
    tgt_palette = [
        str(c).upper()
        for c in (((target_doc.get("uiSettings") or {}).get("theme") or {}).get("visualizationColors") or [])
        if isinstance(c, str)
    ]
    tgt_pal_set = set(tgt_palette)
    colors_matched = [c for c in src_palette[:8] if c in tgt_pal_set]
    if not src_palette:
        colors_score = 100 if tgt_palette else 80
    elif not has_target:
        colors_score = 0
    else:
        colors_score = round(100 * len(colors_matched) / min(len(src_palette), 8))

    # 5. Numeric Parity Rollup (V4 / V4_CHART / V4_SLICER)
    v4_recs = [r for r in parity_records if r.check_code.startswith("V4")]
    v4_pass = sum(1 for r in v4_recs if r.status == CheckStatus.PASS)
    v4_fail = sum(1 for r in v4_recs if r.status == CheckStatus.FAIL)
    v4_review = sum(1 for r in v4_recs if r.status == CheckStatus.REVIEW)
    if v4_recs:
        parity_score = round(100 * (v4_pass + 0.5 * v4_review) / len(v4_recs))
    else:
        parity_score = 100 if has_target else 0

    # Weighted Overall Accuracy Score
    if not has_target:
        overall_score = 0
    else:
        overall_score = round(
            0.20 * pages_score
            + 0.30 * visuals_score
            + 0.15 * filters_score
            + 0.10 * colors_score
            + 0.25 * parity_score
        )

    # Build actionable Genie Code polish prompt for any gaps
    gap_notes: list[str] = []
    if missing_pages:
        gap_notes.append(f"Add missing page tab(s): {', '.join(missing_pages)}.")
    if missing_visuals:
        gap_notes.append(
            "Add missing visual(s): "
            + "; ".join(f"{mv['source_title']} ({mv['source_type']} on {mv['page']})" for mv in missing_visuals[:6])
            + "."
        )
    if src_slicers and len(tgt_filter_widgets) < len(src_slicers):
        gap_notes.append(
            f"Ensure all {len(src_slicers)} Power BI slicers ({', '.join(s['label'] for s in src_slicers[:6])}) are included as Global Filters."
        )
    if src_palette and colors_score < 80:
        gap_notes.append(f"Apply Power BI brand palette to uiSettings.theme.visualizationColors: {', '.join(src_palette[:8])}.")

    genie_polish_prompt = (
        f"Update Databricks AI/BI Dashboard `{target_dashboard_id or target_dashboard_name or report_name}` to resolve these migration gaps:\n"
        + "\n".join(f"- {g}" for g in gap_notes)
        if gap_notes
        else ""
    )

    return {
        "report_name": report_name,
        "target_dashboard_id": target_dashboard_id,
        "target_dashboard_name": target_dashboard_name or report_name,
        "has_live_dashboard": has_target,
        "overall_accuracy_score": overall_score,
        "scores": {
            "pages": pages_score,
            "visuals": visuals_score,
            "filters": filters_score,
            "colors": colors_score,
            "data_parity": parity_score,
        },
        "pages": {
            "source_count": len(src_page_names),
            "target_count": len(tgt_canvas_pages),
            "matched": matched_pages,
            "missing": missing_pages,
            "target_names": tgt_page_names,
        },
        "visuals": {
            "source_count": len(src_data_visuals),
            "target_count": len(tgt_data_widgets),
            "matched": matched_visuals,
            "substituted": substituted_visuals,
            "missing": missing_visuals,
        },
        "filters": {
            "source_slicers": src_slicers,
            "target_filter_count": len(tgt_filter_widgets),
            "target_filters": tgt_filter_widgets,
        },
        "colors": {
            "source_palette": src_palette[:8],
            "target_palette": tgt_palette[:8],
            "matched": colors_matched,
        },
        "parity": {
            "total_checks": len(v4_recs),
            "passed": v4_pass,
            "review": v4_review,
            "failed": v4_fail,
            "checks": [
                {
                    "evidence_id": r.evidence_id,
                    "check_code": r.check_code,
                    "check_name": r.check_name,
                    "status": r.status.value,
                    "summary": r.summary,
                    "diffs": r.diffs,
                }
                for r in v4_recs
            ],
        },
        "dataset_count": len(target_doc.get("datasets") or []),
        "gap_notes": gap_notes,
        "genie_polish_prompt": genie_polish_prompt,
    }


def run_multimodal_screen_qa(
    *,
    invoke_vision_fn: Any,
    source_image_data_url: str,
    target_image_data_url: str,
    structural_report: dict[str, Any],
) -> dict[str, Any]:
    """
    Layer 2: Sends source & target dashboard screenshots + Layer 1 structural summary to a
    Databricks Model Serving vision endpoint and parses a structured Visual QA assessment.
    """
    system_prompt = (
        "You are a senior BI Migration QA reviewer comparing a source Power BI dashboard screenshot "
        "against a migrated Databricks AI/BI Dashboard screenshot. "
        "Return ONLY valid JSON with keys: "
        '{"visual_match_score": 0-100, "summary": "...", "layout_findings": [...], '
        '"formatting_gaps": [...], "color_findings": [...], "missing_visuals": [...], '
        '"polish_actions": [...]}. Be concise, factual, and specific.'
    )
    user_text = (
        f"Report: {structural_report.get('report_name')}\n"
        f"Structural audit summary: overall={structural_report.get('overall_accuracy_score')}%, "
        f"pages={structural_report.get('pages', {}).get('source_count')}->{structural_report.get('pages', {}).get('target_count')}, "
        f"visuals={structural_report.get('visuals', {}).get('source_count')}->{structural_report.get('visuals', {}).get('target_count')}, "
        f"missing_visuals={len(structural_report.get('visuals', {}).get('missing') or [])}.\n"
        "Image 1 is the source Power BI screen. Image 2 is the migrated Databricks AI/BI Dashboard screen. "
        "Compare layout, chart types, colors, axis/currency formatting, legends, and missing elements."
    )
    raw = invoke_vision_fn(system_prompt, user_text, [source_image_data_url, target_image_data_url])
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {
        "visual_match_score": structural_report.get("overall_accuracy_score", 0),
        "summary": raw[:600] if raw else "Vision model returned empty response.",
        "layout_findings": [],
        "formatting_gaps": [],
        "color_findings": [],
        "missing_visuals": [],
        "polish_actions": [],
    }


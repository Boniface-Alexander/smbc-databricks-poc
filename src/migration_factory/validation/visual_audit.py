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
_CUSTOM_VISUAL_SUFFIX = re.compile(r"(?:[0-9A-Fa-f]{16,}|\d{10,})$")


def _unbuildable_reason(pbi_type: str) -> str:
    if _CUSTOM_VISUAL_SUFFIX.search(pbi_type or ""):
        return f"Power BI custom visual '{_CUSTOM_VISUAL_SUFFIX.sub('', pbi_type)}' has no AI/BI equivalent."
    if pbi_type == "qnaVisual":
        return "AI/BI dashboards have no Q&A visual; a Genie space attached to the dashboard is the equivalent."
    return ""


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


def _widget_fidelity_gaps(source: dict[str, Any], target: dict[str, Any]) -> list[str]:
    bp = source.get("blueprint") or {}
    widget = target.get("widget") or {}
    if not bp:
        return []
    spec = widget.get("spec") or {}
    encodings = spec.get("encodings") or {}
    encoding_blob = json.dumps(encodings).lower()
    label = f"'{target.get('title') or source['title']}' on page '{source['page']}'"
    gaps: list[str] = []
    target_fields = _widget_field_names(widget)
    page_fields = set(target.get("page_fields") or ())

    def same_field(b: dict[str, Any]) -> bool:
        keys = {_norm(b.get("label")), _norm(str(b.get("field") or "").split("[")[-1].rstrip("]"))}
        return not target_fields or bool(keys & target_fields) or not (keys & page_fields)

    formatted = [b for b in bp.get("bindings") or [] if b.get("format") and b.get("role") in ("Y", "Y2", "Values", "Data", "X", "Size", "TargetValue") and same_field(b)]
    if formatted and '"format"' not in encoding_blob:
        gaps.append(f"Format the values of {label}: " + "; ".join(f"{b['label']} as {b['format']}" for b in formatted[:4]) + (f", display units {bp['display_units']}" if bp.get("display_units") else "") + ".")
    numeric_values = [
        b for b in bp.get("bindings") or []
        if b.get("role") in ("Y", "Values", "Data") and (b.get("kind") == "measure" or b.get("aggregation")) and not b.get("is_text") and not str(b.get("format") or "").startswith("date") and same_field(b)
    ]
    is_percent = (
        "number-percent" in encoding_blob
        or any(str(b.get("format") or "").startswith("percent") for b in numeric_values)
        or "%" in str(target.get("title") or "")
    )
    if numeric_values and not is_percent and (bp.get("display_units") or "").startswith("auto") and target.get("lakeview_type") == "counter" and "compact" not in encoding_blob:
        gaps.append(f"Show {label} in compact units (e.g. 22M), never truncated with an ellipsis.")
    missing_colors = {name: hex_ for name, hex_ in (bp.get("series_colors") or {}).items() if hex_.lower() not in json.dumps(widget).lower()}
    if missing_colors:
        gaps.append(f"Set the series colours of {label}: " + ", ".join(f"{k} = {v}" for k, v in missing_colors.items()) + ".")
    if target.get("lakeview_type") == "counter" and int((widget.get("_position") or {}).get("width") or 2) < 2:
        gaps.append(f"Widen {label} to at least 2 of 6 columns so its value is not cut off.")
    if bp.get("pbi_visual_type") == "pieChart" and "donut" in json.dumps(spec).lower():
        gaps.append(f"Draw {label} as a solid pie, not a donut.")
    label_encoding = encodings.get("label") if isinstance(encodings.get("label"), dict) else {}
    if bp.get("data_labels") is True and target.get("lakeview_type") != "counter" and not label_encoding.get("show"):
        gaps.append(f"Turn on data labels for {label}.")
    extras = bp.get("extras") or {}
    if extras.get("row_hierarchy") and target.get("lakeview_type") != "pivot":
        gaps.append(f"Rebuild {label} as a pivot with rows {' > '.join(extras['row_hierarchy'])}, formatted values and a grand total.")
    return gaps


def _platform_limits(source: dict[str, Any]) -> list[str]:
    bp = source.get("blueprint") or {}
    extras = bp.get("extras") or {}
    where = f"'{source['title']}' on page '{source['page']}'"
    limits: list[str] = []
    label_style = str(extras.get("label_style") or "").lower()
    if "data value" in label_style and "percent" in label_style:
        limits.append(f"{where}: AI/BI slice labels show one field, so Power BI's combined 'value (percent)' label needs a percent-share measure.")
    if bp.get("pbi_visual_type") == "gauge":
        limits.append(f"{where}: AI/BI has no gauge; shown as a counter with a target.")
    if extras.get("data_bar_columns"):
        limits.append(f"{where}: AI/BI pivots have no data bars; colour scales are the closest equivalent.")
    if extras.get("sentiment_colors"):
        limits.append(f"{where}: AI/BI waterfalls cannot colour increases and decreases separately, so Power BI's increase/decrease/total colours are not reproduced.")
    return limits


def _widget_field_names(widget: dict[str, Any]) -> set[str]:
    return {_norm(re.sub(r"^\w+\((.*)\)$", r"\1", f)) for f in re.findall(r'"fieldName"\s*:\s*"([^"]+)"', json.dumps(widget))}


def _widget_fields(widget: dict[str, Any]) -> set[str]:
    return {_norm(f) for f in re.findall(r'"(?:fieldName|displayName)"\s*:\s*"([^"]+)"', json.dumps(widget))}


def parse_dashboard(serialized: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(serialized, dict):
        return serialized
    if isinstance(serialized, str) and serialized.strip():
        try:
            return json.loads(serialized)
        except Exception:
            return {}
    return {}


def match_visuals(source_visual_spec: dict[str, Any], target_doc: dict[str, Any]) -> dict[str, Any]:
    src_pages = source_visual_spec.get("pages") or []
    src_data_visuals: list[dict[str, Any]] = []
    src_slicers: list[dict[str, str]] = []
    for pg in src_pages:
        pg_name = str(pg.get("page_name") or pg.get("name") or "")
        for sl in pg.get("slicers") or []:
            src_slicers.append({"page": pg_name, "label": str(sl.get("title") or sl.get("field") or "Slicer")})
        for v in pg.get("visuals") or []:
            vt = str(v.get("visual_type") or v.get("type") or "")
            if vt in _DECORATIVE_PBI:
                continue
            if vt == "slicer":
                if not any(s["page"] == pg_name and s["label"] == str(v.get("title") or "") for s in src_slicers):
                    src_slicers.append({"page": pg_name, "label": str(v.get("title") or "Slicer")})
                continue
            src_data_visuals.append(
                {
                    "page": pg_name,
                    "title": str((v.get("blueprint") or {}).get("title") or v.get("title") or vt),
                    "pbi_type": vt,
                    "expected_lakeview_type": "counter"
                    if str((v.get("blueprint") or {}).get("databricks_widget") or "").startswith("counter")
                    else _PBI_TO_LAKEVIEW_TYPE.get(vt, "bar" if vt in _NON_NATIVE_AI_PBI else "other"),
                    "blueprint": v.get("blueprint") or {},
                }
            )

    tgt_data_widgets: list[dict[str, Any]] = []
    tgt_filter_widgets: list[dict[str, str]] = []
    for pg in target_doc.get("pages") or []:
        pg_name = str(pg.get("displayName") or pg.get("name") or "")
        for item in pg.get("layout") or []:
            w = {**(item.get("widget") or {}), "_position": item.get("position") or {}}
            cat = _lakeview_widget_category(w)
            title = _lakeview_widget_title(w)
            if cat == "text":
                continue
            if cat == "filter":
                tgt_filter_widgets.append({"page": pg_name, "title": title})
            else:
                tgt_data_widgets.append({"page": pg_name, "title": title, "lakeview_type": cat, "widget": w, "layout_item": item})

    page_fields: dict[str, set[str]] = {}
    for tw in tgt_data_widgets:
        page_fields.setdefault(tw["page"], set()).update(_widget_field_names(tw.get("widget") or {}))
    for tw in tgt_data_widgets:
        tw["page_fields"] = page_fields.get(tw["page"], set())
    remaining_tgt = list(tgt_data_widgets)
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    matched_visuals: list[dict[str, str]] = []
    substituted_visuals: list[dict[str, str]] = []
    missing_visuals: list[dict[str, str]] = []
    unbuildable_limits: list[str] = []

    def _same_page(src_page: str, tgt_page: str) -> bool:
        a, b = _norm(src_page), _norm(tgt_page)
        return bool(a and b and (a == b or a in b or b in a))

    def _same_title(src_title: str, tgt_title: str) -> bool:
        a, b = _norm(src_title), _norm(tgt_title)
        return bool(a and b and (a == b or a in b or b in a))

    for sv in sorted(src_data_visuals, key=lambda v: -len((v.get("blueprint") or {}).get("bindings") or [])):
        exp_t = sv["expected_lakeview_type"]
        source_fields = {_norm(b["label"]) for b in (sv.get("blueprint") or {}).get("bindings") or []}
        same_type = [i for i, tw in enumerate(remaining_tgt) if _same_page(sv["page"], tw["page"]) and tw["lakeview_type"] == exp_t]
        same_type.sort(key=lambda i: -len(source_fields & _widget_fields(remaining_tgt[i].get("widget") or {})))
        candidates = (
            [i for i, tw in enumerate(remaining_tgt) if _same_page(sv["page"], tw["page"]) and _same_title(sv["title"], tw["title"])],
            same_type,
            [i for i, tw in enumerate(remaining_tgt) if _same_title(sv["title"], tw["title"])],
        )
        hit_idx = next((c[0] for c in candidates if c), None)
        if hit_idx is not None:
            tw = remaining_tgt.pop(hit_idx)
            pairs.append((sv, tw))
            extra_values = sum(1 for b in (sv.get("blueprint") or {}).get("bindings") or [] if b.get("role") == "Data") - 1
            if exp_t == "counter" and extra_values > 0:
                for _ in range(extra_values):
                    source_props = {_norm(str(b.get("field") or "").split("[")[-1].rstrip("]")) for b in (sv.get("blueprint") or {}).get("bindings") or [] if b.get("role") == "Data"}
                    more = next(
                        (
                            i for i, w in enumerate(remaining_tgt)
                            if w["lakeview_type"] == "counter" and _same_page(sv["page"], w["page"]) and source_props & _widget_field_names(w.get("widget") or {})
                        ),
                        None,
                    )
                    if more is None:
                        break
                    pairs.append((sv, remaining_tgt.pop(more)))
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
        elif _unbuildable_reason(sv["pbi_type"]):
            unbuildable_limits.append(f"'{sv['title']}' on page '{sv['page']}': {_unbuildable_reason(sv['pbi_type'])}")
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
    return {
        "src_data_visuals": src_data_visuals,
        "src_slicers": src_slicers,
        "tgt_data_widgets": tgt_data_widgets,
        "tgt_filter_widgets": tgt_filter_widgets,
        "pairs": pairs,
        "matched": matched_visuals,
        "substituted": substituted_visuals,
        "missing": missing_visuals,
        "unbuildable_limits": unbuildable_limits,
    }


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
    target_doc = parse_dashboard(target_serialized_dashboard)
    has_target = bool(target_doc.get("pages"))

    tgt_canvas_pages = [
        p for p in (target_doc.get("pages") or [])
        if str(p.get("pageType") or "PAGE_TYPE_CANVAS") != "PAGE_TYPE_GLOBAL_FILTERS"
    ]
    tgt_page_names = [str(p.get("displayName") or p.get("name") or "") for p in tgt_canvas_pages]
    tgt_page_norms = {_norm(n): n for n in tgt_page_names}

    src_page_names = [str(p.get("page_name") or p.get("name") or f"Page {i + 1}") for i, p in enumerate(src_pages)]
    matched_pages: list[str] = []
    missing_pages: list[str] = []
    for sp in src_page_names:
        sn = _norm(sp)
        if sn in tgt_page_norms or any(sn and (sn in tn or tn in sn) for tn in tgt_page_norms):
            matched_pages.append(sp)
        else:
            missing_pages.append(sp)

    if not src_page_names:
        pages_score = 100 if has_target else 0
    elif not matched_pages:
        pages_score = 0
    else:
        pages_score = round(100 * len(matched_pages) / len(src_page_names))

    matching = match_visuals(source_visual_spec, target_doc)
    src_data_visuals = matching["src_data_visuals"]
    src_slicers = matching["src_slicers"]
    tgt_data_widgets = matching["tgt_data_widgets"]
    tgt_filter_widgets = matching["tgt_filter_widgets"]
    matched_visuals = matching["matched"]
    substituted_visuals = matching["substituted"]
    missing_visuals = matching["missing"]
    unbuildable_limits = matching["unbuildable_limits"]
    fidelity_gaps = list(dict.fromkeys(gap for sv, tw in matching["pairs"] for gap in _widget_fidelity_gaps(sv, tw)))

    if not src_data_visuals:
        visuals_score = 100 if has_target else 0
    else:
        # Full credit for exact matches, 75% credit for clean substitutions
        earned = len(matched_visuals) + 0.75 * len(substituted_visuals)
        buildable = max(1, len(src_data_visuals) - len(unbuildable_limits))
        visuals_score = min(100, round(100 * earned / buildable))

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
    v6_compile_recs = [r for r in parity_records if r.check_code == "V6_COMPILE"]
    compile_drops = [d for r in v6_compile_recs for d in (r.diffs or [])]
    v4_recs = [r for r in parity_records if r.check_code.startswith("V4")]
    v4_pass = sum(1 for r in v4_recs if r.status == CheckStatus.PASS)
    v4_fail = sum(1 for r in v4_recs if r.status == CheckStatus.FAIL)
    v4_review = sum(1 for r in v4_recs if r.status == CheckStatus.REVIEW)
    parity_measured = bool(v4_recs)
    if v4_recs:
        parity_score: int | None = round(100 * (v4_pass + 0.5 * v4_review) / len(v4_recs))
        parity_status = "failed" if v4_fail > 0 else ("review" if v4_review > 0 else "passed")
    else:
        parity_score = None
        parity_status = "not_measured"

    # Weighted Overall Accuracy Score (V4 parity failure acts as a hard ceiling)
    dataset_count = len(target_doc.get("datasets") or [])
    is_empty_compile = (not has_target) or (not src_pages) or (dataset_count == 0 and len(tgt_data_widgets) == 0)
    compile_status = "not_compiled" if is_empty_compile else "compiled"
    if is_empty_compile:
        overall_score = 0
    elif parity_score is None:
        shape_weighted = 0.20 * pages_score + 0.30 * visuals_score + 0.15 * filters_score + 0.10 * colors_score
        overall_score = round(shape_weighted / 0.75)
    else:
        raw_overall = round(
            0.20 * pages_score
            + 0.30 * visuals_score
            + 0.15 * filters_score
            + 0.10 * colors_score
            + 0.25 * parity_score
        )
        overall_score = min(raw_overall, parity_score) if v4_fail > 0 else raw_overall

    # Build actionable Genie Code polish prompt for any gaps
    gap_notes: list[str] = []
    if missing_pages:
        gap_notes.append(f"Add missing page tab(s): {', '.join(missing_pages)}.")
    unused_tabs = list(range(len(tgt_page_names)))
    present_order: list[int] = []
    for sp in src_page_names:
        key = _norm(sp)
        tab = next((i for i in unused_tabs if _norm(tgt_page_names[i]) == key), None)
        if tab is None:
            tab = next((i for i in unused_tabs if key and _norm(tgt_page_names[i]) and (key in _norm(tgt_page_names[i]) or _norm(tgt_page_names[i]) in key)), None)
        if tab is not None:
            unused_tabs.remove(tab)
            present_order.append(tab)
    if len(present_order) > 1 and present_order != sorted(present_order):
        gap_notes.append(f"Reorder the page tabs to match Power BI: {', '.join(src_page_names)}.")
    gap_notes.extend(fidelity_gaps[:12])
    platform_limits = [limit for sv in src_data_visuals for limit in _platform_limits(sv)] + unbuildable_limits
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
    if v4_fail > 0:
        gap_notes.append(f"Resolve {v4_fail} failed V4 numeric parity check(s) before promotion.")
    elif has_target and not parity_measured:
        gap_notes.append("Run live V4 numeric parity checks (data parity is currently not measured).")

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
        "status": compile_status,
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
            "measured": parity_measured,
            "status": parity_status,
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
        "compile_drops": compile_drops,
        "gap_notes": gap_notes,
        "platform_limits": platform_limits,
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


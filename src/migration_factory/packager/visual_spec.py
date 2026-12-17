"""
Power BI Visual Layout, Chart Type & Theme Color Palette Extractor.

Extracts exact chart types, grid positions, theme colors, and per-visual hex colors
directly from Power BI Report/Layout and StaticResources (BaseTheme/CustomTheme JSON),
so both Genie Code `/importBI` prompts and Lakeview `.lvdash.json` preserve Power BI
visual fidelity even when a workspace cannot auto-export PDFs.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

_HEX_RE = re.compile(r"#([0-9A-Fa-f]{6})(?![0-9A-Fa-f])")

# Standard neutral/chrome greys & pure black/white that shouldn't crowd out chart series colors
_NEUTRAL_HEXES = {
    "#FFFFFF",
    "#000000",
    "#F5F5F5",
    "#F6F6F6",
    "#F2F2F2",
    "#EDEDED",
    "#E6E6E6",
    "#E5E5E5",
    "#DDDFE7",
    "#CCCCCC",
    "#C7C8CE",
    "#B3B3B3",
    "#999999",
    "#808080",
    "#666666",
    "#4D4D4D",
    "#333333",
    "#1A1A1A",
}

_DECORATIVE_VISUALS = {"basicShape", "shape", "actionButton", "image", "textbox", "pageNavigator", "bookmarkNavigator"}

# Power BI Classic Default Theme palette (Teal, Charcoal, Coral, Gold, Slate, Sky, Peach, Plum)
_PBI_DEFAULT_PALETTE = [
    "#01B8AA",
    "#374649",
    "#FD625E",
    "#F2C80F",
    "#5F6B6D",
    "#8AD4EB",
    "#FE9666",
    "#A66999",
]


def _is_low_saturation_grey(hex_color: str) -> bool:
    if hex_color in _NEUTRAL_HEXES:
        return True
    try:
        r = int(hex_color[1:3], 16)
        g = int(hex_color[3:5], 16)
        b = int(hex_color[5:7], 16)
        # Near-grey (R, G, B within 12 units of each other)
        return max(r, g, b) - min(r, g, b) <= 12
    except Exception:
        return False


def _extract_title(sv: dict[str, Any]) -> str:
    try:
        for obj in ((sv.get("vcObjects") or {}).get("title")) or []:
            lit = (((obj.get("properties") or {}).get("text") or {}).get("expr") or {}).get("Literal") or {}
            val = str(lit.get("Value") or "").strip().strip("'\"")
            if val:
                return val
    except Exception:
        pass
    return ""


def _extract_hex_colors(obj: Any) -> list[str]:
    if not obj:
        return []
    raw = json.dumps(obj)
    out: list[str] = []
    seen: set[str] = set()
    for m in _HEX_RE.finditer(raw):
        h = f"#{m.group(1).upper()}"
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def _format_filter_condition(cond: dict[str, Any], f_from: dict[str, str], cmp_ops: dict[int, str], negated: bool = False) -> list[str]:
    """Formats a Power BI filter condition node including In, Comparison, Not, And, Or."""
    if not isinstance(cond, dict):
        return []
    if "Not" in cond:
        inner = (cond.get("Not") or {}).get("Expression") or {}
        return _format_filter_condition(inner, f_from, cmp_ops, negated=not negated)
    if "And" in cond or "Or" in cond:
        op_node = cond.get("And") or cond.get("Or") or {}
        return (
            _format_filter_condition(op_node.get("Left") or {}, f_from, cmp_ops, negated=negated)
            + _format_filter_condition(op_node.get("Right") or {}, f_from, cmp_ops, negated=negated)
        )
    if "In" in cond:
        in_n = cond["In"]
        exprs = in_n.get("Expressions") or []
        vals = in_n.get("Values") or []
        if not exprs or not vals:
            return []
        col_n = (exprs[0] or {}).get("Column") or {}
        src = (((col_n.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
        ent = f_from.get(src, src)
        prop = str(col_n.get("Property") or "")
        rendered_vals = [
            str((vrow[0] or {}).get("Literal", {}).get("Value", "")).rstrip("LDM")
            for vrow in vals[:6]
            if isinstance(vrow, list) and vrow
        ]
        if ent and prop and rendered_vals:
            suffix = ", …" if len(vals) > 6 else ""
            op_kw = "NOT IN" if negated else "IN"
            return [f"{ent}[{prop}] {op_kw} ({', '.join(rendered_vals)}{suffix})"]
    if "Comparison" in cond:
        cmp_n = cond["Comparison"]
        ck = int(cmp_n.get("ComparisonKind", -1))
        op = cmp_ops.get(ck)
        if negated and op:
            inv_ops = {"=": "!=", ">": "<=", ">=": "<", "<": ">=", "<=": ">"}
            op = inv_ops.get(op, f"NOT {op}")
        col_n = (cmp_n.get("Left") or {}).get("Column") or {}
        src = (((col_n.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
        ent = f_from.get(src, src)
        prop = str(col_n.get("Property") or "")
        lit = str((cmp_n.get("Right") or {}).get("Literal", {}).get("Value", "")).rstrip("LDM")
        if ent and prop and op and lit:
            return [f"{ent}[{prop}] {op} {lit}"]
    return []


def _parse_pbi_filters(raw_filters: Any) -> list[str]:
    """Parses Power BI report/page/visual filters JSON into concise human-readable predicates."""
    if not raw_filters:
        return []
    try:
        flist = json.loads(raw_filters) if isinstance(raw_filters, str) else raw_filters
    except Exception:
        return []
    if not isinstance(flist, list):
        return []

    cmp_ops = {0: "=", 1: ">", 2: ">=", 3: "<", 4: "<="}
    out: list[str] = []
    for f in flist:
        if not isinstance(f, dict):
            continue
        fnode = f.get("filter") or {}
        f_from = {str(x.get("Name")): str(x.get("Entity")) for x in (fnode.get("From") or []) if x.get("Name") and x.get("Entity")}
        for w in fnode.get("Where") or []:
            out.extend(_format_filter_condition((w or {}).get("Condition") or {}, f_from, cmp_ops))
    return list(dict.fromkeys(out))


def _extract_textbox_text(sv: dict[str, Any]) -> str:
    """Extracts readable title/banner text from a Power BI textbox visual."""
    chunks: list[str] = []
    try:
        for gen in ((sv.get("objects") or {}).get("general")) or []:
            for para in ((gen.get("properties") or {}).get("paragraphs")) or []:
                for run in (para.get("textRuns") or []):
                    val = str((run or {}).get("value") or "").strip()
                    if val and not (val.startswith("{") and "propertyIdentifier" in val):
                        chunks.append(val)
    except Exception:
        pass
    return " ".join(chunks).strip()[:160]


def _normalize_row_grid_widths(visuals: list[dict[str, Any]]) -> None:
    """Ensures visuals sharing a horizontal row never exceed 6 logical columns."""
    visible = [v for v in visuals if not v.get("bookmark_hidden")]
    rows: list[list[dict[str, Any]]] = []
    for v in sorted(visible, key=lambda x: (x["y"], x["x"])):
        placed = False
        for row in rows:
            ref_y = sum(r["y"] for r in row) / len(row)
            if abs(v["y"] - ref_y) <= 60:
                row.append(v)
                placed = True
                break
        if not placed:
            rows.append([v])
    for row in rows:
        shrunk = False
        while sum(v["grid_w"] for v in row) > 6:
            widest = max(row, key=lambda v: v["grid_w"])
            if widest["grid_w"] <= 1:
                break
            widest["grid_w"] -= 1
            shrunk = True
        has_overlap = any(row[i]["grid_x"] + row[i]["grid_w"] > row[i + 1]["grid_x"] for i in range(len(row) - 1))
        if shrunk or (len(row) > 1 and sum(v["grid_w"] for v in row) <= 6 and has_overlap):
            cursor = 0
            for v in row:
                v["grid_x"] = min(cursor, 6 - v["grid_w"])
                cursor += v["grid_w"]


def extract_visual_spec(
    report_json: dict[str, Any],
    static_resources: dict[str, bytes] | None = None,
    report_name: str = "",
) -> dict[str, Any]:
    """Extracts Power BI theme, brand/series color palette, chart inventory, and per-page layout."""
    static_res = static_resources or {}
    cfg_raw = report_json.get("config")
    cfg = json.loads(cfg_raw) if isinstance(cfg_raw, str) else (cfg_raw or {})
    theme_coll = cfg.get("themeCollection") or {}
    theme_name = str(
        (theme_coll.get("customTheme") or {}).get("name")
        or (theme_coll.get("baseTheme") or {}).get("name")
        or "Default Power BI Theme"
    )

    theme_data_colors: list[str] = []
    bg_color = ""
    fg_color = ""
    canvas_bg_color = ""
    widget_bg_color = ""

    # 1. Inspect theme JSONs embedded in StaticResources — Custom/BuiltIn themes MUST take precedence over BaseThemes!
    custom_theme_name = str((theme_coll.get("customTheme") or {}).get("name") or "").lower()
    base_theme_name = str((theme_coll.get("baseTheme") or {}).get("name") or "").lower()

    def _theme_priority(item: tuple[str, bytes]) -> tuple[int, str]:
        pl = item[0].lower()
        if "registeredresources/" in pl:
            return (0, pl)
        if custom_theme_name and custom_theme_name in pl:
            return (1, pl)
        if "builtinthemes/" in pl:
            return (2, pl)
        if "basethemes/" in pl or (base_theme_name and base_theme_name in pl):
            return (4, pl)
        return (3, pl)

    custom_data_colors: list[str] = []
    base_data_colors: list[str] = []
    for path, raw_bytes in sorted(static_res.items(), key=_theme_priority):
        if not path.lower().endswith(".json"):
            continue
        is_base = "basethemes/" in path.lower()
        try:
            tdoc = json.loads(raw_bytes.decode("utf-8-sig", errors="ignore"))
            if isinstance(tdoc, dict):
                if tdoc.get("name") and (not is_base or theme_name == "Default Power BI Theme"):
                    theme_name = str(tdoc["name"])
                target_bucket = base_data_colors if is_base else custom_data_colors
                for c in tdoc.get("dataColors") or []:
                    if isinstance(c, str) and _HEX_RE.match(c.strip()):
                        h = c.strip().upper()[:7]
                        if h not in target_bucket:
                            target_bucket.append(h)
                if not bg_color and isinstance(tdoc.get("background"), str) and _HEX_RE.match(tdoc["background"]):
                    if not is_base:
                        bg_color = tdoc["background"].upper()[:7]
                if not fg_color and isinstance(tdoc.get("foreground"), str) and _HEX_RE.match(tdoc["foreground"]):
                    if not is_base:
                        fg_color = tdoc["foreground"].upper()[:7]
                vs = tdoc.get("visualStyles") or {}
                if isinstance(vs, dict) and not is_base:
                    page_vs = (vs.get("page") or {}).get("*") or {}
                    for key in ("background", "outspace"):
                        for entry in (page_vs.get(key) or []):
                            cols = _extract_hex_colors(entry)
                            if cols and not canvas_bg_color:
                                canvas_bg_color = cols[0]
                    star_vs = (vs.get("*") or {}).get("*") or {}
                    for entry in (star_vs.get("background") or []):
                        cols = _extract_hex_colors(entry)
                        if cols and not widget_bg_color:
                            widget_bg_color = cols[0]
        except Exception:
            continue

    # Use custom/built-in theme palette cleanly without letting BaseTheme (#118DFF) crowd out the report's actual theme
    theme_data_colors = custom_data_colors if custom_data_colors else base_data_colors

    # 2. Extract report-level global filters & walk every page / visual container
    report_filters = _parse_pbi_filters(report_json.get("filters"))
    visual_type_counts: dict[str, int] = {}
    accent_colors: list[str] = []
    all_explicit_colors: list[str] = []
    pages_out: list[dict[str, Any]] = []

    # Detect whether the report uses pageNavigator / bookmarkNavigator buttons to expose hidden Default pages
    has_page_nav = False
    for sec in report_json.get("sections") or []:
        for vc in sec.get("visualContainers") or []:
            try:
                vcfg = json.loads(vc.get("config") or "{}") if isinstance(vc.get("config"), str) else (vc.get("config") or {})
            except Exception:
                continue
            vt_nav = str(((vcfg.get("singleVisual") or {}).get("visualType")) or "")
            if vt_nav in ("pageNavigator", "actionButton"):
                has_page_nav = True
                break
        if has_page_nav:
            break

    for s_idx, sec in enumerate(report_json.get("sections") or []):
        page_name = str(sec.get("displayName") or f"Page {s_idx + 1}")
        sec_cfg_raw = sec.get("config")
        sec_cfg = json.loads(sec_cfg_raw) if isinstance(sec_cfg_raw, str) else (sec_cfg_raw or {})
        pb_type = str(((sec_cfg.get("pageBinding") or {}).get("type")) or "Default").strip().lower()
        is_hidden_tab = int(sec_cfg.get("visibility", 0)) == 1
        # Skip Tooltip & Drillthrough helper pages; only keep hidden Default pages when report uses page navigation
        if page_name.strip().lower() in ("tooltip", "tooltips") or pb_type in ("tooltip", "drillthrough"):
            continue
        if is_hidden_tab and not has_page_nav:
            continue
        page_w = int(sec.get("width") or 1280)
        page_h = int(sec.get("height") or 720)
        # Extract explicit page canvas background (e.g., dark charcoal #3B3B3B canvases)
        sec_objs = sec_cfg.get("objects") or {}
        if isinstance(sec_objs, dict) and not canvas_bg_color:
            for bg_key in ("background", "outspace"):
                cols = _extract_hex_colors(sec_objs.get(bg_key))
                if cols:
                    canvas_bg_color = cols[0]
                    break
        page_filters = _parse_pbi_filters(sec.get("filters"))
        page_visuals: list[dict[str, Any]] = []
        page_slicers: list[dict[str, Any]] = []
        page_headers: list[str] = []
        has_bookmark_nav = any(
            str(
                (
                    (
                        json.loads(vc.get("config") or "{}")
                        if isinstance(vc.get("config"), str)
                        else (vc.get("config") or {})
                    ).get("singleVisual")
                    or {}
                ).get("visualType")
                or ""
            )
            == "bookmarkNavigator"
            for vc in (sec.get("visualContainers") or [])
        )

        for vc in sec.get("visualContainers") or []:
            try:
                vcfg = json.loads(vc.get("config") or "{}") if isinstance(vc.get("config"), str) else (vc.get("config") or {})
            except Exception:
                continue
            sv = vcfg.get("singleVisual") or {}
            vt = str(sv.get("visualType") or "")
            if not vt:
                continue
            is_bm_hidden = str((sv.get("display") or {}).get("mode") or "").lower() == "hidden"
            if is_bm_hidden and (not has_bookmark_nav or vt in _DECORATIVE_VISUALS):
                continue
            visual_type_counts[vt] = visual_type_counts.get(vt, 0) + 1

            # Capture readable banner/header textboxes so Genie Code preserves section headings
            if vt == "textbox":
                txt = _extract_textbox_text(sv)
                if txt and txt not in page_headers:
                    page_headers.append(txt)
                continue

            if vt in _DECORATIVE_VISUALS:
                continue

            # Capture slicers explicitly with their bound field & position
            if vt == "slicer":
                s_fields: list[str] = []
                for role, items in (sv.get("projections") or {}).items():
                    if isinstance(items, list):
                        for it in items:
                            qref = str((it or {}).get("queryRef") or "")
                            if qref:
                                s_fields.append(qref)
                page_slicers.append(
                    {
                        "title": _extract_title(sv) or (s_fields[0] if s_fields else "Slicer"),
                        "fields": s_fields,
                        "x": round(float(vc.get("x") or 0), 1),
                        "y": round(float(vc.get("y") or 0), 1),
                        "width": round(float(vc.get("width") or 0), 1),
                        "height": round(float(vc.get("height") or 0), 1),
                        "filters": _parse_pbi_filters(vc.get("filters")),
                    }
                )
                continue

            # Extract explicit series/dataPoint colors ONLY from active selectors matching this visual's actual Select columns
            # (Power BI ignores orphaned selectors referencing columns no longer bound to the visual)
            pq = sv.get("prototypeQuery") or {}
            src_map = {str(f.get("Name")): str(f.get("Entity")) for f in (pq.get("From") or []) if f.get("Name") and f.get("Entity")}
            bound_cols: set[tuple[str, str]] = set()
            bound_select_names: set[str] = set()
            select_name_map: dict[str, str] = {}
            for sel in pq.get("Select") or []:
                sel_name = str(sel.get("Name") or "")
                if sel_name:
                    bound_select_names.add(sel_name)
                col_n = sel.get("Column") or sel.get("Measure") or ((sel.get("Aggregation") or {}).get("Expression") or {}).get("Column") or {}
                src_a = (((col_n.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
                prop_n = str(col_n.get("Property") or "")
                if src_a in src_map and prop_n:
                    if sel.get("Column"):
                        bound_cols.add((src_map[src_a], prop_n))
                    if sel_name:
                        select_name_map[sel_name] = f"{src_map[src_a]}.{prop_n}"

            active_dp_entries: list[Any] = []
            for dp_entry in ((sv.get("objects") or {}).get("dataPoint") or []):
                if not isinstance(dp_entry, dict):
                    continue
                # Skip conditional-formatting FillRule gradients (not categorical series colors)
                fill_expr = (((dp_entry.get("properties") or {}).get("fill") or {}).get("solid") or {}).get("color", {}).get("expr", {})
                if isinstance(fill_expr, dict) and "FillRule" in fill_expr:
                    continue
                sel_node = dp_entry.get("selector")
                if not sel_node:
                    active_dp_entries.append(dp_entry)
                    continue
                if isinstance(sel_node, dict) and "metadata" in sel_node:
                    if str(sel_node["metadata"]) in bound_select_names:
                        active_dp_entries.append(dp_entry)
                    continue
                sel_json = json.dumps(sel_node)
                sel_pairs = set(
                    re.findall(r'"Entity"\s*:\s*"([^"]+)"[^}]*"Property"\s*:\s*"([^"]+)"', sel_json)
                )
                # Accept matches on bound columns OR scopeId/data selectors (Power BI series-value overrides like Female / 30-49)
                if (sel_pairs and (sel_pairs & bound_cols)) or (isinstance(sel_node, dict) and "data" in sel_node and not sel_pairs):
                    active_dp_entries.append(dp_entry)

            dp_colors = _extract_hex_colors(active_dp_entries)
            # Also resolve Power BI ThemeDataColor references (ColorId 2..N -> theme_data_colors[ColorId - 2])
            for dp_entry in active_dp_entries:
                try:
                    tdc = (
                        (((dp_entry.get("properties") or {}).get("fill") or {}).get("solid") or {})
                        .get("color", {})
                        .get("expr", {})
                        .get("ThemeDataColor")
                    )
                    if isinstance(tdc, dict) and "ColorId" in tdc:
                        cid = int(tdc["ColorId"])
                        idx = cid - 2
                        if 0 <= idx < len(theme_data_colors):
                            resolved_hex = theme_data_colors[idx]
                            if resolved_hex not in dp_colors:
                                dp_colors.append(resolved_hex)
                except Exception:
                    continue
            for h in dp_colors:
                if h not in all_explicit_colors:
                    all_explicit_colors.append(h)
                if not _is_low_saturation_grey(h) and h not in accent_colors:
                    accent_colors.append(h)

            # Extract bound field names from projections
            proj_fields: list[str] = []
            for role, items in (sv.get("projections") or {}).items():
                if not isinstance(items, list):
                    continue
                for it in items:
                    qref = str((it or {}).get("queryRef") or "")
                    if qref:
                        if qref in select_name_map and ("." not in qref or qref.startswith("select")):
                            qref = select_name_map[qref]
                        proj_fields.append(f"{role}:{qref}")

            vx = round(float(vc.get("x") or 0), 1)
            vy = round(float(vc.get("y") or 0), 1)
            vw = round(float(vc.get("width") or 0), 1)
            vh = round(float(vc.get("height") or 0), 1)
            min_gw = 1 if vt in ("card", "kpi", "multiRowCard") else 2
            grid_w = max(min_gw, min(6, round((vw / max(page_w, 1)) * 6))) if vw > 0 else 3
            grid_x = max(0, min(6 - grid_w, round((vx / max(page_w, 1)) * 6))) if vw > 0 else 0
            v_title = _extract_title(sv) or vt
            joined_meta = f"{v_title} {' '.join(proj_fields)}".lower()
            is_pct = any(tok in joined_meta for tok in ("%", "pct", "percent", "yoy", "share", "rate", "ratio"))
            uses_month = any(tok in joined_meta for tok in ("month", "quarter", "weekday"))
            if not widget_bg_color:
                wbg = _extract_hex_colors((sv.get("vcObjects") or {}).get("background"))
                if wbg:
                    widget_bg_color = wbg[0]

            page_visuals.append(
                {
                    "title": v_title,
                    "visual_type": vt,
                    "x": vx,
                    "y": vy,
                    "width": vw,
                    "height": vh,
                    "grid_x": grid_x,
                    "grid_w": grid_w,
                    "is_percentage": is_pct,
                    "needs_chronological_sort": uses_month,
                    "fields": proj_fields[:8],
                    "filters": _parse_pbi_filters(vc.get("filters")),
                    "colors": [h for h in dp_colors if not _is_low_saturation_grey(h)][:6],
                    "bookmark_hidden": is_bm_hidden,
                }
            )

        if is_hidden_tab and not page_visuals:
            continue
        _normalize_row_grid_widths(page_visuals)
        pages_out.append(
            {
                "section_name": str(sec.get("name") or ""),
                "page_name": page_name,
                "navigated_hidden": is_hidden_tab,
                "width": page_w,
                "height": page_h,
                "header_texts": page_headers[:6],
                "page_filters": page_filters,
                "slicers": page_slicers,
                "data_visual_count": len(page_visuals),
                "visuals": page_visuals,
            }
        )

    # Combine theme dataColors + explicitly bound accent colors:
    # Keep theme's primary color first, elevate visual-bound ThemeDataColor/hex overrides right behind it, then remaining theme colors.
    palette: list[str] = []
    ordered_candidates = (
        (theme_data_colors[:1] + accent_colors + theme_data_colors[1:])
        if theme_data_colors and accent_colors
        else (theme_data_colors + accent_colors)
    )
    for c in ordered_candidates:
        if c not in palette:
            palette.append(c)
    if not palette:
        palette = list(_PBI_DEFAULT_PALETTE)

    data_visual_types = {k: v for k, v in visual_type_counts.items() if k not in _DECORATIVE_VISUALS}

    return {
        "report_name": report_name,
        "theme_name": theme_name,
        "color_palette": palette[:12],
        "background_color": bg_color or "#FFFFFF",
        "canvas_background_color": canvas_bg_color or bg_color or "#FFFFFF",
        "widget_background_color": widget_bg_color or "#FFFFFF",
        "foreground_color": fg_color or "#1A1A1A",
        "all_explicit_colors": all_explicit_colors[:20],
        "report_filters": report_filters,
        "visual_type_counts": data_visual_types,
        "total_visual_containers": sum(visual_type_counts.values()),
        "pages": pages_out,
    }


def render_pdf_to_pngs(pdf_path: str | Path, out_dir: str | Path | None = None, max_pages: int = 3) -> list[str]:
    """Renders up to `max_pages` of a Power BI reference PDF to PNG files for `genie exec -i` visual grounding."""
    p = Path(pdf_path)
    if not p.exists() or p.stat().st_size == 0:
        return []
    target_dir = Path(out_dir) if out_dir else p.parent / "screenshots"
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = p.stem

    existing = sorted(str(f) for f in target_dir.glob(f"{stem}_page*.png") if f.is_file() and f.stat().st_size > 0)
    if existing:
        return existing[:max_pages]

    # 1. Prefer pdftoppm (poppler) for multi-page rendering when installed
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        prefix = str(target_dir / f"{stem}_page")
        try:
            subprocess.run(
                [pdftoppm, "-png", "-r", "150", "-f", "1", "-l", str(max_pages), str(p), prefix],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            rendered = sorted(str(f) for f in target_dir.glob(f"{stem}_page*.png") if f.is_file() and f.stat().st_size > 0)
            if rendered:
                return rendered[:max_pages]
        except Exception:
            pass

    # 2. Built-in macOS sips fallback (renders page 1 cleanly with zero extra dependencies)
    sips = shutil.which("sips")
    if sips:
        out_png = target_dir / f"{stem}_page01.png"
        try:
            subprocess.run(
                [sips, "-s", "format", "png", str(p), "--out", str(out_png)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            if out_png.exists() and out_png.stat().st_size > 0:
                return [str(out_png)]
        except Exception:
            pass

    # 3. PyMuPDF fallback — cross-platform (Windows/Linux/macOS without poppler)
    try:
        try:
            import pymupdf  # type: ignore[import-untyped]
        except ImportError:
            import fitz as pymupdf  # type: ignore[import-untyped,no-redef]

        rendered_fitz: list[str] = []
        with pymupdf.open(str(p)) as doc:
            for idx in range(min(max(0, max_pages), len(doc))):
                pix = doc[idx].get_pixmap(dpi=150)
                out_png = target_dir / f"{stem}_page{idx + 1:02d}.png"
                pix.save(str(out_png))
                if out_png.exists() and out_png.stat().st_size > 0:
                    rendered_fitz.append(str(out_png))
        if rendered_fitz:
            return rendered_fitz
    except Exception:
        pass

    return []


def extract_visual_spec_from_pbit(pbit_path: str | Path, report_name: str = "") -> dict[str, Any]:
    """Loads Report/Layout + StaticResources from a .pbit archive and returns extract_visual_spec()."""
    p = Path(pbit_path)
    if not p.exists():
        return extract_visual_spec({}, {}, report_name=report_name)
    report_json: dict[str, Any] = {}
    static_res: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(p, "r") as zf:
            for member in zf.namelist():
                if member == "Report/Layout":
                    raw = zf.read(member)
                    try:
                        txt = raw.decode("utf-16-le")
                    except UnicodeDecodeError:
                        txt = raw.decode("utf-8", errors="ignore")
                    report_json = json.loads(txt.lstrip("\ufeff").replace("\x00", ""))
                elif member.startswith("Report/StaticResources/"):
                    static_res[member] = zf.read(member)
    except Exception:
        pass
    return extract_visual_spec(report_json, static_res, report_name=report_name)


def format_visual_spec_for_prompt(spec: dict[str, Any], pdf_filename: str | None = None) -> str:
    """Formats a compact, high-signal visual & color instruction block for Genie Code /importBI."""
    name = spec.get("report_name") or "Report"
    palette = spec.get("color_palette") or []
    vt_counts = spec.get("visual_type_counts") or {}
    pages = spec.get("pages") or []

    vt_str = ", ".join(f"{k}×{v}" for k, v in sorted(vt_counts.items(), key=lambda kv: -kv[1])) or "standard visuals"
    pal_str = ", ".join(palette[:8]) if palette else "(Power BI default palette)"

    lines = [f"  - **{name}**:"]
    if pdf_filename:
        lines.append(f"      Visual Reference PDF: `{pdf_filename}` (MATCH exact layout, chart types & colors from this PDF)")
    canvas_bg = spec.get("canvas_background_color") or spec.get("background_color") or "#FFFFFF"
    widget_bg = spec.get("widget_background_color") or "#FFFFFF"
    lines.append(
        f"      Color Palette ({spec.get('theme_name', 'Theme')}): {pal_str} | Canvas BG: {canvas_bg} | Card BG: {widget_bg}"
    )
    lines.append(f"      Chart Types: {vt_str}")
    rep_filters = spec.get("report_filters") or []
    if rep_filters:
        lines.append(f"      Report Filters: {'; '.join(rep_filters[:5])}")
    for pg in pages[:12]:
        v_parts: list[str] = []
        for v in (pg.get("visuals") or [])[:8]:
            gw = v.get("grid_w")
            tags: list[str] = []
            if gw:
                tags.append(f"w={gw}/6")
            if v.get("is_percentage"):
                tags.append("% format + labels")
            if v.get("needs_chronological_sort"):
                tags.append("sort chronologically by MonthNumber")
            if v.get("bookmark_hidden"):
                tags.append("bookmark toggle")
            if v.get("colors"):
                tags.append(f"colors: {'/'.join(v['colors'][:3])}")
            tag_str = f" [{', '.join(tags)}]" if tags else ""
            v_parts.append(f"{v['visual_type']}({v['title'][:28]}){tag_str}")
        v_brief = ", ".join(v_parts)
        slicers = [s["title"] for s in (pg.get("slicers") or [])]
        pg_flts = pg.get("page_filters") or []
        extras: list[str] = []
        if slicers:
            extras.append(f"Slicers: {', '.join(slicers[:4])}")
        if pg_flts:
            extras.append(f"Filters: {'; '.join(pg_flts[:3])}")
        extra_txt = f" | {' | '.join(extras)}" if extras else ""
        pg_tag = " [navigated tab — create as Lakeview page]" if pg.get("navigated_hidden") else ""
        if v_brief or extras:
            lines.append(f"      Page '{pg['page_name']}'{pg_tag}: {v_brief}{extra_txt}")
    return "\n".join(lines)


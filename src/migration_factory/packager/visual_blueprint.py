from __future__ import annotations

import json
import re
from typing import Any

DATABRICKS_WIDGET_FOR_PBI = {
    "card": "counter",
    "cardVisual": "counter (one counter per value)",
    "multiRowCard": "counter (one counter per value)",
    "kpi": "counter with target comparison",
    "gauge": "counter with target comparison (AI/BI has no gauge)",
    "barChart": "bar (horizontal)",
    "clusteredBarChart": "bar (horizontal, grouped)",
    "stackedBarChart": "bar (horizontal, stacked)",
    "hundredPercentStackedBarChart": "bar (horizontal, 100% stacked)",
    "columnChart": "bar (vertical)",
    "clusteredColumnChart": "bar (vertical, grouped)",
    "stackedColumnChart": "bar (vertical, stacked)",
    "hundredPercentStackedColumnChart": "bar (vertical, 100% stacked)",
    "lineChart": "line",
    "areaChart": "area",
    "stackedAreaChart": "area (stacked)",
    "lineClusteredColumnComboChart": "combo (bars + line on secondary axis)",
    "lineStackedColumnComboChart": "combo (stacked bars + line on secondary axis)",
    "pieChart": "pie (solid, no hole)",
    "donutChart": "pie with hole (donut)",
    "scatterChart": "scatter (bubble size when a Size field is bound)",
    "waterfallChart": "waterfall",
    "funnel": "funnel",
    "tableEx": "table",
    "pivotTable": "pivot",
    "map": "point map",
    "filledMap": "choropleth map",
    "azureMap": "point map, or choropleth map when only a region/state field exists",
    "shapeMap": "choropleth map",
    "treemap": "bar (horizontal) — AI/BI has no treemap",
    "slicer": "filter widget",
}

_ROLE_LABELS = {
    "Y": "values",
    "Y2": "line values (secondary axis)",
    "Values": "values",
    "Data": "values",
    "Category": "category axis",
    "Axis": "category axis",
    "Series": "series / legend",
    "Legend": "series / legend",
    "Rows": "rows",
    "Columns": "columns",
    "X": "x axis",
    "Size": "bubble size",
    "Details": "details",
    "TargetValue": "target",
    "MinValue": "minimum",
    "MaxValue": "maximum",
    "Tooltips": "tooltip",
    "Location": "location",
}

_DISPLAY_UNITS = {"0": "auto (compact, e.g. 22M)", "1": "none (full number)", "1000": "thousands (K)", "1000000": "millions (M)", "1000000000": "billions (B)"}


def _literal(node: Any) -> str | None:
    value = (((node or {}).get("expr") or {}).get("Literal") or {}).get("Value")
    if value is None:
        return None
    return str(value).strip("'").rstrip("DL") if re.fullmatch(r"-?\d+(\.\d+)?[DL]", str(value)) else str(value).strip("'")


def _prop(objects: dict[str, Any], obj: str, name: str) -> str | None:
    for entry in objects.get(obj) or []:
        if isinstance(entry, dict) and not entry.get("selector") and name in (entry.get("properties") or {}):
            return _literal(entry["properties"][name])
    return None


def _shade(hex_color: str, percent: float) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    if percent >= 0:
        r, g, b = (round(c + (255 - c) * percent) for c in (r, g, b))
    else:
        r, g, b = (round(c * (1 + percent)) for c in (r, g, b))
    return f"#{r:02X}{g:02X}{b:02X}"


def resolve_color(color_node: Any, theme_colors: list[str], foreground: str, background: str) -> str | None:
    expr = ((((color_node or {}).get("solid") or {}).get("color") or {}).get("expr")) or {}
    if "Literal" in expr:
        value = str(expr["Literal"].get("Value") or "").strip("'")
        return value.upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", value) else None
    tdc = expr.get("ThemeDataColor")
    if isinstance(tdc, dict) and "ColorId" in tdc:
        cid = int(tdc["ColorId"])
        base = background if cid == 0 else foreground if cid == 1 else (theme_colors[cid - 2] if 0 <= cid - 2 < len(theme_colors) else None)
        if not base:
            return None
        return _shade(base, float(tdc.get("Percent") or 0))
    return None


def model_field_index(model_bim: dict[str, Any] | None) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for table in ((model_bim or {}).get("model") or {}).get("tables") or []:
        tname = str(table.get("name") or "")
        for col in table.get("columns") or []:
            index[(tname, str(col.get("name") or ""))] = {
                "kind": "column",
                "format": col.get("formatString"),
                "sort_by": col.get("sortByColumn"),
                "data_type": col.get("dataType"),
            }
        for measure in table.get("measures") or []:
            index[(tname, str(measure.get("name") or ""))] = {"kind": "measure", "format": measure.get("formatString")}
    return index


def describe_format(pbi_format: str | None) -> str | None:
    if not pbi_format or pbi_format.lower() in ("general", "general number"):
        return None
    head = pbi_format.split(";")[0].replace("\\", "")
    decimals = len(head.split(".")[1].rstrip("%")) if "." in head else 0
    if decimals > 4:
        return None
    if "%" in head:
        return f"percent, {decimals} decimal(s)"
    if "$" in head or "€" in head or "£" in head:
        symbol = next(s for s in "$€£" if s in head)
        negatives = ", negatives in parentheses" if "(" in pbi_format else ""
        return f"currency {symbol}, {decimals} decimal(s), thousands separator{negatives}"
    if "#" in head or "0" in head:
        return f"number, {decimals} decimal(s){', thousands separator' if ',' in head else ''}"
    if re.search(r"[dmy]", head, re.IGNORECASE):
        return f"date ({head})"
    return None


def _select_index(single_visual: dict[str, Any]) -> dict[str, dict[str, str]]:
    query = single_visual.get("prototypeQuery") or {}
    sources = {str(f.get("Name")): str(f.get("Entity")) for f in query.get("From") or [] if f.get("Name")}
    out: dict[str, dict[str, str]] = {}
    for sel in query.get("Select") or []:
        name = str(sel.get("Name") or "")
        for kind in ("Measure", "Column", "Aggregation", "HierarchyLevel"):
            if kind not in sel:
                continue
            node = sel[kind]
            inner = (node.get("Expression") or {}).get("Column") if kind == "Aggregation" else node
            blob = json.dumps(node)
            source = re.search(r'"Source"\s*:\s*"([^"]+)"', blob)
            prop = (inner or {}).get("Property") if kind != "HierarchyLevel" else (re.search(r'"Property"\s*:\s*"([^"]+)"', blob) or [None, node.get("Level")])[1]
            entity = sources.get(source.group(1), "") if source else ""
            agg = {0: "SUM", 1: "AVG", 2: "COUNT DISTINCT", 3: "MIN", 4: "MAX", 5: "COUNT"}.get(node.get("Function")) if kind == "Aggregation" else None
            out[name] = {"kind": kind.lower(), "entity": entity, "property": str(prop or ""), "aggregation": agg or ""}
    return out


def _series_colors(single_visual: dict[str, Any], selects: dict[str, dict[str, str]], theme: list[str], fg: str, bg: str) -> dict[str, str]:
    colors: dict[str, str] = {}
    for entry in ((single_visual.get("objects") or {}).get("dataPoint")) or []:
        if not isinstance(entry, dict):
            continue
        hex_color = resolve_color(((entry.get("properties") or {}).get("fill")), theme, fg, bg)
        if not hex_color:
            continue
        selector = entry.get("selector") or {}
        if "metadata" in selector:
            sel = selects.get(str(selector["metadata"]))
            if sel:
                colors[sel["property"]] = hex_color
        elif "data" in selector:
            values = re.findall(r'"Value"\s*:\s*"([^"]+)"', json.dumps(selector["data"]))
            if values:
                colors[values[0].strip("'")] = hex_color
        elif not selector:
            colors["(all data points)"] = hex_color
    projections = single_visual.get("projections") or {}
    series_refs = [str((p or {}).get("queryRef") or "") for role in ("Y", "Y2", "Values", "Data") for p in projections.get(role) or []]
    legend_refs = [p for role in ("Series", "Legend") for p in projections.get(role) or []]
    measure_names = [selects[ref]["property"] for ref in series_refs if ref in selects]
    if "(all data points)" in colors and measure_names and not legend_refs and all(name in colors for name in measure_names):
        del colors["(all data points)"]
    return colors


def _auto_title(bindings: list[dict[str, Any]]) -> str:
    values = [b["label"] for b in bindings if b["role"] in ("Y", "Y2", "Values", "Data", "X", "Size")]
    cats = [b["label"] for b in bindings if b["role"] in ("Category", "Axis", "Rows", "Series", "Legend", "Location")]
    head = " and ".join(values[:3]) if len(values) <= 2 else ", ".join(values[:-1]) + " and " + values[-1]
    return f"{head} by {' and '.join(cats[:2])}" if head and cats else head


def visual_blueprint(
    single_visual: dict[str, Any],
    model_index: dict[tuple[str, str], dict[str, Any]],
    theme_colors: list[str],
    foreground: str,
    background: str,
) -> dict[str, Any]:
    vt = str(single_visual.get("visualType") or "")
    objects = single_visual.get("objects") or {}
    selects = _select_index(single_visual)

    bindings: list[dict[str, Any]] = []
    for role, items in (single_visual.get("projections") or {}).items():
        for item in items if isinstance(items, list) else []:
            ref = str((item or {}).get("queryRef") or "")
            sel = selects.get(ref) or {"kind": "column", "entity": ref.split(".")[0], "property": ref.split(".")[-1], "aggregation": ""}
            meta = model_index.get((sel["entity"], sel["property"]), {})
            bindings.append(
                {
                    "role": role,
                    "role_label": _ROLE_LABELS.get(role, role),
                    "field": f"{sel['entity']}[{sel['property']}]",
                    "label": sel["property"],
                    "kind": meta.get("kind") or sel["kind"],
                    "aggregation": sel["aggregation"],
                    "pbi_format": meta.get("format"),
                    "format": describe_format(meta.get("format")),
                    "sort_by_column": meta.get("sort_by"),
                    "is_text": str(meta.get("data_type") or "").lower() == "string",
                }
            )

    order_by = []
    for ob in (single_visual.get("prototypeQuery") or {}).get("OrderBy") or []:
        blob = json.dumps(ob.get("Expression") or {})
        prop = re.search(r'"Property"\s*:\s*"([^"]+)"', blob)
        if prop:
            order_by.append({"field": prop.group(1), "direction": "descending" if ob.get("Direction") == 2 else "ascending"})

    labels_show = _prop(objects, "labels", "show")
    display_units = _prop(objects, "labels", "labelDisplayUnits") or _prop(objects, "calloutValue", "labelDisplayUnits")
    if display_units is None and vt in ("card", "cardVisual", "multiRowCard", "kpi") and not all(b["is_text"] for b in bindings):
        display_units = "0"
    extras: dict[str, Any] = {}
    if vt in ("gauge", "kpi"):
        extras["target"] = next((b["label"] for b in bindings if b["role"] in ("TargetValue", "Goal")), None)
        extras["max"] = next((b["label"] for b in bindings if b["role"] == "MaxValue"), None) or "Power BI default (2x the value)"
    if vt == "waterfallChart":
        sentiment = {k: resolve_color((objects.get("sentimentColors") or [{}])[0].get("properties", {}).get(k), theme_colors, foreground, background) for k in ("increaseFill", "decreaseFill", "totalFill")}
        extras["sentiment_colors"] = {k: v for k, v in sentiment.items() if v} or "Power BI defaults: increases green, decreases red, total in the first theme colour"
        extras["show_total"] = True
    if vt == "pivotTable":
        extras["row_hierarchy"] = [b["label"] for b in bindings if b["role"] == "Rows"]
        extras["data_bar_columns"] = bool(objects.get("columnFormatting")) and "dataBars" in json.dumps(objects.get("columnFormatting"))
        extras["conditional_font_colors"] = "FillRule" in json.dumps(objects.get("values") or []) or "FillRule" in json.dumps(objects.get("columnFormatting") or [])
        extras["subtotals"] = "levelSubtotalEnabled" in json.dumps(objects.get("subTotals") or []) or bool(objects.get("rowTotal"))
        extras["grand_total"] = "off" if "false" in ((_prop(objects, "rowTotal", "show") or ""), (_prop(objects, "columnTotal", "show") or "")) else "on"
    if vt == "pieChart" or vt == "donutChart":
        extras["label_style"] = _prop(objects, "labels", "labelStyle")
    if vt.startswith("line") or "Combo" in vt:
        extras["markers"] = _prop(objects, "lineStyles", "showMarker")

    title = ""
    for obj in ((single_visual.get("vcObjects") or {}).get("title")) or []:
        title = _literal(((obj.get("properties") or {}).get("text"))) or ""
        if title:
            break
    single_value_table = vt in ("tableEx", "pivotTable") and bool(bindings) and all(b["aggregation"] or b["kind"] == "measure" for b in bindings) and len(bindings) <= 3
    return {
        "pbi_visual_type": vt,
        "databricks_widget": "counter (Power BI shows this one-row table as a single total)" if single_value_table else DATABRICKS_WIDGET_FOR_PBI.get(vt, f"closest AI/BI equivalent of {vt}"),
        "title": title or _auto_title(bindings) or vt,
        "title_is_explicit": bool(title),
        "bindings": bindings,
        "order_by": order_by,
        "series_colors": _series_colors(single_visual, selects, theme_colors, foreground, background),
        "data_labels": None if labels_show is None else labels_show.lower() == "true",
        "display_units": _DISPLAY_UNITS.get(str(display_units)) if display_units is not None else None,
        "extras": extras,
    }


def page_order_key(section: dict[str, Any], stored_index: int) -> tuple[int, int]:
    ordinal = section.get("ordinal")
    return (int(ordinal) if isinstance(ordinal, (int, float)) else 0, stored_index)


def blueprint_lines(visual: dict[str, Any], number: int) -> list[str]:
    bp = visual.get("blueprint") or {}
    if not bp:
        return []
    head = (
        f"        {number}. {bp['databricks_widget']} ← Power BI {bp['pbi_visual_type']}"
        f" | title \"{bp['title']}\" | position: columns {visual.get('grid_x', 0) + 1}-{visual.get('grid_x', 0) + visual.get('grid_w', 3)} of 6"
    )
    lines = [head]
    for b in bp["bindings"]:
        fmt = f", format {b['format']}" if b.get("format") else ""
        agg = f" ({b['aggregation']})" if b.get("aggregation") else ""
        sort_by = f", sort by {b['sort_by_column']} (chronological)" if b.get("sort_by_column") else ""
        lines.append(f"           - {b['role_label']}: {b['field']}{agg}{fmt}{sort_by}")
    value_bindings = [b for b in bp["bindings"] if b["role"] in ("Y", "Y2", "Values", "Data", "X", "Size", "TargetValue")]
    if visual.get("is_percentage") and not any(b.get("format") for b in value_bindings):
        lines.append("           - values are percentages: format them as percent and show data labels")
    if visual.get("needs_chronological_sort") and not any(b.get("sort_by_column") for b in bp["bindings"]):
        lines.append("           - sort the month/quarter axis chronologically by MonthNumber, never alphabetically")
    if bp.get("display_units"):
        lines.append(f"           - display units: {bp['display_units']}; never truncate the number with an ellipsis")
    if bp["databricks_widget"].startswith("counter"):
        lines.append("           - make each counter at least 2 of 6 columns wide so the full value is visible")
    if bp["pbi_visual_type"] in ("tableEx", "pivotTable", "matrix"):
        lines.append("           - show empty values as blank cells, never the text 'null'; size columns so no header or value is cut off")
    if any(b.get("sort_by_column") for b in bp["bindings"]):
        lines.append("           - label the category axis with the column's own values as Power BI shows them (e.g. Jan, Feb), not as reformatted dates")
    if bp.get("series_colors"):
        lines.append("           - series colours: " + ", ".join(f"{k} = {v}" for k, v in bp["series_colors"].items()))
    if bp.get("data_labels") is not None:
        lines.append(f"           - data labels: {'on' if bp['data_labels'] else 'off'}")
    for ob in bp.get("order_by") or []:
        lines.append(f"           - sort: {ob['field']} {ob['direction']}")
    for key, value in (bp.get("extras") or {}).items():
        if value not in (None, False, [], ""):
            lines.append(f"           - {key.replace('_', ' ')}: {value if not isinstance(value, dict) else ', '.join(f'{k}={v}' for k, v in value.items())}")
    return lines

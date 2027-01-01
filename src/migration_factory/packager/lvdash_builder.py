"""
Power BI (.pbit) -> Databricks AI/BI Dashboard (.lvdash.json) Visual & Chart Compiler.

Parses:
  1. DataModelSchema (TMSL): tables, columns, multi-hop star/snowflake relationships, and DAX measures
  2. Report/Layout (PBIR-Legacy): visible pages, visual types, projections (Category/Series/Y),
     visual-level filters, grid coordinates (x, y, width, height), titles, and Power BI theme colors

Compiles native Databricks Lakeview widgets preserving Power BI layout, chart types & colors:
  - card / kpi / gauge                        -> Lakeview counter (v2)
  - barChart / clusteredBarChart / stackedBar -> Lakeview horizontal bar (v3)
  - clusteredColumn / stackedColumn / combo   -> Lakeview vertical bar (v3, grouped/colored by Series)
  - lineChart / areaChart                     -> Lakeview line / area (v3)
  - pieChart / donutChart / treemap           -> Lakeview pie (v3)
  - tableEx / pivotTable                      -> Lakeview table (v1, with allowHTMLByDefault & encodings)
"""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from collections import deque
from pathlib import Path
from typing import Any

from migration_factory.packager.compiler_core import (
    DropRecord,
    camel_to_snake,
    dax_to_sql_agg_checked,
    filter_active_relationships,
    is_many_to_many_relationship,
    match_uc_col_checked,
    match_uc_table_checked,
    norm_key,
    parse_literal_checked,
    resolve_dax_expression,
    safe_id,
)
from migration_factory.packager.metric_view_builder import MetricViewSpec
from migration_factory.packager.pbix_model_reader import read_pbix_model
from migration_factory.packager.visual_blueprint import page_order_key
from migration_factory.packager.visual_spec import extract_visual_spec_from_pbit


def _safe_id(s: str, fallback: str = "id") -> str:
    return safe_id(s, fallback)


def _camel_to_snake(name: str) -> str:
    return camel_to_snake(name)


def _norm_key(name: str) -> str:
    return norm_key(name)


def _match_uc_table(pbi_table: str, uc_tables: list[str]) -> str:
    """Maps Power BI table names (e.g. 'SalesFact') to Databricks UC table names (e.g. 'sales_fact')."""
    table_name, _ = match_uc_table_checked(pbi_table, uc_tables)
    return table_name


def _match_uc_col(pbi_col: str, uc_cols: list[tuple[str, str]] | None) -> tuple[str, str]:
    col_name, col_type, _ = match_uc_col_checked(pbi_col, uc_cols)
    return col_name, col_type


def _resolve_dax_expression(
    dax_expr: str,
    measures_by_name: dict[str, tuple[str, str]],
    connected_tables: set[str] | None = None,
    depth: int = 0,
) -> tuple[str, str | None]:
    resolved, ent, _ = resolve_dax_expression(dax_expr, measures_by_name, connected_tables, depth)
    return resolved, ent


def _dax_to_sql_agg(
    dax_expr: str,
    alias: str,
    table_cols: list[tuple[str, str]] | None,
    measures_by_name: dict[str, tuple[str, str]] | None = None,
    connected_tables: set[str] | None = None,
) -> tuple[str, str]:
    """Translates DAX aggregation measures (including nested measure refs) into Databricks SQL."""
    sql_agg, col_name, _ = dax_to_sql_agg_checked(
        dax_expr,
        alias,
        table_cols,
        measures_by_name,
        connected_tables,
    )
    return sql_agg, col_name


def _table_column_spec(col_name: str, order: int, col_type: str = "string") -> dict[str, Any]:
    is_num = col_type in ("integer", "float", "double", "quantitative")
    return {
        "fieldName": col_name,
        "booleanValues": ["false", "true"],
        "imageUrlTemplate": "{{ @ }}",
        "imageTitleTemplate": "{{ @ }}",
        "imageWidth": "",
        "imageHeight": "",
        "linkUrlTemplate": "{{ @ }}",
        "linkTextTemplate": "{{ @ }}",
        "linkTitleTemplate": "{{ @ }}",
        "linkOpenInNewTab": True,
        "type": "float" if is_num else "string",
        "displayAs": "number" if is_num else "string",
        "visible": True,
        "order": 100000 + order,
        "title": col_name,
        "allowSearch": False,
        "alignContent": "right" if is_num else "left",
        "allowHTML": False,
        "highlightLinks": False,
        "useMonospaceFont": False,
        "preserveWhitespace": False,
        "displayName": col_name,
    }


def _extract_visual_title(sv: dict[str, Any], fallback: str) -> str:
    try:
        title_objs = ((sv.get("vcObjects") or {}).get("title")) or []
        for obj in title_objs:
            lit = (((obj.get("properties") or {}).get("text") or {}).get("expr") or {}).get("Literal") or {}
            val = str(lit.get("Value") or "").strip().strip("'\"")
            if val:
                return val
    except Exception:
        pass
    return fallback


def _extract_select_fields(
    sv: dict[str, Any],
) -> tuple[dict[str, str], list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """
    Returns:
      - source_map: {alias -> pbi_entity}
      - columns: [(query_name, entity, column_name), ...]
      - measures: [(query_name, entity, measure_name), ...]
    """
    pq = sv.get("prototypeQuery") or {}
    source_map = {str(f.get("Name")): str(f.get("Entity")) for f in (pq.get("From") or []) if f.get("Name") and f.get("Entity")}
    columns: list[tuple[str, str, str]] = []
    measures: list[tuple[str, str, str]] = []

    for sel in pq.get("Select") or []:
        qname = str(sel.get("Name") or "")
        if "Column" in sel:
            col = sel["Column"]
            src = (((col.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
            ent = source_map.get(src, src)
            prop = str(col.get("Property") or "")
            if ent and prop:
                columns.append((qname, ent, prop))
        elif "HierarchyLevel" in sel:
            hl = sel["HierarchyLevel"]
            lvl = str(hl.get("Level") or "Date")
            raw_str = json.dumps(hl)
            src_m = re.search(r'"Source"\s*:\s*"([^"]+)"', raw_str)
            prop_m = re.search(r'"Property"\s*:\s*"([^"]+)"', raw_str)
            ent = source_map.get(src_m.group(1), "") if src_m else ""
            prop = prop_m.group(1) if prop_m else lvl
            if ent:
                columns.append((qname, ent, prop))
        elif "Measure" in sel:
            ms = sel["Measure"]
            src = (((ms.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
            ent = source_map.get(src, src)
            prop = str(ms.get("Property") or "")
            if ent and prop:
                measures.append((qname, ent, prop))
        elif "Aggregation" in sel:
            agg = sel["Aggregation"]
            col = (agg.get("Expression") or {}).get("Column") or {}
            src = (((col.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
            ent = source_map.get(src, src)
            prop = str(col.get("Property") or "")
            if ent and prop:
                measures.append((qname, ent, prop))

    return source_map, columns, measures


def _parse_literal(raw_val: str) -> str | None:
    """Converts a Power BI filter Literal (e.g. \"1L\", \"'Moderation'\", \"true\") into a SQL literal."""
    val, _ = parse_literal_checked(raw_val)
    return val


def _extract_visual_filters(
    vc: dict[str, Any],
    *,
    drop_ledger: list[DropRecord] | None = None,
    page_name: str = "",
    visual_title: str = "",
) -> list[tuple[str, str, str, list[str]]]:
    """
    Parses simple visual-level Power BI filters (`In` / `Comparison =`) into
    `[(entity, column, op, [sql_literals...]), ...]`.
    """
    out: list[tuple[str, str, str, list[str]]] = []
    raw_filters = vc.get("filters")
    if not raw_filters:
        return out
    try:
        flist = json.loads(raw_filters) if isinstance(raw_filters, str) else raw_filters
    except Exception:
        if drop_ledger is not None:
            drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason="filter_json_invalid"))
        return out
    if not isinstance(flist, list):
        return out

    for f in flist:
        if not isinstance(f, dict):
            continue
        fnode = f.get("filter") or {}
        f_from = {str(x.get("Name")): str(x.get("Entity")) for x in (fnode.get("From") or []) if x.get("Name") and x.get("Entity")}
        for w in fnode.get("Where") or []:
            cond = (w or {}).get("Condition") or {}
            if "In" in cond:
                in_node = cond["In"]
                exprs = in_node.get("Expressions") or []
                vals = in_node.get("Values") or []
                if not exprs or not vals:
                    continue
                col_node = (exprs[0] or {}).get("Column") or {}
                src = (((col_node.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
                ent = f_from.get(src, "")
                prop = str(col_node.get("Property") or "")
                sql_vals: list[str] = []
                for vrow in vals:
                    if isinstance(vrow, list) and vrow:
                        lit = (vrow[0] or {}).get("Literal", {}).get("Value")
                        parsed, err = parse_literal_checked(str(lit or ""))
                        if parsed is not None:
                            sql_vals.append(parsed)
                        elif drop_ledger is not None and err:
                            drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"{err}:{ent}.{prop}"))
                if ent and prop and sql_vals:
                    out.append((ent, prop, "IN", sql_vals))
            elif "Comparison" in cond:
                cmp = cond["Comparison"]
                if int(cmp.get("ComparisonKind", -1)) != 0:  # 0 == Equals
                    if drop_ledger is not None:
                        drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason="filter_comparison_kind_unsupported"))
                    continue
                col_node = (cmp.get("Left") or {}).get("Column") or {}
                src = (((col_node.get("Expression") or {}).get("SourceRef") or {}).get("Source")) or ""
                ent = f_from.get(src, "")
                prop = str(col_node.get("Property") or "")
                lit = (cmp.get("Right") or {}).get("Literal", {}).get("Value")
                parsed, err = parse_literal_checked(str(lit or ""))
                if parsed is not None and ent and prop:
                    out.append((ent, prop, "=", [parsed]))
                elif drop_ledger is not None and err:
                    drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"{err}:{ent}.{prop}"))
    return out


def _build_join_sql(
    base_entity: str,
    needed_entities: list[str],
    relationships: list[dict[str, Any]],
    catalog: str,
    schema: str,
    uc_tables: list[str],
    table_columns_map: dict[str, list[tuple[str, str]]],
    *,
    drop_ledger: list[DropRecord] | None = None,
    page_name: str = "",
    visual_title: str = "",
) -> tuple[str, dict[str, str]]:
    """
    Builds a FROM + multi-hop LEFT JOIN SQL clause using BFS shortest-path traversal over
    active, non-M2M DataModelSchema relationships (handles snowflake schemas like SalesFact -> Product -> Category).
    """
    aliases: dict[str, str] = {base_entity: "t0"}
    base_uc, base_matched = match_uc_table_checked(base_entity, uc_tables)
    if drop_ledger is not None and uc_tables and not base_matched:
        drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"table_not_found:{base_entity}"))
    sql_parts = [f"FROM `{catalog}`.`{schema}`.`{base_uc}` AS t0"]

    # Build undirected adjacency list over active, non-many-to-many relationships
    adj: dict[str, list[tuple[str, str, str]]] = {}
    for r in filter_active_relationships(relationships):
        if is_many_to_many_relationship(r):
            if drop_ledger is not None:
                drop_ledger.append(
                    DropRecord(
                        page=page_name,
                        visual=visual_title,
                        reason=f"many_to_many_relationship_refused:{r.get('fromTable')}->{r.get('toTable')}",
                    )
                )
            continue
        ft = str(r.get("fromTable") or "")
        fc = str(r.get("fromColumn") or "")
        tt = str(r.get("toTable") or "")
        tc = str(r.get("toColumn") or "")
        if not (ft and fc and tt and tc):
            continue
        adj.setdefault(ft, []).append((tt, fc, tc))
        adj.setdefault(tt, []).append((ft, tc, fc))

    def _find_path(target: str) -> list[tuple[str, str, str, str]] | None:
        """Returns hops [(already_joined_parent, parent_col, next_ent, next_col), ...] from any aliased node to target."""
        q: deque[tuple[str, list[tuple[str, str, str, str]]]] = deque((ent, []) for ent in aliases)
        visited: set[str] = set(aliases.keys())
        while q:
            cur, path = q.popleft()
            if cur == target:
                return path
            for nxt, cur_col, nxt_col in adj.get(cur, []):
                if nxt in visited:
                    continue
                visited.add(nxt)
                nxt_path = path + [(cur, cur_col, nxt, nxt_col)]
                if nxt == target:
                    return nxt_path
                q.append((nxt, nxt_path))
        return None

    for ent in dict.fromkeys(needed_entities):
        if not ent or ent in aliases:
            continue
        path = _find_path(ent)
        if not path:
            if drop_ledger is not None:
                drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"relationship_path_not_found:{base_entity}->{ent}"))
            continue
        for parent_ent, parent_col, nxt_ent, nxt_col in path:
            if nxt_ent in aliases:
                continue
            al = f"t{len(aliases)}"
            aliases[nxt_ent] = al
            nxt_uc, nxt_t_ok = match_uc_table_checked(nxt_ent, uc_tables)
            parent_uc, parent_t_ok = match_uc_table_checked(parent_ent, uc_tables)
            left_c, _, left_ok = match_uc_col_checked(nxt_col, table_columns_map.get(nxt_uc))
            right_c, _, right_ok = match_uc_col_checked(parent_col, table_columns_map.get(parent_uc))
            if drop_ledger is not None:
                if uc_tables and not nxt_t_ok:
                    drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"table_not_found:{nxt_ent}"))
                if uc_tables and not parent_t_ok:
                    drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"table_not_found:{parent_ent}"))
                if table_columns_map.get(nxt_uc) and not left_ok:
                    drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"column_not_found:{nxt_ent}.{nxt_col}"))
                if table_columns_map.get(parent_uc) and not right_ok:
                    drop_ledger.append(DropRecord(page=page_name, visual=visual_title, reason=f"column_not_found:{parent_ent}.{parent_col}"))
            sql_parts.append(
                f"LEFT JOIN `{catalog}`.`{schema}`.`{nxt_uc}` AS {al} "
                f"ON {al}.`{left_c}` = {aliases[parent_ent]}.`{right_c}`"
            )

    return "\n".join(sql_parts), aliases


def _resolve_projection_col(
    sv: dict[str, Any],
    role_names: tuple[str, ...],
    columns: list[tuple[str, str, str]],
) -> list[tuple[str, str, str]]:
    """Matches Power BI projection queryRefs (e.g. Category / Series / Legend) back to Select columns."""
    projs = sv.get("projections") or {}
    col_by_qname = {q.lower(): (q, e, c) for q, e, c in columns}
    col_by_ec = {f"{e}.{c}".lower(): (q, e, c) for q, e, c in columns}
    found: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for role in role_names:
        for item in projs.get(role) or []:
            qref = str((item or {}).get("queryRef") or "").strip().lower()
            hit = col_by_qname.get(qref) or col_by_ec.get(qref)
            if hit and (hit[1], hit[2]) not in seen:
                seen.add((hit[1], hit[2]))
                found.append(hit)
    return found


CARD_VISUAL_TYPES = {"card", "multiRowCard", "kpi", "gauge"}


def card_measures_by_title(pbit_path: str | Path) -> dict[str, str]:
    """Maps each KPI card's displayed title (lower-cased) to the Power BI measure it shows."""
    try:
        with zipfile.ZipFile(pbit_path, "r") as zf:
            layout_doc = json.loads(zf.read("Report/Layout").decode("utf-16-le", errors="ignore").lstrip("\ufeff"))
    except Exception:
        return {}
    titles: dict[str, str] = {}
    for section in layout_doc.get("sections") or []:
        for vc in section.get("visualContainers") or []:
            try:
                single = json.loads(vc.get("config") or "{}").get("singleVisual") or {}
            except Exception:
                continue
            if str(single.get("visualType") or "") not in CARD_VISUAL_TYPES:
                continue
            _, _, measures = _extract_select_fields(single)
            if measures:
                measure_name = measures[0][2]
                titles.setdefault(_extract_visual_title(single, measure_name).strip().lower(), measure_name)
    return titles


def compile_lvdash_from_pbit(
    pbit_path: str | Path,
    display_name: str,
    target_catalog: str,
    target_schema: str,
    available_uc_tables: list[str] | None = None,
    primary_table_columns: list[tuple[str, str]] | None = None,
    table_columns_map: dict[str, list[tuple[str, str]]] | None = None,
    schema_permission_warning: str = "",
    metric_view: MetricViewSpec | None = None,
) -> tuple[str, list[dict[str, str]]]:
    """
    Compiles a full Databricks Lakeview AI/BI Dashboard (.lvdash.json) from a Power BI .pbit file
    and returns `(json_str, drop_ledger)` where `drop_ledger` records every dropped, skipped,
    truncated, or failed visual/filter/DAX/join item instead of failing silently.
    """
    drop_ledger: list[DropRecord] = []
    uc_tables = available_uc_tables or []
    cols_map: dict[str, list[tuple[str, str]]] = dict(table_columns_map or {})
    if uc_tables and primary_table_columns and uc_tables[0] not in cols_map:
        cols_map[uc_tables[0]] = primary_table_columns

    relationships: list[dict[str, Any]] = []
    measures_dax: dict[tuple[str, str], str] = {}
    measures_by_name: dict[str, tuple[str, str]] = {}
    pbi_tables_cols: dict[str, list[tuple[str, str]]] = {}
    pbi_sections: list[dict[str, Any]] = []
    fact_entity_fallback = ""

    p = Path(pbit_path)
    if p.exists():
        try:
            with zipfile.ZipFile(p, "r") as zf:
                model_node: dict[str, Any] = {}
                if "DataModelSchema" in zf.namelist():
                    schema_doc = json.loads(zf.read("DataModelSchema").decode("utf-16-le", errors="strict").lstrip("\ufeff"))
                    model_node = schema_doc.get("model") or {}
                else:
                    pbix_model = read_pbix_model(p)
                    if pbix_model is None:
                        drop_ledger.append(DropRecord(page="*", visual="*", reason="semantic_model_not_readable"))
                    else:
                        model_node = pbix_model
                if model_node:
                    relationships = filter_active_relationships(model_node.get("relationships") or [])
                    max_measures = -1
                    for tbl in model_node.get("tables") or []:
                        tname = str(tbl.get("name") or "")
                        if not tname or tname.startswith("LocalDateTable_"):
                            continue
                        tcols: list[tuple[str, str]] = []
                        for c in tbl.get("columns") or []:
                            cname = str(c.get("name") or "")
                            if not cname or cname.startswith("RowNumber"):
                                continue
                            dt = str(c.get("dataType") or "string").lower()
                            simple = "double" if dt in ("double", "decimal") else "integer" if dt == "int64" else "string"
                            tcols.append((cname, simple))
                        pbi_tables_cols[tname] = tcols
                        uc_t = _match_uc_table(tname, uc_tables)
                        if uc_t not in cols_map and tcols:
                            cols_map[uc_t] = tcols
                        t_measures = tbl.get("measures") or []
                        if len(t_measures) > max_measures:
                            max_measures = len(t_measures)
                            fact_entity_fallback = tname
                        for m in t_measures:
                            mname = str(m.get("name") or "")
                            mexpr = "".join(m.get("expression", [])) if isinstance(m.get("expression"), list) else str(m.get("expression", ""))
                            if mname:
                                measures_dax[(tname, mname)] = mexpr
                                measures_by_name[mname.strip().lower()] = (tname, mexpr)
                if "Report/Layout" in zf.namelist():
                    layout_doc = json.loads(zf.read("Report/Layout").decode("utf-16-le", errors="strict").lstrip("\ufeff"))
                    pbi_sections = [
                        sec for _, sec in sorted(enumerate(layout_doc.get("sections") or []), key=lambda pair: page_order_key(pair[1], pair[0]))
                    ]
        except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            raise ValueError(f"Failed to parse Power BI template '{p}': {exc}") from exc

    datasets: list[dict[str, Any]] = []
    pages_spec: list[dict[str, Any]] = []

    if not pbi_sections:
        pbi_sections = [{"displayName": "Overview", "visualContainers": []}]

    # Filter out hidden tooltip-only pages if normal pages exist
    def _hidden(section: dict[str, Any]) -> bool:
        raw = section.get("config")
        try:
            cfg = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception:
            cfg = {}
        return int(cfg.get("visibility", 0) or 0) == 1

    visible_sections = [s for s in pbi_sections if str(s.get("displayName", "")).lower() != "tooltip" and not _hidden(s)]
    if visible_sections:
        pbi_sections = visible_sections

    SUPPORTED_BAR_HORIZ = {
        "barChart",
        "clusteredBarChart",
        "stackedBarChart",
        "hundredPercentStackedBarChart",
    }
    SUPPORTED_COL_VERT = {
        "columnChart",
        "clusteredColumnChart",
        "stackedColumnChart",
        "hundredPercentStackedColumnChart",
        "lineClusteredColumnComboChart",
        "lineStackedColumnComboChart",
        "waterfallChart",
    }
    SUPPORTED_BAR = SUPPORTED_BAR_HORIZ | SUPPORTED_COL_VERT
    SUPPORTED_LINE = {"lineChart", "areaChart", "stackedAreaChart"}
    SUPPORTED_PIE = {"pieChart", "donutChart", "treemap"}
    SUPPORTED_CARD = CARD_VISUAL_TYPES
    SUPPORTED_TABLE = {"tableEx", "pivotTable"}

    visual_spec = extract_visual_spec_from_pbit(pbit_path, report_name=display_name)
    color_palette = list(visual_spec.get("color_palette") or [])
    slicer_candidates: list[tuple[str, str]] = []  # [(entity, col_name), ...]
    dataset_fields_map: dict[str, set[str]] = {}  # {ds_id: {field_id, ...}}

    if len(pbi_sections) > 6:
        for extra_sec in pbi_sections[6:]:
            drop_ledger.append(
                DropRecord(
                    page=str(extra_sec.get("displayName") or "Unknown"),
                    visual="*",
                    reason="pages_truncated_cap_6",
                )
            )

    for s_idx, sec in enumerate(pbi_sections[:6]):
        sec_title = str(sec.get("displayName") or f"Page {s_idx + 1}")
        page_w = max(float(sec.get("width") or 1280.0), 600.0)
        visuals = sec.get("visualContainers") or []

        mv_badge = f" · Metric View: `{metric_view.plain_fqn}`" if metric_view else ""
        header_lines = [
            f"## {display_name} — {sec_title}\n",
            f"Migrated from Power BI → `{target_catalog}.{target_schema}`{mv_badge}\n",
        ]
        if schema_permission_warning:
            header_lines.append(f"> **Note:** {schema_permission_warning}\n")

        layout_items: list[dict[str, Any]] = [
            {
                "widget": {
                    "name": f"hdr_{s_idx}",
                    "multilineTextboxSpec": {"lines": header_lines},
                },
                "position": {"x": 0, "y": 0, "width": 6, "height": 2},
            }
        ]

        # Classify VISIBLE data visuals on this page (skipping hidden bookmark layers & decorative shapes)
        cards: list[tuple[dict[str, Any], dict[str, Any]]] = []
        charts: list[tuple[dict[str, Any], dict[str, Any]]] = []
        tables_v: list[tuple[dict[str, Any], dict[str, Any]]] = []

        for vc in visuals:
            try:
                cfg = json.loads(vc.get("config") or "{}")
            except Exception:
                continue
            sv = cfg.get("singleVisual") or {}
            # Skip hidden bookmark layers!
            if str((sv.get("display") or {}).get("mode") or "").lower() == "hidden":
                continue
            vt = str(sv.get("visualType") or "")
            if vt == "slicer":
                _, s_cols, _ = _extract_select_fields(sv)
                for _, s_ent, s_col in s_cols[:1]:
                    if (s_ent, s_col) not in slicer_candidates:
                        slicer_candidates.append((s_ent, s_col))
                continue
            if vt in SUPPORTED_CARD:
                # Skip tiny subtitle multiRowCard bars (height < 40px) when they only show ROI caption text
                if vt == "multiRowCard" and float(vc.get("height") or 0) < 40:
                    continue
                cards.append((vc, sv))
            elif vt in SUPPORTED_BAR | SUPPORTED_LINE | SUPPORTED_PIE:
                charts.append((vc, sv))
            elif vt in SUPPORTED_TABLE:
                tables_v.append((vc, sv))
            elif vt and vt not in ("textbox", "image", "basicShape", "actionButton", "shape"):
                drop_ledger.append(
                    DropRecord(
                        page=sec_title,
                        visual=_extract_visual_title(sv, vt),
                        reason=f"unsupported_visual_type:{vt}",
                    )
                )

        # Sort visuals in natural Power BI visual reading order: top-to-bottom (row band), left-to-right
        cards.sort(key=lambda pair: (round(float(pair[0].get("y") or 0) / 40.0), float(pair[0].get("x") or 0)))
        charts.sort(key=lambda pair: (round(float(pair[0].get("y") or 0) / 60.0), float(pair[0].get("x") or 0)))
        tables_v.sort(key=lambda pair: (round(float(pair[0].get("y") or 0) / 60.0), float(pair[0].get("x") or 0)))

        cursor_y = 2

        # Helper to compile one visual into a Dataset + Lakeview Widget
        def compile_visual(vc: dict[str, Any], sv: dict[str, Any], v_idx: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
            vt = str(sv.get("visualType") or "")
            v_title_hint = _extract_visual_title(sv, vt or f"visual_{v_idx}")
            _, cols, meas = _extract_select_fields(sv)
            v_filters = _extract_visual_filters(
                vc,
                drop_ledger=drop_ledger,
                page_name=sec_title,
                visual_title=v_title_hint,
            )
            entities = [e for _, e, _ in meas] + [e for _, e, _ in cols]
            if not entities:
                drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason="visual_no_entities"))
                return None

            # If a KPI card references a disconnected helper table (e.g. KPI[KPI01]), resolve its underlying fact table!
            connected_tables = {
                str(r.get("fromTable")) for r in relationships if r.get("fromTable")
            } | {
                str(r.get("toTable")) for r in relationships if r.get("toTable")
            }
            base_entity = meas[0][1] if meas else cols[0][1]
            resolved_measure_ent = base_entity
            if meas:
                m_ent0, m_name0 = meas[0][1], meas[0][2]
                dax0 = measures_dax.get((m_ent0, m_name0), "")
                _, inferred_ent = _resolve_dax_expression(dax0, measures_by_name, connected_tables)
                if inferred_ent and inferred_ent in pbi_tables_cols:
                    resolved_measure_ent = inferred_ent
                    if base_entity not in connected_tables:
                        base_entity = inferred_ent

            # Include filter entities (skip disconnected helper table like KPI)
            filter_entities = [
                fe
                for fe, _, _, _ in v_filters
                if fe in pbi_tables_cols
                and (
                    fe == base_entity
                    or any(r.get("fromTable") == fe or r.get("toTable") == fe for r in relationships)
                )
            ]
            all_needed = [resolved_measure_ent] + entities + filter_entities

            from_sql, aliases = _build_join_sql(
                base_entity,
                all_needed,
                relationships,
                target_catalog,
                target_schema,
                uc_tables,
                cols_map,
                drop_ledger=drop_ledger,
                page_name=sec_title,
                visual_title=v_title_hint,
            )
            base_al = aliases[base_entity]

            # Build WHERE predicates from visual filters (both direct table SQL & Metric View SQL)
            where_clauses: list[str] = []
            mv_where_clauses: list[str] = []
            mv_filters_ok = metric_view is not None
            for fe, fcol, fop, fvals in v_filters:
                if fe not in aliases:
                    continue
                f_uc = _match_uc_table(fe, uc_tables)
                uc_fc, _ = _match_uc_col(fcol, cols_map.get(f_uc))
                if fop == "IN":
                    where_clauses.append(f"{aliases[fe]}.`{uc_fc}` IN ({', '.join(fvals)})")
                elif fop == "=" and fvals:
                    where_clauses.append(f"{aliases[fe]}.`{uc_fc}` = {fvals[0]}")

                if mv_filters_ok and metric_view is not None:
                    mv_fdim = (
                        metric_view.dim_lookup.get((fe, fcol))
                        or metric_view.dim_lookup.get((fe.lower(), fcol.lower()))
                        or metric_view.dim_lookup.get((fe, uc_fc))
                        or metric_view.dim_lookup.get((fe.lower(), uc_fc.lower()))
                    )
                    if mv_fdim:
                        if fop == "IN":
                            mv_where_clauses.append(f"`{mv_fdim}` IN ({', '.join(fvals)})")
                        elif fop == "=" and fvals:
                            mv_where_clauses.append(f"`{mv_fdim}` = {fvals[0]}")
                    else:
                        mv_filters_ok = False

            def _mv_dim(ent: str, col: str, uc_col: str) -> str | None:
                if not metric_view:
                    return None
                return (
                    metric_view.dim_lookup.get((ent, col))
                    or metric_view.dim_lookup.get((ent.lower(), col.lower()))
                    or metric_view.dim_lookup.get((ent, uc_col))
                    or metric_view.dim_lookup.get((ent.lower(), uc_col.lower()))
                )

            def _mv_measure(ent: str, mname: str) -> str | None:
                if not metric_view:
                    return None
                return (
                    metric_view.measure_lookup.get((ent, mname))
                    or metric_view.measure_lookup.get((ent.lower(), mname.lower()))
                    or metric_view.measure_by_name.get(mname.strip().lower())
                )

            ds_id = f"ds_{s_idx}_{v_idx}_{uuid.uuid4().hex[:5]}"
            w_id = f"w_{s_idx}_{v_idx}_{uuid.uuid4().hex[:5]}"

            # --- 1. KPI COUNTER WIDGET ---
            if vt in SUPPORTED_CARD:
                use_mv = False
                mv_m_name: str | None = None
                if meas:
                    m_ent, m_name = meas[0][1], meas[0][2]
                    mv_m_name = _mv_measure(m_ent, m_name)
                    if metric_view and mv_filters_ok and mv_m_name:
                        use_mv = True
                        sql_agg = f"MEASURE(`{mv_m_name}`)"
                        title = _extract_visual_title(sv, m_name)
                    else:
                        dax = measures_dax.get((m_ent, m_name), "")
                        target_m_ent = resolved_measure_ent if resolved_measure_ent in aliases else m_ent
                        m_al = aliases.get(target_m_ent, base_al)
                        m_uc = _match_uc_table(target_m_ent, uc_tables)
                        sql_agg, _, dax_err = dax_to_sql_agg_checked(dax, m_al, cols_map.get(m_uc), measures_by_name, connected_tables, measure_name=m_name)
                        title = _extract_visual_title(sv, m_name)
                        if dax_err:
                            drop_ledger.append(DropRecord(page=sec_title, visual=title, reason=dax_err))
                            title = f"{title} [{dax_err}]"
                else:
                    c_ent, c_col = cols[0][1], cols[0][2]
                    c_al = aliases.get(c_ent, base_al)
                    c_uc = _match_uc_table(c_ent, uc_tables)
                    uc_c, _ = _match_uc_col(c_col, cols_map.get(c_uc))
                    sql_agg = f"COUNT(DISTINCT {c_al}.`{uc_c}`)"
                    title = _extract_visual_title(sv, f"Count of {c_col}")

                val_field = _safe_id(title, "kpi_value")
                if use_mv and metric_view is not None:
                    where_sql = f"\nWHERE {' AND '.join(mv_where_clauses)}" if mv_where_clauses else ""
                    card_query = f"SELECT {sql_agg} AS `{val_field}`\nFROM {metric_view.fqn}{where_sql}"
                else:
                    where_sql = f"\nWHERE {' AND '.join(where_clauses)}" if where_clauses else ""
                    card_query = f"SELECT {sql_agg} AS `{val_field}`\n{from_sql}{where_sql}"
                ds = {
                    "name": ds_id,
                    "displayName": title,
                    "queryLines": [card_query],
                }
                widget = {
                    "name": w_id,
                    "queries": [
                        {
                            "name": "main_query",
                            "query": {
                                "datasetName": ds_id,
                                "fields": [{"name": val_field, "expression": f"`{val_field}`"}],
                                "disaggregated": True,
                            },
                        }
                    ],
                    "spec": {
                        "version": 2,
                        "widgetType": "counter",
                        "encodings": {
                            "value": {
                                "fieldName": val_field,
                                "displayName": title,
                                "format": {"type": "number-plain", "abbreviation": "compact", "decimalPlaces": {"type": "max", "places": 2}},
                            }
                        },
                        "frame": {"showTitle": True, "title": title},
                    },
                }
                return ds, widget

            # --- 2. BAR / COLUMN / LINE / AREA / PIE / DONUT CHART WIDGET ---
            if vt in SUPPORTED_BAR | SUPPORTED_LINE | SUPPORTED_PIE:
                cat_cols = _resolve_projection_col(sv, ("Category", "Axis", "X", "Group"), cols)
                ser_cols = _resolve_projection_col(sv, ("Series", "Legend", "Details"), cols)

                # Choose Series/Color column first if explicitly projected
                series_tuple = ser_cols[0] if ser_cols else None
                # Choose primary Category column (if Category has 2 cols and one duplicates Series, pick the other e.g. Date.Months!)
                dim_tuple = None
                if cat_cols:
                    if series_tuple and len(cat_cols) > 1:
                        dim_tuple = next((c for c in cat_cols if (c[1], c[2]) != (series_tuple[1], series_tuple[2])), cat_cols[0])
                    else:
                        dim_tuple = cat_cols[0]
                elif cols:
                    dim_tuple = cols[0]

                if dim_tuple and dim_tuple[1] in aliases:
                    dim_ent, dim_col = dim_tuple[1], dim_tuple[2]
                else:
                    # Try any joined column from cols
                    joined_c = next((c for c in cols if c[1] in aliases), None)
                    if joined_c:
                        dim_ent, dim_col = joined_c[1], joined_c[2]
                    else:
                        dim_ent = base_entity
                        base_uc = _match_uc_table(base_entity, uc_tables)
                        dim_col = next((c for c, t in cols_map.get(base_uc, []) if t == "string"), "")
                if not dim_col:
                    drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason="chart_no_dimension_column"))
                    return None

                dim_al = aliases[dim_ent]
                dim_uc = _match_uc_table(dim_ent, uc_tables)
                uc_dim_col, _, dim_col_ok = match_uc_col_checked(dim_col, cols_map.get(dim_uc))
                if cols_map.get(dim_uc) and not dim_col_ok:
                    drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason=f"column_not_found:{dim_ent}.{dim_col}"))

                # Choose Y measure
                mv_m_chart: str | None = None
                if meas:
                    m_ent, m_name = meas[0][1], meas[0][2]
                    mv_m_chart = _mv_measure(m_ent, m_name)
                    dax = measures_dax.get((m_ent, m_name), "")
                    target_m_ent = resolved_measure_ent if resolved_measure_ent in aliases else m_ent
                    m_al = aliases.get(target_m_ent, base_al)
                    m_uc = _match_uc_table(target_m_ent, uc_tables)
                    sql_agg, _, dax_err = dax_to_sql_agg_checked(dax, m_al, cols_map.get(m_uc), measures_by_name, connected_tables, measure_name=m_name)
                    if dax_err and not mv_m_chart:
                        drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason=dax_err))
                    y_label = m_name
                else:
                    sql_agg = "COUNT(*)"
                    y_label = "Count"

                x_field = _safe_id(uc_dim_col, "category")
                y_field = _safe_id(y_label, "metric_value")
                if y_field == x_field:
                    y_field = f"{y_field}_val"
                title = _extract_visual_title(sv, f"{y_label} by {uc_dim_col}")

                # Optional Series/Legend column for multi-color grouped/stacked charts
                series_field = ""
                series_sql_col = ""
                series_label = ""
                series_ent_col: tuple[str, str, str] | None = None
                if vt not in SUPPORTED_PIE:
                    cand_series = series_tuple
                    if not cand_series and len(cols) >= 2:
                        cand_series = next((c for c in cols if (c[1], c[2]) != (dim_ent, dim_col) and c[1] in aliases), None)
                    if cand_series and cand_series[1] in aliases:
                        s_ent, s_col = cand_series[1], cand_series[2]
                        s_uc = _match_uc_table(s_ent, uc_tables)
                        uc_s_col, _ = _match_uc_col(s_col, cols_map.get(s_uc))
                        cand_sf = _safe_id(uc_s_col, "series")
                        if cand_sf not in (x_field, y_field):
                            series_field = cand_sf
                            series_sql_col = f"{aliases[s_ent]}.`{uc_s_col}`"
                            series_label = uc_s_col
                            series_ent_col = (s_ent, s_col, uc_s_col)

                # Sort chronologically if X-axis is a month/date dimension with a MonthNo column, otherwise top by measure
                dim_cols_list = [c for c, _ in (cols_map.get(dim_uc) or [])]
                month_no_col = next(
                    (
                        c
                        for c in dim_cols_list
                        if c.lower() in ("monthno", "month_no", "monthid", "monthindex", "monthnumber", "month_number", "monthnum", "month_num")
                    ),
                    None,
                )
                is_month_dim = month_no_col is not None and any(tok in uc_dim_col.lower() for tok in ("month", "quarter"))
                row_limit = 15 if vt in SUPPORTED_BAR_HORIZ else 60 if series_field else 25
                drop_ledger.append(DropRecord(page=sec_title, visual=title, reason=f"chart_rows_capped_{row_limit}"))

                # Prefer querying the governed Unity Catalog Metric View when dimensions, measure & filters are covered
                mv_x_dim = _mv_dim(dim_ent, dim_col, uc_dim_col)
                mv_s_dim = _mv_dim(*series_ent_col) if series_ent_col else None
                use_mv_chart = bool(
                    metric_view
                    and mv_filters_ok
                    and mv_m_chart
                    and mv_x_dim
                    and (not series_field or mv_s_dim)
                )

                if use_mv_chart and metric_view is not None:
                    mv_where = [f"`{mv_x_dim}` IS NOT NULL"]
                    if mv_s_dim:
                        mv_where.append(f"`{mv_s_dim}` IS NOT NULL")
                    mv_where.extend(mv_where_clauses)
                    mv_where_sql = f"\nWHERE {' AND '.join(mv_where)}"
                    mv_month_no = _mv_dim(dim_ent, month_no_col, month_no_col) if (is_month_dim and month_no_col) else None
                    mv_x_expr = (
                        f"CONCAT(LPAD(CAST(`{mv_month_no}` AS STRING), 2, '0'), ' ', `{mv_x_dim}`)"
                        if mv_month_no
                        else f"`{mv_x_dim}`"
                    )

                    if series_field and mv_s_dim:
                        if mv_month_no:
                            group_clause = f"GROUP BY 1, 2, `{mv_month_no}`"
                            order_clause = f"ORDER BY `{mv_month_no}`, 2"
                        else:
                            group_clause = "GROUP BY 1, 2"
                            order_clause = "ORDER BY 3 DESC"
                        query_str = (
                            f"SELECT {mv_x_expr} AS `{x_field}`, `{mv_s_dim}` AS `{series_field}`, MEASURE(`{mv_m_chart}`) AS `{y_field}`\n"
                            f"FROM {metric_view.fqn}{mv_where_sql}\n"
                            f"{group_clause}\n"
                            f"{order_clause}\n"
                            f"LIMIT {row_limit}"
                        )
                        query_fields = [
                            {"name": x_field, "expression": f"`{x_field}`"},
                            {"name": series_field, "expression": f"`{series_field}`"},
                            {"name": y_field, "expression": f"`{y_field}`"},
                        ]
                    else:
                        if mv_month_no:
                            group_clause = f"GROUP BY 1, `{mv_month_no}`"
                            order_clause = f"ORDER BY `{mv_month_no}`"
                        else:
                            group_clause = "GROUP BY 1"
                            order_clause = "ORDER BY 2 DESC"
                        query_str = (
                            f"SELECT {mv_x_expr} AS `{x_field}`, MEASURE(`{mv_m_chart}`) AS `{y_field}`\n"
                            f"FROM {metric_view.fqn}{mv_where_sql}\n"
                            f"{group_clause}\n"
                            f"{order_clause}\n"
                            f"LIMIT {row_limit}"
                        )
                        query_fields = [
                            {"name": x_field, "expression": f"`{x_field}`"},
                            {"name": y_field, "expression": f"`{y_field}`"},
                        ]
                else:
                    all_where = [f"{dim_al}.`{uc_dim_col}` IS NOT NULL"]
                    if series_sql_col:
                        all_where.append(f"{series_sql_col} IS NOT NULL")
                    all_where.extend(where_clauses)
                    where_sql = f"\nWHERE {' AND '.join(all_where)}"
                    direct_x_expr = (
                        f"CONCAT(LPAD(CAST({dim_al}.`{month_no_col}` AS STRING), 2, '0'), ' ', {dim_al}.`{uc_dim_col}`)"
                        if (is_month_dim and month_no_col)
                        else f"{dim_al}.`{uc_dim_col}`"
                    )

                    if series_field:
                        order_clause = f"ORDER BY MIN({dim_al}.`{month_no_col}`), 2" if is_month_dim else "ORDER BY 3 DESC"
                        query_str = (
                            f"SELECT {direct_x_expr} AS `{x_field}`, {series_sql_col} AS `{series_field}`, {sql_agg} AS `{y_field}`\n"
                            f"{from_sql}{where_sql}\n"
                            f"GROUP BY 1, 2\n"
                            f"{order_clause}\n"
                            f"LIMIT {row_limit}"
                        )
                        query_fields = [
                            {"name": x_field, "expression": f"`{x_field}`"},
                            {"name": series_field, "expression": f"`{series_field}`"},
                            {"name": y_field, "expression": f"`{y_field}`"},
                        ]
                    else:
                        order_clause = f"ORDER BY MIN({dim_al}.`{month_no_col}`)" if is_month_dim else "ORDER BY 2 DESC"
                        query_str = (
                            f"SELECT {direct_x_expr} AS `{x_field}`, {sql_agg} AS `{y_field}`\n"
                            f"{from_sql}{where_sql}\n"
                            f"GROUP BY 1\n"
                            f"{order_clause}\n"
                            f"LIMIT {row_limit}"
                        )
                        query_fields = [
                            {"name": x_field, "expression": f"`{x_field}`"},
                            {"name": y_field, "expression": f"`{y_field}`"},
                        ]

                ds = {
                    "name": ds_id,
                    "displayName": title,
                    "queryLines": [query_str],
                }

                if vt in SUPPORTED_PIE:
                    w_type = "pie"
                    encodings: dict[str, Any] = {
                        "angle": {"fieldName": y_field, "scale": {"type": "quantitative"}, "displayName": y_label},
                        "color": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": uc_dim_col},
                    }
                elif vt in SUPPORTED_BAR_HORIZ:
                    w_type = "bar"
                    encodings = {
                        "x": {"fieldName": y_field, "scale": {"type": "quantitative"}, "displayName": y_label},
                        "y": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": uc_dim_col},
                    }
                    if series_field:
                        encodings["color"] = {"fieldName": series_field, "scale": {"type": "categorical"}, "displayName": series_label}
                else:
                    w_type = "area" if "area" in vt.lower() else "line" if vt in SUPPORTED_LINE else "bar"
                    encodings = {
                        "x": {"fieldName": x_field, "scale": {"type": "categorical"}, "displayName": uc_dim_col},
                        "y": {"fieldName": y_field, "scale": {"type": "quantitative"}, "displayName": y_label},
                    }
                    if series_field:
                        encodings["color"] = {"fieldName": series_field, "scale": {"type": "categorical"}, "displayName": series_label}

                widget = {
                    "name": w_id,
                    "queries": [
                        {
                            "name": "main_query",
                            "query": {
                                "datasetName": ds_id,
                                "fields": query_fields,
                                "disaggregated": True,
                            },
                        }
                    ],
                    "spec": {
                        "version": 3,
                        "widgetType": w_type,
                        "encodings": encodings,
                        "frame": {"showTitle": True, "title": title},
                    },
                }
                return ds, widget

            # --- 3. TABLE / MATRIX WIDGET ---
            if vt in SUPPORTED_TABLE:
                select_exprs: list[str] = []
                mv_select_exprs: list[str] = []
                mv_table_ok = bool(metric_view and mv_filters_ok and meas)
                out_cols: list[tuple[str, str]] = []
                seen_names: set[str] = set()

                if len(cols) > 4:
                    drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason="table_columns_truncated_cap_4"))
                for _, c_ent, c_col in cols[:4]:
                    if c_ent not in aliases:
                        continue
                    c_uc = _match_uc_table(c_ent, uc_tables)
                    uc_c, c_t, c_ok = match_uc_col_checked(c_col, cols_map.get(c_uc))
                    if cols_map.get(c_uc) and not c_ok:
                        drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason=f"column_not_found:{c_ent}.{c_col}"))
                    f_id = _safe_id(uc_c, "col")
                    if f_id in seen_names:
                        continue
                    seen_names.add(f_id)
                    select_exprs.append(f"{aliases[c_ent]}.`{uc_c}` AS `{f_id}`")
                    out_cols.append((f_id, c_t))
                    if mv_table_ok:
                        mv_d = _mv_dim(c_ent, c_col, uc_c)
                        if mv_d:
                            mv_select_exprs.append(f"`{mv_d}` AS `{f_id}`")
                        else:
                            mv_table_ok = False

                group_count = len(select_exprs)
                if len(meas) > 3:
                    drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason="table_measures_truncated_cap_3"))
                for _, m_ent, m_name in meas[:3]:
                    target_m_ent = resolved_measure_ent if resolved_measure_ent in aliases else m_ent
                    m_al = aliases.get(target_m_ent, base_al)
                    m_uc = _match_uc_table(target_m_ent, uc_tables)
                    sql_agg, _, dax_err = dax_to_sql_agg_checked(measures_dax.get((m_ent, m_name), ""), m_al, cols_map.get(m_uc), measures_by_name, connected_tables, measure_name=m_name)
                    if dax_err:
                        drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason=dax_err))
                    f_id = _safe_id(m_name, "metric")
                    if f_id in seen_names:
                        continue
                    seen_names.add(f_id)
                    select_exprs.append(f"{sql_agg} AS `{f_id}`")
                    out_cols.append((f_id, "double"))
                    if mv_table_ok:
                        mv_m = _mv_measure(m_ent, m_name)
                        if mv_m:
                            mv_select_exprs.append(f"MEASURE(`{mv_m}`) AS `{f_id}`")
                        else:
                            mv_table_ok = False

                if not select_exprs:
                    drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason="table_no_select_expressions"))
                    return None

                title = _extract_visual_title(sv, f"{sec_title} — Breakdown Table")
                drop_ledger.append(DropRecord(page=sec_title, visual=title, reason="table_rows_capped_200"))
                group_clause = f"\nGROUP BY {', '.join(str(i + 1) for i in range(group_count))}" if group_count > 0 and meas else ""
                if mv_table_ok and metric_view is not None and mv_select_exprs:
                    mv_w_sql = f"\nWHERE {' AND '.join(mv_where_clauses)}" if mv_where_clauses else ""
                    tbl_query = f"SELECT {', '.join(mv_select_exprs)}\nFROM {metric_view.fqn}{mv_w_sql}{group_clause}\nLIMIT 200"
                else:
                    where_sql = f"\nWHERE {' AND '.join(where_clauses)}" if where_clauses else ""
                    tbl_query = f"SELECT {', '.join(select_exprs)}\n{from_sql}{where_sql}{group_clause}\nLIMIT 200"
                ds = {
                    "name": ds_id,
                    "displayName": title,
                    "queryLines": [tbl_query],
                }
                widget = {
                    "name": w_id,
                    "queries": [
                        {
                            "name": "main_query",
                            "query": {
                                "datasetName": ds_id,
                                "fields": [{"name": c, "expression": f"`{c}`"} for c, _ in out_cols],
                                "disaggregated": True,
                            },
                        }
                    ],
                    "spec": {
                        "version": 1,
                        "widgetType": "table",
                        "encodings": {"columns": [_table_column_spec(c, i, t) for i, (c, t) in enumerate(out_cols)]},
                        "invisibleColumns": [],
                        "allowHTMLByDefault": False,
                        "itemsPerPage": 20,
                        "paginationSize": "default",
                        "condensed": True,
                        "withRowNumber": True,
                        "frame": {"showTitle": True, "title": title},
                    },
                }
                return ds, widget

            drop_ledger.append(DropRecord(page=sec_title, visual=v_title_hint, reason=f"unhandled_visual_type:{vt}"))
            return None

        # Place KPI cards across top row (up to 6 cards; 1-3 cards get width 2, 4-6 cards fit cleanly)
        if len(cards) > 6:
            for _, sv_drop in cards[6:]:
                drop_ledger.append(DropRecord(page=sec_title, visual=_extract_visual_title(sv_drop, "card"), reason="cards_truncated_cap_6"))
        compiled_cards: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for idx, (vc, sv) in enumerate(cards[:6]):
            res = compile_visual(vc, sv, idx)
            if res:
                compiled_cards.append(res)
        if compiled_cards:
            n_cards = len(compiled_cards)
            if n_cards <= 3:
                widths = [6 // n_cards] * n_cards
            elif n_cards == 4:
                widths = [2, 2, 1, 1]
            elif n_cards == 5:
                widths = [2, 1, 1, 1, 1]
            else:
                widths = [1] * 6
            cx = 0
            for (ds, w), cw in zip(compiled_cards, widths):
                datasets.append(ds)
                layout_items.append({"widget": w, "position": {"x": cx, "y": cursor_y, "width": cw, "height": 3}})
                cx += cw
            cursor_y += 3

        # Group charts into horizontal rows based on Power BI's actual Y position (preserving side-by-side & full-width charts!)
        if len(charts) > 8:
            for _, sv_drop in charts[8:]:
                drop_ledger.append(DropRecord(page=sec_title, visual=_extract_visual_title(sv_drop, "chart"), reason="charts_truncated_cap_8"))
        chart_rows: list[list[tuple[dict[str, Any], dict[str, Any]]]] = []
        for pair in charts[:8]:
            vc_y = float(pair[0].get("y") or 0)
            if chart_rows and abs(vc_y - float(chart_rows[-1][0][0].get("y") or 0)) <= 70.0:
                chart_rows[-1].append(pair)
            else:
                chart_rows.append([pair])

        c_counter = 100
        for row_pairs in chart_rows:
            row_compiled: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
            for vc, sv in row_pairs:
                res = compile_visual(vc, sv, c_counter)
                c_counter += 1
                if res:
                    row_compiled.append((vc, res[0], res[1]))
            if not row_compiled:
                continue

            if len(row_compiled) == 1:
                _, ds, w = row_compiled[0]
                datasets.append(ds)
                layout_items.append({"widget": w, "position": {"x": 0, "y": cursor_y, "width": 6, "height": 6}})
            else:
                # Allocate Lakeview 6-column widths proportionally to Power BI widths (e.g. 478px vs 725px -> width 2 vs 4!)
                raw_ws = [max(float(vc.get("width") or 1.0), 1.0) for vc, _, _ in row_compiled]
                tot_w = sum(raw_ws)
                grid_ws = [max(1, round(6 * rw / tot_w)) for rw in raw_ws]
                while sum(grid_ws) > 6:
                    grid_ws[grid_ws.index(max(grid_ws))] -= 1
                while sum(grid_ws) < 6:
                    grid_ws[grid_ws.index(max(grid_ws))] += 1
                cx = 0
                for (_, ds, w), gw in zip(row_compiled, grid_ws):
                    datasets.append(ds)
                    layout_items.append({"widget": w, "position": {"x": cx, "y": cursor_y, "width": gw, "height": 6}})
                    cx += gw
            cursor_y += 6

        # Place Tables full-width (width 6, height 6)
        if len(tables_v) > 2:
            for _, sv_drop in tables_v[2:]:
                drop_ledger.append(DropRecord(page=sec_title, visual=_extract_visual_title(sv_drop, "table"), reason="tables_truncated_cap_2"))
        for idx, (vc, sv) in enumerate(tables_v[:2]):
            compiled = compile_visual(vc, sv, 200 + idx)
            if not compiled:
                continue
            ds, w = compiled
            datasets.append(ds)
            layout_items.append({"widget": w, "position": {"x": 0, "y": cursor_y, "width": 6, "height": 6}})
            cursor_y += 6

        pages_spec.append(
            {
                "name": _safe_id(sec_title, f"page_{s_idx + 1}") + f"_{s_idx}",
                "displayName": sec_title,
                "pageType": "PAGE_TYPE_CANVAS",
                "layout": layout_items,
            }
        )
        # Track compiled dataset field names for binding Power BI slicers as Lakeview Global Filters
        for lay_item in layout_items:
            w_obj = lay_item.get("widget") or {}
            for q_entry in w_obj.get("queries") or []:
                q_body = q_entry.get("query") or {}
                d_id = str(q_body.get("datasetName") or "")
                if d_id:
                    fset = dataset_fields_map.setdefault(d_id, set())
                    for fld in q_body.get("fields") or []:
                        if fld.get("name"):
                            fset.add(str(fld["name"]))

    # Compile Power BI slicers into native Lakeview Global Filter widgets (when matching compiled dataset fields)
    filter_layout: list[dict[str, Any]] = []
    if len(slicer_candidates) > 6:
        for s_ent, s_col in slicer_candidates[6:]:
            drop_ledger.append(DropRecord(page="Global Filters", visual=f"{s_ent}.{s_col}", reason="slicers_truncated_cap_6"))
    for f_idx, (s_ent, s_col) in enumerate(slicer_candidates[:6]):
        s_uc = _match_uc_table(s_ent, uc_tables)
        uc_sc, _ = _match_uc_col(s_col, cols_map.get(s_uc))
        field_id = _safe_id(uc_sc, "filter_field")
        matched_ds = [d_id for d_id, flds in dataset_fields_map.items() if field_id in flds]
        if not matched_ds:
            continue
        if len(matched_ds) > 6:
            drop_ledger.append(DropRecord(page="Global Filters", visual=uc_sc, reason="filter_datasets_truncated_cap_6"))
        f_queries = []
        f_encodings = []
        for q_i, d_id in enumerate(matched_ds[:6]):
            q_name = f"filter_q_{f_idx}_{q_i}"
            f_queries.append(
                {
                    "name": q_name,
                    "query": {
                        "datasetName": d_id,
                        "fields": [{"name": field_id, "expression": f"`{field_id}`"}],
                        "disaggregated": False,
                    },
                }
            )
            f_encodings.append({"fieldName": field_id, "displayName": uc_sc, "queryName": q_name})
        filter_layout.append(
            {
                "widget": {
                    "name": f"flt_{f_idx}_{field_id}",
                    "queries": f_queries,
                    "spec": {
                        "version": 2,
                        "widgetType": "filter-multi-select",
                        "encodings": {"fields": f_encodings},
                        "frame": {"showTitle": True, "title": uc_sc},
                    },
                },
                "position": {"x": (f_idx % 3) * 2, "y": (f_idx // 3) * 2, "width": 2, "height": 2},
            }
        )
    if filter_layout:
        pages_spec.append(
            {
                "name": "global_filters",
                "displayName": "Global Filters",
                "pageType": "PAGE_TYPE_GLOBAL_FILTERS",
                "layout": filter_layout,
            }
        )

    dashboard_doc: dict[str, Any] = {"datasets": datasets, "pages": pages_spec}
    if color_palette:
        if len(color_palette) > 10:
            drop_ledger.append(DropRecord(page="Theme", visual="visualizationColors", reason="color_palette_truncated_cap_10"))
        dashboard_doc["uiSettings"] = {
            "theme": {
                "visualizationColors": color_palette[:10],
                "widgetHeaderAlignment": "LEFT",
            }
        }
    return json.dumps(dashboard_doc, indent=2), [d.to_dict() for d in drop_ledger]


def build_lvdash_from_pbit(
    pbit_path: str | Path,
    display_name: str,
    target_catalog: str,
    target_schema: str,
    available_uc_tables: list[str] | None = None,
    primary_table_columns: list[tuple[str, str]] | None = None,
    table_columns_map: dict[str, list[tuple[str, str]]] | None = None,
    schema_permission_warning: str = "",
    metric_view: MetricViewSpec | None = None,
) -> str:
    """
    Compiles a full Databricks Lakeview AI/BI Dashboard (.lvdash.json) from a Power BI .pbit file,
    returning the serialized JSON string.
    """
    lvdash_json, _ = compile_lvdash_from_pbit(
        pbit_path=pbit_path,
        display_name=display_name,
        target_catalog=target_catalog,
        target_schema=target_schema,
        available_uc_tables=available_uc_tables,
        primary_table_columns=primary_table_columns,
        table_columns_map=table_columns_map,
        schema_permission_warning=schema_permission_warning,
        metric_view=metric_view,
    )
    return lvdash_json

"""
Power BI (.pbit / DataModelSchema TMSL) -> Databricks Unity Catalog Metric View (YAML v1.1) Compiler.

Compiles a Power BI semantic model into an official Databricks Unity Catalog Metric View:
  CREATE OR REPLACE VIEW `catalog`.`schema`.`mv_<slug>`
  WITH METRICS
  LANGUAGE YAML
  AS $$
  version: 1.1
  source: catalog.schema.fact_table
  joins: ...
  dimensions: ...
  measures: ...
  $$

Supports:
  - Star & multi-hop snowflake joins (nested `joins:` tree matching Databricks YAML v1.1)
  - Clean deduplicated dimension names + `(pbi_entity, pbi_col) -> mv_dim_name` lookup table
  - Recursive DAX measure expansion (`SUM`, `AVERAGE`, `DISTINCTCOUNT`, `COUNT`, `MIN`, `MAX`,
    `CALCULATE(<agg>, <Table>[<Col>] = <val>)`, and `DIVIDE(m1, m2)` -> `try_divide(MEASURE(...), MEASURE(...))`)
  - Safe UC schema/column matching so generated DDL executes cleanly on Databricks SQL Warehouses
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _slugify(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", name.strip()).strip("_").lower() or "model"


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")


def _norm_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _match_uc_table(pbi_table: str, uc_tables: list[str]) -> str | None:
    """Returns the matching Databricks UC table name, or None if uc_tables is non-empty and no match exists."""
    if not uc_tables:
        return _camel_to_snake(pbi_table)
    by_exact = {t.lower(): t for t in uc_tables}
    if pbi_table.lower() in by_exact:
        return by_exact[pbi_table.lower()]
    snake = _camel_to_snake(pbi_table)
    if snake in by_exact:
        return by_exact[snake]
    by_norm = {_norm_key(t): t for t in uc_tables}
    for cand in (pbi_table, f"dim_{pbi_table}", f"col_{pbi_table}"):
        if _norm_key(cand) in by_norm:
            return by_norm[_norm_key(cand)]
    return None


def _match_uc_col(pbi_col: str, uc_cols: list[tuple[str, str]] | None) -> tuple[str, str] | None:
    if not uc_cols:
        return pbi_col, "string"
    by_exact = {c.lower(): (c, t) for c, t in uc_cols}
    if pbi_col.lower() in by_exact:
        return by_exact[pbi_col.lower()]
    snake = _camel_to_snake(pbi_col)
    if snake in by_exact:
        return by_exact[snake]
    by_norm = {_norm_key(c): (c, t) for c, t in uc_cols}
    spelled_out = pbi_col.replace("%", " pct ")
    for cand in (pbi_col, spelled_out, f"col_{pbi_col}", f"col_{spelled_out}"):
        if _norm_key(cand) in by_norm:
            return by_norm[_norm_key(cand)]
    return None


def _sql_col(alias_path: str, col: str) -> str:
    clean = col.replace("`", "")
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", clean):
        return f"{alias_path}.{clean}"
    return f"{alias_path}.`{clean}`"


def _uc_table_ref(catalog: str, schema: str, table: str) -> str:
    parts = [catalog.replace("`", ""), schema.replace("`", ""), table.replace("`", "")]
    if all(re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", p) for p in parts):
        return ".".join(parts)
    return _yaml_scalar(".".join(f"`{p}`" for p in parts))


def _yaml_scalar(value: str) -> str:
    """Quotes YAML scalar safely when it contains special characters or reserved tokens."""
    s = str(value).replace("\r\n", " ").replace("\n", " ").strip()
    if not s:
        return '""'
    needs_quote = (
        s.lower() in ("true", "false", "null", "yes", "no", "on", "off")
        or s[0] in "-?:,[]{}#&*!|>'\"%@`"
        or any(ch in s for ch in (":", "#", "{", "}", "[", "]", ",", '"', "'", "`", "\\", "%", "(", ")"))
    )
    if needs_quote:
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


@dataclass
class MetricViewSpec:
    view_name: str
    catalog: str
    schema: str
    fqn: str
    plain_fqn: str
    fact_entity: str
    fact_uc_table: str
    yaml_body: str
    ddl_sql: str
    joined_entities: set[str] = field(default_factory=set)
    dim_lookup: dict[tuple[str, str], str] = field(default_factory=dict)
    dim_by_col: dict[str, str] = field(default_factory=dict)
    measure_lookup: dict[tuple[str, str], str] = field(default_factory=dict)
    measure_by_name: dict[str, str] = field(default_factory=dict)
    dimension_count: int = 0
    measure_count: int = 0
    join_count: int = 0


def _load_model_node(pbit_path: str | Path | None = None, model_bim: dict[str, Any] | None = None) -> dict[str, Any]:
    if model_bim:
        return model_bim.get("model") or model_bim
    if pbit_path:
        p = Path(pbit_path)
        if p.exists():
            with zipfile.ZipFile(p, "r") as zf:
                if "DataModelSchema" in zf.namelist():
                    doc = json.loads(zf.read("DataModelSchema").decode("utf-16-le", errors="ignore").lstrip("\ufeff"))
                    return doc.get("model") or {}
    return {}


def _parse_simple_calculate_filter(
    expr: str,
    entity_path: dict[str, str],
    entity_uc: dict[str, str],
    cols_map: dict[str, list[tuple[str, str]]],
) -> str | None:
    """
    Translates simple `CALCULATE(<agg>, <Table>[<Col>] = <val>)` or `CALCULATE(<agg>, <Table>[<Col>] IN {...})`
    into a SQL `FILTER (WHERE ...)` clause when the filter table is in the Metric View.
    """
    m = re.search(
        r"CALCULATE\s*\([^,]+,\s*'?([A-Za-z0-9_ ]+)'?\[([^\]]+)\]\s*=\s*(\"[^\"]*\"|'[^']*'|-?\d+(?:\.\d+)?|TRUE|FALSE)",
        expr,
        re.IGNORECASE,
    )
    if not m:
        return None
    f_ent = m.group(1).strip()
    f_col = m.group(2).strip()
    f_val = m.group(3).strip()
    # Match entity case-insensitively
    matched_ent = next((e for e in entity_path if e.lower() == f_ent.lower()), None)
    if not matched_ent:
        return None
    uc_t = entity_uc.get(matched_ent, "")
    mc = _match_uc_col(f_col, cols_map.get(uc_t))
    if not mc:
        return None
    if f_val.startswith('"') and f_val.endswith('"'):
        sql_lit = "'" + f_val[1:-1].replace("'", "''") + "'"
    elif f_val.lower() in ("true", "false"):
        sql_lit = f_val.lower()
    else:
        sql_lit = f_val
    return f"FILTER (WHERE {_sql_col(entity_path[matched_ent], mc[0])} = {sql_lit})"


def _resolve_dax_agg_for_mv(
    dax_expr: str,
    owner_entity: str,
    measures_by_name: dict[str, tuple[str, str]],
    entity_path: dict[str, str],
    entity_uc: dict[str, str],
    cols_map: dict[str, list[tuple[str, str]]],
    depth: int = 0,
) -> str | None:
    """Translates a Power BI DAX measure expression into a Databricks Metric View YAML measure SQL expression."""
    expr = dax_expr.strip()
    if not expr or depth >= 4:
        return None

    calc_filter = _parse_simple_calculate_filter(expr, entity_path, entity_uc, cols_map)

    # Check direct aggregation on a column: SUM / AVERAGE / DISTINCTCOUNT / COUNT / COUNTA / MIN / MAX
    patterns: list[tuple[str, str]] = [
        (r"SUM\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "SUM"),
        (r"AVERAGE\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "AVG"),
        (r"DISTINCTCOUNT\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "COUNT_DISTINCT"),
        (r"COUNTA?\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "COUNT"),
        (r"MIN\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "MIN"),
        (r"MAX\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "MAX"),
    ]

    # First check if a referenced measure resolves cleanly (handles helper-table wrappers like IF(SUM(KPI[KPI])=3, [Total Category Volume]))
    if not calc_filter and re.search(r"\bIF\s*\(", expr, re.IGNORECASE):
        for m_ref in re.findall(r"\[([^\]]+)\]", expr):
            hit = measures_by_name.get(m_ref.strip().lower())
            if hit:
                sub_ent, sub_expr = hit
                if sub_ent in entity_path:
                    resolved = _resolve_dax_agg_for_mv(
                        sub_expr, sub_ent, measures_by_name, entity_path, entity_uc, cols_map, depth + 1
                    )
                    if resolved:
                        return resolved

    for pat, fn in patterns:
        m = re.search(pat, expr, re.IGNORECASE)
        if m:
            raw_ent = (m.group(1) or "").strip() or owner_entity
            raw_col = m.group(2).strip()
            matched_ent = next((e for e in entity_path if e.lower() == raw_ent.lower()), None)
            if not matched_ent:
                # Try finding a column match on the primary fact (`source`)
                fact_ent = next((e for e, p in entity_path.items() if p == "source"), None)
                if fact_ent and _match_uc_col(raw_col, cols_map.get(entity_uc.get(fact_ent, ""))):
                    matched_ent = fact_ent
                else:
                    continue
            mc = _match_uc_col(raw_col, cols_map.get(entity_uc.get(matched_ent, "")))
            if not mc:
                continue
            col_ref = _sql_col(entity_path[matched_ent], mc[0])
            if fn == "COUNT_DISTINCT":
                base_sql = f"COUNT(DISTINCT {col_ref})"
            else:
                base_sql = f"{fn}({col_ref})"
            return f"{base_sql} {calc_filter}" if calc_filter else base_sql

    # COUNTROWS('Table') -> COUNT(1)
    if re.search(r"\bCOUNTROWS\s*\(", expr, re.IGNORECASE):
        base_sql = "COUNT(1)"
        return f"{base_sql} {calc_filter}" if calc_filter else base_sql

    # Follow nested measure references (e.g. `CALCULATE([Total Sales], Channel[Channel] = "Online")`)
    for m_ref in re.findall(r"\[([^\]]+)\]", expr):
        hit = measures_by_name.get(m_ref.strip().lower())
        if hit:
            sub_ent, sub_expr = hit
            resolved = _resolve_dax_agg_for_mv(
                sub_expr, sub_ent, measures_by_name, entity_path, entity_uc, cols_map, depth + 1
            )
            if resolved:
                if calc_filter and "FILTER (" not in resolved:
                    return f"{resolved} {calc_filter}"
                return resolved

    return None


def _render_join_yaml(node: dict[str, Any], indent: int = 2) -> list[str]:
    pad = " " * indent
    lines = [
        f"{pad}- name: {node['name']}",
        f"{pad}  source: {node['source']}",
        f'{pad}  "on": {_yaml_scalar(node["on"])}',
    ]
    if node.get("joins"):
        lines.append(f"{pad}  joins:")
        for child in node["joins"]:
            lines.extend(_render_join_yaml(child, indent + 4))
    return lines


def build_metric_view_from_pbit(
    *,
    view_base_name: str,
    target_catalog: str,
    target_schema: str,
    source_catalog: str | None = None,
    source_schema: str | None = None,
    pbit_path: str | Path | None = None,
    model_bim: dict[str, Any] | None = None,
    available_uc_tables: list[str] | None = None,
    table_columns_map: dict[str, list[tuple[str, str]]] | None = None,
    comment: str = "",
) -> MetricViewSpec | None:
    """
    Compiles a Power BI DataModelSchema into a valid Databricks Unity Catalog Metric View (YAML v1.1)
    DDL statement (`CREATE OR REPLACE VIEW ... WITH METRICS LANGUAGE YAML AS $$...$$`) plus lookup maps
    for binding Lakeview AI/BI Dashboard widgets directly to the Metric View.
    """
    src_catalog = source_catalog or target_catalog
    src_schema = source_schema or target_schema
    model_node = _load_model_node(pbit_path=pbit_path, model_bim=model_bim)
    raw_tables = model_node.get("tables") or []
    if not raw_tables:
        return None

    uc_tables = available_uc_tables or []
    cols_map: dict[str, list[tuple[str, str]]] = dict(table_columns_map or {})

    relationships = [
        r
        for r in (model_node.get("relationships") or [])
        if r.get("isActive", True) is not False
        and not str(r.get("toTable", "")).startswith("LocalDateTable_")
        and str(r.get("toTable", "")) != "dim_date"
    ]

    pbi_tables: dict[str, dict[str, Any]] = {}
    entity_uc: dict[str, str] = {}
    measures_by_name: dict[str, tuple[str, str]] = {}
    all_measures: list[tuple[str, str, str]] = []  # (owner_entity, measure_name, dax_expr)

    for tbl in raw_tables:
        tname = str(tbl.get("name") or "").strip()
        if not tname or tname.startswith("LocalDateTable_"):
            continue
        pbi_tables[tname] = tbl
        matched_uc = _match_uc_table(tname, uc_tables)
        if matched_uc:
            entity_uc[tname] = matched_uc
            if matched_uc not in cols_map:
                tcols: list[tuple[str, str]] = []
                for c in tbl.get("columns") or []:
                    cn = str(c.get("name") or "").strip()
                    if not cn or cn.startswith("RowNumber"):
                        continue
                    dt = str(c.get("dataType") or "string").lower()
                    simple = "double" if dt in ("double", "decimal") else "integer" if dt == "int64" else "string"
                    tcols.append((cn, simple))
                if tcols:
                    cols_map[matched_uc] = tcols

        for m in tbl.get("measures") or []:
            mname = str(m.get("name") or "").strip()
            mexpr = "".join(m.get("expression", [])) if isinstance(m.get("expression"), list) else str(m.get("expression", ""))
            if mname:
                measures_by_name[mname.strip().lower()] = (tname, mexpr)
                all_measures.append((tname, mname, mexpr))

    if not entity_uc:
        return None

    # Build DIRECTED Many-to-One adjacency (fromTable -> toTable) so Metric View joins only traverse
    # fact -> dimension -> parent-dimension (preventing fan-out into sibling fact tables like Sentiment!).
    connected_tables: set[str] = set()
    outgoing_count: dict[str, int] = {}
    adj: dict[str, list[tuple[str, str, str]]] = {}
    for r in relationships:
        ft = str(r.get("fromTable") or "")
        fc = str(r.get("fromColumn") or "")
        tt = str(r.get("toTable") or "")
        tc = str(r.get("toColumn") or "")
        if ft in entity_uc and tt in entity_uc and fc and tc:
            connected_tables.add(ft)
            connected_tables.add(tt)
            outgoing_count[ft] = outgoing_count.get(ft, 0) + 1
            adj.setdefault(ft, []).append((tt, fc, tc))

    # Pick primary fact table: prefer table present in UC with most outgoing Many-to-One relationships + measures
    def _fact_score(ent: str) -> tuple[int, int, int]:
        m_cnt = len(pbi_tables[ent].get("measures") or [])
        out_cnt = outgoing_count.get(ent, 0)
        in_conn = 1 if ent in connected_tables else 0
        return (in_conn, out_cnt, m_cnt)

    fact_entity = max(entity_uc.keys(), key=_fact_score)
    fact_uc = entity_uc[fact_entity]

    # BFS from fact_entity to build a nested Databricks YAML v1.1 join tree (supports snowflake schemas!)
    entity_path: dict[str, str] = {fact_entity: "source"}
    entity_local_alias: dict[str, str] = {fact_entity: "source"}
    join_nodes_by_entity: dict[str, dict[str, Any]] = {}
    root_joins: list[dict[str, Any]] = []
    used_aliases: set[str] = {"source"}
    q: deque[str] = deque([fact_entity])

    while q:
        parent_ent = q.popleft()
        parent_path = entity_path[parent_ent]
        parent_local = entity_local_alias[parent_ent]
        parent_uc = entity_uc[parent_ent]
        for nxt_ent, parent_col, nxt_col in adj.get(parent_ent, []):
            if nxt_ent in entity_path:
                continue
            nxt_uc = entity_uc.get(nxt_ent)
            if not nxt_uc:
                continue
            p_mc = _match_uc_col(parent_col, cols_map.get(parent_uc))
            n_mc = _match_uc_col(nxt_col, cols_map.get(nxt_uc))
            if not p_mc or not n_mc:
                continue

            raw_slug = _slugify(nxt_ent)
            base_alias = raw_slug if raw_slug.startswith("dim_") else f"dim_{raw_slug}"
            alias = base_alias
            suffix = 2
            while alias in used_aliases:
                alias = f"{base_alias}_{suffix}"
                suffix += 1
            used_aliases.add(alias)

            full_path = alias if parent_path == "source" else f"{parent_path}.{alias}"
            entity_path[nxt_ent] = full_path
            entity_local_alias[nxt_ent] = alias
            node: dict[str, Any] = {
                "name": alias,
                "source": _uc_table_ref(src_catalog, src_schema, nxt_uc),
                # Databricks YAML v1.1 nested join "on" uses local parent & child aliases (e.g. product.ManufacturerID = manufacturer.ManufacturerID)
                "on": f"{_sql_col(parent_local, p_mc[0])} = {_sql_col(alias, n_mc[0])}",
                "joins": [],
            }
            join_nodes_by_entity[nxt_ent] = node
            if parent_ent == fact_entity:
                root_joins.append(node)
            else:
                join_nodes_by_entity[parent_ent]["joins"].append(node)
            q.append(nxt_ent)

    # Build deduplicated dimensions from fact + all joined dimension tables
    dimensions: list[tuple[str, str]] = []  # (dim_name, expr)
    dim_lookup: dict[tuple[str, str], str] = {}
    dim_by_col: dict[str, str] = {}
    used_dim_names: set[str] = set()

    for ent, path in entity_path.items():
        uc_t = entity_uc[ent]
        uc_cols = cols_map.get(uc_t) or []
        pbi_cols = [
            str(c.get("name") or "").strip()
            for c in (pbi_tables[ent].get("columns") or [])
            if str(c.get("name") or "").strip() and not str(c.get("name") or "").startswith("RowNumber")
        ]
        # Prefer actual UC columns so every dimension expr executes cleanly
        seen_uc: set[str] = set()
        col_pairs: list[tuple[str, str]] = []  # (pbi_col_name, uc_col_name)
        for pcol in pbi_cols:
            mc = _match_uc_col(pcol, uc_cols)
            if mc and mc[0].lower() not in seen_uc:
                seen_uc.add(mc[0].lower())
                col_pairs.append((pcol, mc[0]))
        for uc_c, _ in uc_cols:
            if uc_c.lower() not in seen_uc:
                seen_uc.add(uc_c.lower())
                col_pairs.append((uc_c, uc_c))

        for pcol, uc_c in col_pairs:
            cand_name = uc_c
            if cand_name.lower() in used_dim_names:
                cand_name = f"{uc_c} ({ent})"
            idx = 2
            while cand_name.lower() in used_dim_names:
                cand_name = f"{uc_c} ({ent}_{idx})"
                idx += 1
            used_dim_names.add(cand_name.lower())
            dimensions.append((cand_name, _sql_col(path, uc_c)))
            dim_lookup[(ent, pcol)] = cand_name
            dim_lookup[(ent, uc_c)] = cand_name
            dim_lookup[(ent.lower(), pcol.lower())] = cand_name
            dim_lookup[(ent.lower(), uc_c.lower())] = cand_name
            if uc_c.lower() not in dim_by_col:
                dim_by_col[uc_c.lower()] = cand_name
            if pcol.lower() not in dim_by_col:
                dim_by_col[pcol.lower()] = cand_name

    # Build measures (avoiding any name collision with dimension names!)
    measures: list[tuple[str, str, str]] = []  # (name, expr, optional_comment)
    measure_lookup: dict[tuple[str, str], str] = {}
    measure_by_name: dict[str, str] = {}
    used_measure_names: set[str] = set(used_dim_names)

    def _time_intel_note(raw_dax: str) -> str:
        u = raw_dax.upper()
        if "TOTALYTD" in u or "DATESYTD" in u:
            return "Time-intelligence YTD measure migrated from Power BI DAX (verify fiscal/calendar date window)."
        if "SAMEPERIODLASTYEAR" in u or "PREVIOUSYEAR" in u or "DATEADD" in u:
            return "Time-intelligence prior-period measure migrated from Power BI DAX (verify period offset window)."
        if "DATESINPERIOD" in u or "DATESBETWEEN" in u:
            return "Rolling-window time-intelligence measure migrated from Power BI DAX."
        return ""

    # Pass 1: Direct/expanded aggregate measures
    deferred_ratios: list[tuple[str, str, str]] = []
    for owner_ent, mname, mexpr in all_measures:
        if re.search(r"\bDIVIDE\s*\(", mexpr, re.IGNORECASE):
            deferred_ratios.append((owner_ent, mname, mexpr))
            continue
        sql_expr = _resolve_dax_agg_for_mv(mexpr, owner_ent, measures_by_name, entity_path, entity_uc, cols_map)
        if not sql_expr:
            continue
        clean_mname = mname
        if clean_mname.lower() in used_measure_names:
            clean_mname = f"{mname} Metric"
        idx = 2
        while clean_mname.lower() in used_measure_names:
            clean_mname = f"{mname} Metric {idx}"
            idx += 1
        used_measure_names.add(clean_mname.lower())
        measures.append((clean_mname, sql_expr, _time_intel_note(mexpr)))
        measure_lookup[(owner_ent, mname)] = clean_mname
        measure_lookup[(owner_ent.lower(), mname.lower())] = clean_mname
        measure_by_name[mname.strip().lower()] = clean_mname

    # Pass 2: Ratio measures (`DIVIDE([Num], [Den])`) referencing Pass 1 measures via MEASURE(`...`)
    for owner_ent, mname, mexpr in deferred_ratios:
        dm = re.search(r"DIVIDE\s*\(\s*\[([^\]]+)\]\s*,\s*\[([^\]]+)\]", mexpr, re.IGNORECASE)
        if not dm:
            continue
        num_mv = measure_by_name.get(dm.group(1).strip().lower())
        den_mv = measure_by_name.get(dm.group(2).strip().lower())
        if not (num_mv and den_mv):
            continue
        clean_mname = mname
        if clean_mname.lower() in used_measure_names:
            clean_mname = f"{mname} Metric"
        if clean_mname.lower() in used_measure_names:
            continue
        used_measure_names.add(clean_mname.lower())
        ratio_expr = f"try_divide(MEASURE(`{num_mv}`), MEASURE(`{den_mv}`))"
        measures.append((clean_mname, ratio_expr, _time_intel_note(mexpr)))
        measure_lookup[(owner_ent, mname)] = clean_mname
        measure_lookup[(owner_ent.lower(), mname.lower())] = clean_mname
        measure_by_name[mname.strip().lower()] = clean_mname

    # Always ensure at least 1 valid measure exists (required by Databricks Metric Views)
    if not measures:
        row_cnt_name = "Record Count" if "record count" not in used_measure_names else "Total Record Count"
        measures.append((row_cnt_name, "COUNT(1)", ""))
        measure_by_name["count"] = row_cnt_name
        measure_by_name["record count"] = row_cnt_name

    # Assemble official Databricks Metric View YAML v1.1
    slug = _slugify(view_base_name)
    view_name = slug if slug.startswith("mv_") else f"mv_{slug}"
    plain_fqn = f"{target_catalog}.{target_schema}.{view_name}"
    fqn = f"`{target_catalog}`.`{target_schema}`.`{view_name}`"
    mv_comment = comment or f"Governed Unity Catalog Metric View migrated from Power BI ({view_base_name})."

    yaml_lines: list[str] = [
        "version: 1.1",
        "",
        f"source: {_uc_table_ref(src_catalog, src_schema, fact_uc)}",
    ]
    if root_joins:
        yaml_lines.append("")
        yaml_lines.append("joins:")
        for jn in root_joins:
            yaml_lines.extend(_render_join_yaml(jn, indent=2))
    yaml_lines.extend(["", f"comment: {_yaml_scalar(mv_comment)}", "", "dimensions:"])
    for dname, dexpr in dimensions[:120]:
        yaml_lines.append(f"  - name: {_yaml_scalar(dname)}")
        yaml_lines.append(f"    expr: {_yaml_scalar(dexpr)}")
    yaml_lines.extend(["", "measures:"])
    for mname, mexpr, mnote in measures[:80]:
        yaml_lines.append(f"  - name: {_yaml_scalar(mname)}")
        yaml_lines.append(f"    expr: {_yaml_scalar(mexpr)}")
        if mnote:
            yaml_lines.append(f"    comment: {_yaml_scalar(mnote)}")

    yaml_body = "\n".join(yaml_lines) + "\n"
    ddl_sql = (
        f"CREATE OR REPLACE VIEW {fqn}\n"
        f"WITH METRICS\n"
        f"LANGUAGE YAML\n"
        f"AS $$\n"
        f"{yaml_body}"
        f"$$"
    )

    return MetricViewSpec(
        view_name=view_name,
        catalog=target_catalog,
        schema=target_schema,
        fqn=fqn,
        plain_fqn=plain_fqn,
        fact_entity=fact_entity,
        fact_uc_table=fact_uc,
        yaml_body=yaml_body,
        ddl_sql=ddl_sql,
        joined_entities=set(entity_path.keys()),
        dim_lookup=dim_lookup,
        dim_by_col=dim_by_col,
        measure_lookup=measure_lookup,
        measure_by_name=measure_by_name,
        dimension_count=min(len(dimensions), 120),
        measure_count=min(len(measures), 80),
        join_count=len(entity_path) - 1,
    )

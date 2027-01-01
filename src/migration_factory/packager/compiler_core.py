"""Shared pure compilation helpers for Lakeview (.lvdash.json) and Metric View builders.

Centralizes relationship filtering (including `isActive` and cardinality checks),
Unity Catalog name matching, literal parsing, and DAX-to-SQL expression translation
so both compilers stay consistent and never silently emit wrong numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DropRecord:
    page: str
    visual: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"page": self.page, "visual": self.visual, "reason": self.reason}


def safe_id(s: str, fallback: str = "id") -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", s.strip()).strip("_").lower()
    return clean or fallback


def camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")


def norm_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def filter_active_relationships(raw_relationships: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Filters TMSL relationships consistently: active only, excluding LocalDateTable_ and dim_date."""
    return [
        r
        for r in (raw_relationships or [])
        if r.get("isActive", True) is not False
        and not str(r.get("toTable", "")).startswith("LocalDateTable_")
        and str(r.get("toTable", "")) != "dim_date"
    ]


def is_many_to_many_relationship(rel: dict[str, Any]) -> bool:
    """Returns True when a TMSL relationship represents a many-to-many edge."""
    from_card = str(rel.get("fromCardinality") or "").lower()
    to_card = str(rel.get("toCardinality") or "").lower()
    card = str(rel.get("cardinality") or "").lower()
    return (from_card == "many" and to_card == "many") or card in ("manytomany", "many_to_many")


def match_uc_table_checked(pbi_table: str, uc_tables: list[str]) -> tuple[str, bool]:
    """Maps a Power BI table name to a UC table name and reports whether a real UC match was found."""
    if not uc_tables:
        return camel_to_snake(pbi_table), False
    by_exact = {t.lower(): t for t in uc_tables}
    if pbi_table.lower() in by_exact:
        return by_exact[pbi_table.lower()], True
    snake = camel_to_snake(pbi_table)
    if snake in by_exact:
        return by_exact[snake], True
    by_norm = {norm_key(t): t for t in uc_tables}
    for cand in (pbi_table, f"dim_{pbi_table}", f"col_{pbi_table}"):
        if norm_key(cand) in by_norm:
            return by_norm[norm_key(cand)], True
    return snake, False


def match_uc_col_checked(
    pbi_col: str,
    uc_cols: list[tuple[str, str]] | None,
) -> tuple[str, str, bool]:
    """Maps a Power BI column name to a UC column and reports whether it matched."""
    if not uc_cols:
        return pbi_col, "string", False
    by_exact = {c.lower(): (c, t) for c, t in uc_cols}
    if pbi_col.lower() in by_exact:
        c, t = by_exact[pbi_col.lower()]
        return c, t, True
    snake = camel_to_snake(pbi_col)
    if snake in by_exact:
        c, t = by_exact[snake]
        return c, t, True
    by_norm = {norm_key(c): (c, t) for c, t in uc_cols}
    spelled_out = pbi_col.replace("%", " pct ")
    for cand in (pbi_col, spelled_out, f"col_{pbi_col}", f"col_{spelled_out}"):
        if norm_key(cand) in by_norm:
            c, t = by_norm[norm_key(cand)]
            return c, t, True
    return pbi_col, "string", False


def parse_literal_checked(raw_val: str) -> tuple[str | None, str | None]:
    """Parses a Power BI filter literal into SQL, returning (sql_literal, error_code)."""
    s = raw_val.strip()
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        inner = s[1:-1].replace("'", "''")
        return f"'{inner}'", None
    if re.fullmatch(r"-?\d+[lL]?", s):
        return s.rstrip("lL"), None
    if re.fullmatch(r"-?\d+(?:\.\d+)?[dDmM]?", s):
        return s.rstrip("dDmM"), None
    if s.lower() in ("true", "false"):
        return s.lower(), None
    return None, "filter_literal_unsupported"


_UNSUPPORTED_DAX_RE = re.compile(
    r"\b("
    r"SAMEPERIODLASTYEAR|DATEADD|TOTALYTD|TOTALMTD|TOTALQTD|DATESYTD|DATESINPERIOD|"
    r"DATESBETWEEN|PARALLELPERIOD|PREVIOUSMONTH|PREVIOUSQUARTER|PREVIOUSYEAR|"
    r"SWITCH|SUMX|AVERAGEX|MINX|MAXX|COUNTX|COUNTAX|RANKX|PERCENTILEX\.EXC|PERCENTILEX\.INC|"
    r"USERELATIONSHIP|CROSSFILTER|ALL|ALLEXCEPT|ALLSELECTED"
    r")\s*\(",
    re.IGNORECASE,
)


def _split_top_level_args(inner: str) -> list[str]:
    """Splits a function's argument list on top-level commas, respecting parens, brackets, and quotes."""
    args: list[str] = []
    buf: list[str] = []
    paren_depth = 0
    bracket_depth = 0
    quote_char: str | None = None
    for ch in inner:
        if quote_char is not None:
            buf.append(ch)
            if ch == quote_char:
                quote_char = None
            continue
        if ch in ("'", '"'):
            quote_char = ch
            buf.append(ch)
        elif ch == "[":
            bracket_depth += 1
            buf.append(ch)
        elif ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            buf.append(ch)
        elif ch == "(":
            paren_depth += 1
            buf.append(ch)
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
            buf.append(ch)
        elif ch == "," and paren_depth == 0 and bracket_depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail or args:
        args.append(tail)
    return args


def _match_outer_call(expr: str, fn_name: str) -> list[str] | None:
    """If `expr` is a single top-level `<fn_name>(...)` call, returns its split arguments."""
    m = re.match(rf"^{fn_name}\s*\(", expr.strip(), re.IGNORECASE)
    if not m:
        return None
    s = expr.strip()
    depth = 0
    quote_char: str | None = None
    end_idx = -1
    for idx in range(m.end() - 1, len(s)):
        ch = s[idx]
        if quote_char is not None:
            if ch == quote_char:
                quote_char = None
            continue
        if ch in ("'", '"'):
            quote_char = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end_idx = idx
                break
    if end_idx != len(s) - 1:
        return None
    return _split_top_level_args(s[m.end() : end_idx])


def _unwrap_no_filter_calculate(expr: str) -> str:
    """Unwraps `CALCULATE(<inner>)` when it has no filter arguments."""
    cur = expr.strip()
    for _ in range(4):
        args = _match_outer_call(cur, "CALCULATE")
        if args is not None and len(args) == 1 and args[0]:
            cur = args[0].strip()
        else:
            break
    return cur


def has_calculate_filter_args(expr: str) -> bool:
    """Detects CALCULATE(agg, filter_arg, ...) where filter arguments would be lost."""
    m = re.search(r"\bCALCULATE\s*\(", expr, re.IGNORECASE)
    if not m:
        return False
    # Walk balanced parens after CALCULATE( to see if there is a top-level comma
    depth = 1
    in_str = False
    i = m.end()
    while i < len(expr) and depth > 0:
        ch = expr[i]
        if ch == "'" or ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 1:
                return True
        i += 1
    return False


def resolve_dax_expression(
    dax_expr: str,
    measures_by_name: dict[str, tuple[str, str]],
    connected_tables: set[str] | None = None,
    depth: int = 0,
) -> tuple[str, str | None, str | None]:
    """Resolves nested measure references; returns (resolved_expr, entity, error_code)."""
    if depth > 4 or not dax_expr.strip():
        return dax_expr, None, ("dax_shape_unsupported" if dax_expr.strip() else None)
    expr = dax_expr.strip()

    if has_calculate_filter_args(expr) or _UNSUPPORTED_DAX_RE.search(expr):
        return expr, None, "dax_shape_unsupported"

    unwrapped = _unwrap_no_filter_calculate(expr)
    div_args = _match_outer_call(unwrapped, "DIVIDE")
    if div_args is not None:
        inferred_ent: str | None = None
        for m_ref in re.findall(r"\[([^\]]+)\]", unwrapped):
            hit = measures_by_name.get(m_ref.strip().lower())
            if hit and (not connected_tables or hit[0] in connected_tables):
                _, sub_ent, _ = resolve_dax_expression(hit[1], measures_by_name, connected_tables, depth + 1)
                inferred_ent = sub_ent or hit[0]
                break
        if not inferred_ent:
            m_tbl = re.search(r"(?:SUM|AVERAGE|DISTINCTCOUNT|COUNTA?|MIN|MAX)\s*\(\s*'?([A-Za-z0-9_ ]+)'?\[", unwrapped, re.IGNORECASE)
            if m_tbl:
                inferred_ent = m_tbl.group(1).strip()
        return unwrapped, inferred_ent, None

    for m_ref in re.findall(r"\[([^\]]+)\]", expr):
        hit = measures_by_name.get(m_ref.strip().lower())
        if hit:
            sub_ent, sub_expr = hit
            if not connected_tables or sub_ent in connected_tables:
                resolved, deep_ent, err = resolve_dax_expression(sub_expr, measures_by_name, connected_tables, depth + 1)
                if err:
                    return resolved, (deep_ent or sub_ent), err
                if re.search(r"\b(SUM|AVERAGE|DISTINCTCOUNT|COUNTA?|MIN|MAX)\s*\(", resolved, re.IGNORECASE):
                    return resolved, (deep_ent or sub_ent), None

    if re.search(r"\b(SUM|AVERAGE|DISTINCTCOUNT|COUNTA?|MIN|MAX)\s*\(", expr, re.IGNORECASE):
        m_tbl = re.search(r"(?:SUM|AVERAGE|DISTINCTCOUNT|COUNTA?|MIN|MAX)\s*\(\s*'?([A-Za-z0-9_ ]+)'?\[", expr, re.IGNORECASE)
        return expr, (m_tbl.group(1).strip() if m_tbl else None), None

    return expr, None, "dax_shape_unsupported"


def dax_to_sql_agg_checked(
    dax_expr: str,
    alias: str,
    table_cols: list[tuple[str, str]] | None,
    measures_by_name: dict[str, tuple[str, str]] | None = None,
    connected_tables: set[str] | None = None,
    *,
    measure_name: str = "",
) -> tuple[str, str, str | None]:
    """Translates supported DAX aggregations to Databricks SQL.

    Returns (sql_expr, output_alias, error_code). When DAX is unsupported, returns
    a null-valued SQL expression with `dax_shape_unsupported` instead of guessing.
    """
    if not dax_expr.strip():
        if measure_name.strip():
            return "CAST(NULL AS DOUBLE)", safe_id(measure_name, "missing_measure"), "measure_expression_unavailable"
        # Visual has no DAX measure expression (e.g., implicit column aggregation handled elsewhere)
        return "COUNT(*)", "row_count", None

    expanded, _, err = resolve_dax_expression(dax_expr, measures_by_name or {}, connected_tables)
    if err:
        return "CAST(NULL AS DOUBLE)", "unsupported_dax", err

    expr = _unwrap_no_filter_calculate(expanded.strip())

    div_args = _match_outer_call(expr, "DIVIDE")
    if div_args is not None:
        if len(div_args) not in (2, 3) or not div_args[0] or not div_args[1]:
            return "CAST(NULL AS DOUBLE)", "unsupported_dax", "dax_shape_unsupported"
        num_sql, _, num_err = dax_to_sql_agg_checked(
            div_args[0], alias, table_cols, measures_by_name, connected_tables
        )
        if num_err:
            return "CAST(NULL AS DOUBLE)", "unsupported_dax", num_err
        den_sql, _, den_err = dax_to_sql_agg_checked(
            div_args[1], alias, table_cols, measures_by_name, connected_tables
        )
        if den_err:
            return "CAST(NULL AS DOUBLE)", "unsupported_dax", den_err
        ratio_sql = f"{num_sql} / NULLIF({den_sql}, 0)"
        if len(div_args) == 3:
            alt_raw = div_args[2].strip()
            if not alt_raw:
                return "CAST(NULL AS DOUBLE)", "unsupported_dax", "dax_shape_unsupported"
            if re.match(r"^BLANK\s*\(\s*\)$", alt_raw, re.IGNORECASE):
                alt_sql = "NULL"
            else:
                alt_lit, _ = parse_literal_checked(alt_raw)
                if alt_lit is not None:
                    alt_sql = alt_lit
                else:
                    alt_agg, _, alt_err = dax_to_sql_agg_checked(
                        alt_raw, alias, table_cols, measures_by_name, connected_tables
                    )
                    if alt_err:
                        return "CAST(NULL AS DOUBLE)", "unsupported_dax", alt_err
                    alt_sql = alt_agg
            return f"COALESCE({ratio_sql}, {alt_sql})", "divide_ratio", None
        return ratio_sql, "divide_ratio", None

    patterns: list[tuple[str, str]] = [
        (r"SUM\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "SUM"),
        (r"AVERAGE\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "AVG"),
        (r"DISTINCTCOUNT\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "COUNT_DISTINCT"),
        (r"COUNTA?\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "COUNT"),
        (r"MIN\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "MIN"),
        (r"MAX\s*\(\s*(?:'?([A-Za-z0-9_ ]+)'?)?\[([^\]]+)\]\s*\)", "MAX"),
    ]
    for pat, fn in patterns:
        m = re.search(pat, expr, re.IGNORECASE)
        if m:
            raw_col = m.group(2).strip()
            col_name, _, matched = match_uc_col_checked(raw_col, table_cols)
            if table_cols and not matched:
                return "CAST(NULL AS DOUBLE)", safe_id(raw_col, "missing_col"), "column_not_found"
            if fn == "COUNT_DISTINCT":
                return f"COUNT(DISTINCT {alias}.`{col_name}`)", col_name, None
            return f"{fn}({alias}.`{col_name}`)", col_name, None

    return "CAST(NULL AS DOUBLE)", "unsupported_dax", "dax_shape_unsupported"

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any

_COLUMN_REF = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_][\w]*))\s*\[([^\]]+)\]")
_BARE_REF = re.compile(r"(?<![\w'\]])\[([^\]]+)\]")
_SKIP_TABLE_PREFIXES = ("LocalDateTable_", "DateTableTemplate_")
_DAX_NOISE = re.compile(r"'(?:[^']|'')*'|/\*.*?\*/|//[^\n]*|--[^\n]*|\"(?:[^\"]|\"\")*\"", re.DOTALL)
_DAX_VAR = re.compile(r"\bVAR\s+([A-Za-z_]\w*)", re.IGNORECASE)


def _decode(node: Any) -> Any:
    if isinstance(node, str):
        text = node.strip()
        if text[:1] in ("{", "[") and len(text) > 1:
            try:
                return _decode(json.loads(text))
            except ValueError:
                return node
        return node
    if isinstance(node, dict):
        return {k: _decode(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_decode(v) for v in node]
    return node


def _source_entity(expression: Any, aliases: dict[str, str]) -> str | None:
    if not isinstance(expression, dict):
        return None
    ref = expression.get("SourceRef")
    if isinstance(ref, dict):
        if ref.get("Entity"):
            return str(ref["Entity"])
        if ref.get("Source"):
            return aliases.get(str(ref["Source"]))
        return None
    for value in expression.values():
        if isinstance(value, dict):
            inner = value.get("Expression")
            found = _source_entity(inner, aliases) if inner is not None else _source_entity(value, aliases)
            if found:
                return found
    return None


def _walk_layout(node: Any, aliases: dict[str, str], tables: set[str], fields: set[tuple[str, str]], levels: set[tuple[str, str, str]]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_layout(item, aliases, tables, fields, levels)
        return
    if not isinstance(node, dict):
        return
    scope = aliases
    if isinstance(node.get("From"), list):
        scope = dict(aliases)
        for source in node["From"]:
            if isinstance(source, dict) and source.get("Name") and source.get("Entity"):
                scope[str(source["Name"])] = str(source["Entity"])
                tables.add(str(source["Entity"]))
    ref = node.get("SourceRef")
    if isinstance(ref, dict) and ref.get("Entity"):
        tables.add(str(ref["Entity"]))
    if isinstance(node.get("Property"), str) and "Expression" in node:
        entity = _source_entity(node["Expression"], scope)
        if entity:
            fields.add((entity, node["Property"]))
    if isinstance(node.get("Level"), str) and isinstance(node.get("Expression"), dict):
        hierarchy = node["Expression"].get("Hierarchy")
        if isinstance(hierarchy, dict) and isinstance(hierarchy.get("Hierarchy"), str):
            entity = _source_entity(hierarchy.get("Expression"), scope)
            if entity:
                levels.add((entity, hierarchy["Hierarchy"], node["Level"]))
    for value in node.values():
        if isinstance(value, (dict, list)):
            _walk_layout(value, scope, tables, fields, levels)


def _expression_text(expression: Any) -> str:
    if isinstance(expression, list):
        return "\n".join(str(line) for line in expression)
    return str(expression or "")


def report_field_usage(report_json: dict[str, Any] | None, pbir_parts: dict[str, Any] | None, model_node: dict[str, Any]) -> dict[str, set[str]] | None:
    model_tables = {
        str(t.get("name") or ""): t
        for t in model_node.get("tables") or []
        if str(t.get("name") or "") and not str(t.get("name")).startswith(_SKIP_TABLE_PREFIXES)
    }
    by_lower = {name.lower(): name for name in model_tables}
    columns_of = {name: {str(c.get("name") or "").lower(): str(c.get("name") or "") for c in t.get("columns") or [] if c.get("name")} for name, t in model_tables.items()}
    measures: dict[str, tuple[str, str]] = {}
    for name, t in model_tables.items():
        for m in t.get("measures") or []:
            if m.get("name"):
                measures[str(m["name"]).lower()] = (name, _expression_text(m.get("expression")))

    tables: set[str] = set()
    fields: set[tuple[str, str]] = set()
    levels: set[tuple[str, str, str]] = set()
    for source in (report_json, pbir_parts):
        if source:
            _walk_layout(_decode(source), {}, tables, fields, levels)
    if not tables and not fields:
        return None

    used: dict[str, set[str]] = {}

    def _use(table: str, column: str | None = None) -> None:
        real = by_lower.get(table.lower())
        if not real:
            return
        bucket = used.setdefault(real, set())
        if column:
            real_col = columns_of[real].get(column.lower())
            if real_col:
                bucket.add(real_col)

    pending: deque[str] = deque()
    seen_measures: set[str] = set()

    def _use_field(table: str, prop: str) -> None:
        key = prop.lower()
        if key in measures and measures[key][0].lower() == table.lower():
            if key not in seen_measures:
                seen_measures.add(key)
                pending.append(key)
            return
        _use(table, prop)

    for table in tables:
        _use(table)
    for table, prop in fields:
        _use_field(table, prop)
    for table, hierarchy_name, level_name in levels:
        real = by_lower.get(table.lower())
        if not real:
            continue
        for hierarchy in model_tables[real].get("hierarchies") or []:
            if str(hierarchy.get("name")) == hierarchy_name:
                for level in hierarchy.get("levels") or []:
                    if str(level.get("name")) == level_name and level.get("column"):
                        _use(real, str(level["column"]))
        _use(real)

    names = sorted(model_tables, key=len, reverse=True)
    quoted_names = "|".join(re.escape(n.replace("'", "''")) for n in names) or r"(?!x)x"
    plain_names = "|".join(re.escape(n) for n in names if re.fullmatch(r"[A-Za-z_]\w*", n)) or r"(?!x)x"
    table_pattern = re.compile(rf"'({quoted_names})'|(?<![\[\w'])({plain_names})\b(?!\s*[\[(])", re.IGNORECASE)

    while pending:
        home, raw_text = measures[pending.popleft()]
        text = _DAX_NOISE.sub(lambda m: m.group(0) if m.group(0).startswith("'") else " ", raw_text)
        variables = {name.lower() for name in _DAX_VAR.findall(text)}
        _use(home)
        for quoted, plain, column in _COLUMN_REF.findall(text):
            table = (quoted.replace("''", "'") if quoted else plain)
            if table.lower() in by_lower:
                _use_field(by_lower[table.lower()], column)
        for name in _BARE_REF.findall(text):
            key = name.lower()
            if key in measures:
                if key not in seen_measures:
                    seen_measures.add(key)
                    pending.append(key)
            elif key in columns_of.get(home, {}):
                _use(home, name)
        for quoted, plain in table_pattern.findall(re.sub(r"\[[^\]]*\]", " ", text)):
            if quoted or plain.lower() not in variables:
                _use((quoted or plain).replace("''", "'"))

    graph: dict[str, set[tuple[str, str, str]]] = {}
    for rel in model_node.get("relationships") or []:
        if rel.get("isActive") is False:
            continue
        a, b = by_lower.get(str(rel.get("fromTable") or "").lower()), by_lower.get(str(rel.get("toTable") or "").lower())
        if not a or not b:
            continue
        a_col, b_col = str(rel.get("fromColumn") or ""), str(rel.get("toColumn") or "")
        graph.setdefault(a, set()).add((b, a_col, b_col))
        graph.setdefault(b, set()).add((a, b_col, a_col))

    targets = set(used)
    for start in list(targets):
        parents: dict[str, tuple[str, str, str] | None] = {start: None}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            for nxt, here_col, there_col in graph.get(current, ()):
                if nxt not in parents:
                    parents[nxt] = (current, here_col, there_col)
                    queue.append(nxt)
        for goal in targets:
            if goal == start or goal not in parents:
                continue
            node = goal
            while parents[node] is not None:
                prev, prev_col, node_col = parents[node]
                _use(prev, prev_col)
                _use(node, node_col)
                node = prev
    return used

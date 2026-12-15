"""Agent Migrator IQ: plans the Gold view that makes an Amber table's missing columns available."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

ChatModel = Callable[[str, str], str]

_PBI_TO_SQL_TYPE = {
    "int64": "BIGINT",
    "double": "DOUBLE",
    "decimal": "DECIMAL(38,10)",
    "string": "STRING",
    "datetime": "TIMESTAMP",
    "boolean": "BOOLEAN",
}
_TYPE_FAMILIES = {
    "BIGINT": ("bigint", "int", "integer", "long", "smallint", "tinyint"),
    "DOUBLE": ("double", "float", "decimal", "numeric"),
    "DECIMAL(38,10)": ("decimal", "numeric", "double", "float"),
    "STRING": ("string", "varchar", "char"),
    "TIMESTAMP": ("timestamp", "date"),
    "BOOLEAN": ("boolean",),
}
_FORBIDDEN_SQL = re.compile(r";|--|/\*|\b(insert|update|delete|merge|drop|alter|create|grant|revoke|truncate|call|copy)\b", re.IGNORECASE)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

SYSTEM_PROMPT = (
    "You translate Power BI column logic into Databricks SQL expressions for a single source table aliased `b`. "
    "Return only JSON of the form "
    '{"columns": [{"name": "<requested column>", "expression": "<SQL expression over b>", "explanation": "<one sentence>"}], '
    '"unresolved": [{"name": "<requested column>", "reason": "<why it cannot be derived from b alone>"}]}. '
    "Every requested column must appear in exactly one of the two lists. Use only columns of `b` that are listed. "
    "Never write a full statement, a subquery against another table, a semicolon or a comment. "
    "If a column needs another table, or you are not sure the logic is equivalent, put it in `unresolved`."
)


@dataclass
class ColumnPlan:
    pbi_column: str
    alias: str
    expression: str
    origin: str
    note: str = ""


@dataclass
class GoldBuild:
    pbi_table: str
    target_fqn: str
    base_table: str
    base_layer: str
    columns: list[ColumnPlan] = field(default_factory=list)
    unresolved: list[dict[str, str]] = field(default_factory=list)
    needs_mapping: bool = False

    @property
    def select_sql(self) -> str:
        select_list = ",\n".join(f"  {c.expression} AS {quote_identifier(c.alias)}" for c in self.columns)
        return f"SELECT\n{select_list}\nFROM {quote_fqn(self.base_table)} AS b"

    @property
    def ddl_sql(self) -> str:
        return f"CREATE OR REPLACE VIEW {quote_fqn(self.target_fqn)} AS\n{self.select_sql}"


def quote_identifier(name: str) -> str:
    return name if _IDENTIFIER.match(name) else f"`{name.replace('`', '``')}`"


def quote_fqn(fqn: str) -> str:
    return ".".join(quote_identifier(part) for part in fqn.split("."))


def to_snake(name: str) -> str:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name))
    return re.sub(r"[^a-z0-9]+", "_", spaced.lower()).strip("_") or "col"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _same_family(sql_type: str, base_type: str) -> bool:
    return any(base_type.lower().startswith(prefix) for prefix in _TYPE_FAMILIES.get(sql_type, ()))


def is_safe_expression(expression: str) -> bool:
    return bool(expression.strip()) and not _FORBIDDEN_SQL.search(expression)


def _rule_column(pbi_column: str, pbi_type: str, base_columns: dict[str, tuple[str, str]]) -> ColumnPlan | None:
    match = base_columns.get(_norm(pbi_column))
    if match is None:
        return None
    base_name, base_type = match
    reference = f"b.{quote_identifier(base_name)}"
    wanted = _PBI_TO_SQL_TYPE.get(pbi_type.lower())
    alias = to_snake(pbi_column)
    if wanted and not _same_family(wanted, base_type):
        return ColumnPlan(pbi_column, alias, f"CAST({reference} AS {wanted})", "cast", f"{base_type} cast to {wanted}")
    origin = "passthrough" if base_name == alias else "rename"
    return ColumnPlan(pbi_column, alias, reference, origin)


def _extract_json(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("model reply contained no JSON object")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise TypeError("model reply was not a JSON object")
    return parsed


def _model_request(
    pbi_table: str,
    base_table: str,
    base_columns: list[tuple[str, str]],
    pending: list[dict[str, Any]],
    m_expression: str,
    feedback: str,
) -> str:
    return json.dumps(
        {
            "power_bi_table": pbi_table,
            "source_table_b": base_table,
            "source_columns": [{"name": name, "type": col_type} for name, col_type in base_columns],
            "power_query_m": m_expression[:6000],
            "requested_columns": [
                {"name": p["pbi_column"], "power_bi_type": p["pbi_type"], "dax_expression": p["dax"][:4000]} for p in pending
            ],
            **({"previous_attempt_error": feedback} if feedback else {}),
        },
        indent=2,
    )


def plan_gold_build(
    pbi_table: str,
    model_table: dict[str, Any],
    required_columns: list[str],
    base_table: str,
    base_layer: str,
    base_columns: list[tuple[str, str]],
    gold_catalog: str,
    gold_schema: str,
    existing_gold_table: str | None,
    chat_model: ChatModel | None,
    feedback: str = "",
) -> GoldBuild:
    view_name = f"{existing_gold_table}_rpt" if existing_gold_table else to_snake(pbi_table)
    build = GoldBuild(
        pbi_table=pbi_table,
        target_fqn=f"{gold_catalog}.{gold_schema}.{view_name}",
        base_table=base_table,
        base_layer=base_layer,
        needs_mapping=bool(existing_gold_table),
    )
    base_by_norm = {_norm(name): (name, col_type) for name, col_type in base_columns}
    model_columns = {str(c.get("name") or ""): c for c in model_table.get("columns") or []}
    m_expression = "\n".join(
        "\n".join(expr) if isinstance(expr, list) else str(expr)
        for part in model_table.get("partitions") or []
        if (expr := (part.get("source") or {}).get("expression"))
    )

    pending: list[dict[str, Any]] = []
    for name in required_columns:
        model_column = model_columns.get(name, {})
        pbi_type = str(model_column.get("dataType") or "")
        dax = model_column.get("expression") or ""
        dax_text = "\n".join(dax) if isinstance(dax, list) else str(dax)
        planned = None if dax_text else _rule_column(name, pbi_type, base_by_norm)
        if planned:
            build.columns.append(planned)
        else:
            pending.append({"pbi_column": name, "pbi_type": pbi_type, "dax": dax_text})

    if not pending:
        return build
    if chat_model is None:
        build.unresolved.extend({"name": p["pbi_column"], "reason": "No model endpoint is configured for Agent Migrator IQ."} for p in pending)
        return build

    try:
        reply = _extract_json(chat_model(SYSTEM_PROMPT, _model_request(pbi_table, base_table, base_columns, pending, m_expression, feedback)))
    except Exception as exc:
        build.unresolved.extend({"name": p["pbi_column"], "reason": f"Model reply could not be used: {str(exc)[:160]}"} for p in pending)
        return build

    answered = {str(c.get("name") or ""): c for c in reply.get("columns") or [] if isinstance(c, dict)}
    declined = {str(u.get("name") or ""): str(u.get("reason") or "") for u in reply.get("unresolved") or [] if isinstance(u, dict)}
    for p in pending:
        name = p["pbi_column"]
        expression = str((answered.get(name) or {}).get("expression") or "")
        if name in answered and is_safe_expression(expression):
            build.columns.append(ColumnPlan(name, to_snake(name), expression, "model", str(answered[name].get("explanation") or "")))
        elif name in answered:
            build.unresolved.append({"name": name, "reason": "Model returned an expression that is not a plain SQL expression."})
        else:
            build.unresolved.append({"name": name, "reason": declined.get(name) or "Model did not return this column."})
    return build

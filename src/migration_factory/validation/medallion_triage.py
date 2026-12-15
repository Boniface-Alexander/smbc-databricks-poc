from __future__ import annotations

import re
from typing import Any

GREEN, AMBER, RED, UNKNOWN = "green", "amber", "red", "unknown"
PATH_BY_VERDICT = {GREEN: 1, AMBER: 2, RED: 3}
WAVE_BY_VERDICT = {GREEN: 1, AMBER: 2, RED: 3}
BASE_LAYERS = ("silver", "bronze")

BaseTables = dict[str, dict[str, list[tuple[str, str]]]]


def parse_locations(raw: Any) -> list[str]:
    parts = raw if isinstance(raw, list) else str(raw or "").replace("\n", ",").split(",")
    cleaned = [str(p).strip().strip(".") for p in parts]
    return list(dict.fromkeys(p for p in cleaned if p and 1 <= len(p.split(".")) <= 2))


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _find_base_table(names: list[str], base_tables: BaseTables) -> tuple[str, str, list[tuple[str, str]]] | None:
    wanted = {_norm(n) for n in names if n}
    for layer in BASE_LAYERS:
        for fqn, columns in base_tables.get(layer, {}).items():
            if _norm(fqn.split(".")[-1]) in wanted:
                return layer, fqn, columns
    return None


def triage_report(report: dict[str, Any], base_tables: BaseTables, layers_configured: bool) -> dict[str, Any]:
    """Adds the Green / Amber / Red verdict and, per table, where its raw data sits in Silver or Bronze."""
    if report.get("status") == "error":
        return {**report, "verdict": UNKNOWN, "path": None, "wave": None, "etl_tables": []}
    if report.get("status") == "ready":
        return {**report, "verdict": GREEN, "path": 1, "wave": 1, "etl_tables": []}

    tables: list[dict[str, Any]] = []
    etl_tables: list[dict[str, Any]] = []
    for table in report.get("tables") or []:
        if table.get("status") == "available":
            tables.append(table)
            continue
        base = _find_base_table([str(table.get("pbi_table") or ""), str(table.get("dbx_table") or "")], base_tables)
        base_columns = {_norm(c): c for c, _ in base[2]} if base else {}
        columns = [
            col if col.get("available") else {**col, "base_column": base_columns.get(_norm(str(col.get("pbi_column") or "")))}
            for col in table.get("columns") or []
        ]
        tables.append({**table, "columns": columns, "base_layer": base[0] if base else None, "base_table": base[1] if base else None})
        if table.get("status") == "missing" and base is None:
            etl_tables.append(
                {
                    "pbi_table": table.get("pbi_table"),
                    "columns": [c.get("pbi_column") for c in columns if not c.get("is_calculated")],
                }
            )

    verdict = UNKNOWN if not layers_configured else RED if etl_tables else AMBER
    return {
        **report,
        "tables": tables,
        "verdict": verdict,
        "path": PATH_BY_VERDICT.get(verdict),
        "wave": WAVE_BY_VERDICT.get(verdict),
        "etl_tables": etl_tables if verdict == RED else [],
    }


def build_etl_checklist(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per source table Data Engineering must ingest, most reports unlocked first."""
    by_table: dict[str, dict[str, Any]] = {}
    for report in reports:
        for etl in report.get("etl_tables") or []:
            key = _norm(str(etl.get("pbi_table") or ""))
            row = by_table.setdefault(key, {"pbi_table": etl.get("pbi_table"), "columns": [], "reports": []})
            row["columns"] = list(dict.fromkeys([*row["columns"], *(etl.get("columns") or [])]))
            row["reports"] = list(dict.fromkeys([*row["reports"], report.get("report_name")]))
    return sorted(by_table.values(), key=lambda r: (-len(r["reports"]), str(r["pbi_table"]).lower()))


def build_amber_groups(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Amber reports grouped by the Gold table they are waiting for, so one build unlocks several reports."""
    by_table: dict[str, dict[str, Any]] = {}
    for report in reports:
        if report.get("verdict") != AMBER:
            continue
        for table in report.get("tables") or []:
            if table.get("status") == "available":
                continue
            key = _norm(str(table.get("pbi_table") or ""))
            row = by_table.setdefault(
                key,
                {"pbi_table": table.get("pbi_table"), "base_layer": table.get("base_layer"), "base_table": table.get("base_table"), "reports": []},
            )
            row["reports"] = list(dict.fromkeys([*row["reports"], report.get("report_name")]))
    return sorted(by_table.values(), key=lambda r: (-len(r["reports"]), str(r["pbi_table"]).lower()))


def summarise_verdicts(reports: list[dict[str, Any]]) -> dict[str, int]:
    return {verdict: sum(1 for r in reports if r.get("verdict") == verdict) for verdict in (GREEN, AMBER, RED, UNKNOWN)}

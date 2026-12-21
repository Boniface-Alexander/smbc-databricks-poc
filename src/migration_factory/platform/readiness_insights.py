from __future__ import annotations

from collections import defaultdict
from typing import Any

_STATUS_RANK = {"error": 0, "missing_tables": 1, "missing_columns": 2, "ready": 3}


def report_gap_keys(report: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for table in report.get("tables") or []:
        if table.get("status") == "missing":
            keys.add(str(table.get("pbi_table")))
        elif table.get("status") == "partial":
            keys.update(f"{table.get('pbi_table')}.{c.get('pbi_column')}" for c in table.get("columns") or [] if not c.get("available"))
    return keys


def semantic_model_view(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for report in reports:
        grouped[str(report.get("model_id") or report.get("model_name") or "")].append(report)
    models = []
    for model_id, members in grouped.items():
        worst = min(members, key=lambda r: _STATUS_RANK.get(str(r.get("status")), 0))
        gaps = set().union(*(report_gap_keys(r) for r in members))
        models.append(
            {
                "model_id": model_id,
                "model_name": str(members[0].get("model_name") or model_id),
                "report_count": len(members),
                "reports": [{"report_id": r.get("report_id"), "report_name": r.get("report_name"), "status": r.get("status")} for r in members],
                "status": worst.get("status"),
                "missing_tables": sorted(g for g in gaps if "." not in g),
                "missing_columns": sorted(g for g in gaps if "." in g),
            }
        )
    return sorted(models, key=lambda m: (_STATUS_RANK.get(str(m["status"]), 0), -m["report_count"], m["model_name"].lower()))


def remediation_impact(reports: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    gaps_by_report = {str(r.get("report_id")): report_gap_keys(r) for r in reports if r.get("status") in ("missing_tables", "missing_columns")}
    names = {str(r.get("report_id")): str(r.get("report_name")) for r in reports}
    models = {str(r.get("report_id")): str(r.get("model_name") or "") for r in reports}
    affected: dict[str, list[str]] = defaultdict(list)
    for report_id, gaps in gaps_by_report.items():
        for gap in gaps:
            affected[gap].append(report_id)
    impact = []
    for gap, report_ids in affected.items():
        unlocks = [rid for rid in report_ids if gaps_by_report[rid] == {gap}]
        impact.append(
            {
                "gap": gap,
                "kind": "column" if "." in gap else "table",
                "unlocks": len(unlocks),
                "affects": len(report_ids),
                "reports": sorted(names[rid] for rid in report_ids),
                "models": sorted({models[rid] for rid in report_ids if models[rid]}),
            }
        )
    impact.sort(key=lambda i: (-i["unlocks"], -i["affects"], i["gap"].lower()))
    return impact[:limit]

from __future__ import annotations

from typing import Any

from migration_factory.models import (
    CheckStatus,
    MigrationItemRecord,
    MigrationRunRecord,
    ValidationResultRecord,
)

WAVE_LABELS = {
    1: "Wave 1 · Green: data ready, migrate now",
    2: "Wave 2 · Amber: Agent Migrator IQ builds the Gold layer",
    3: "Wave 3+ · Red: waiting for Data Engineering ETL",
    None: "Not classified: run the readiness scan with Silver and Bronze locations set",
}
PARITY_CHECK_CODE = "V4"


def _migration_status(item: MigrationItemRecord | None, parity: list[ValidationResultRecord]) -> str:
    if item is None:
        return "not_started"
    if item.state in ("validated", "promoted"):
        if any(p.status == CheckStatus.FAIL for p in parity):
            return "parity_failed"
        if parity and all(p.status == CheckStatus.PASS for p in parity):
            return "verified"
        return "migrated"
    if item.state in ("handed_off", "awaiting_operator"):
        return "staged"
    if item.state == "validation_review":
        return "needs_review"
    if item.state in ("skipped", "import_failed"):
        return "failed"
    return item.state


def build_portfolio(
    project_id: str,
    availability: dict[str, Any] | None,
    runs: list[MigrationRunRecord],
    evidence: list[ValidationResultRecord],
    gold_builds: list[dict[str, Any]],
) -> dict[str, Any]:
    """The single program status: every report's verdict, wave and migration progress."""
    latest_item: dict[str, MigrationItemRecord] = {}
    for run in sorted(runs, key=lambda r: r.created_at):
        for item in run.items:
            if item.asset_type == "report":
                latest_item[item.source_id] = item
    parity_by_item: dict[str, list[ValidationResultRecord]] = {}
    for record in evidence:
        if record.check_code == PARITY_CHECK_CODE:
            parity_by_item.setdefault(record.item_id, []).append(record)

    scanned = (availability or {}).get("reports") or []
    rows = [
        {
            "report_id": r["report_id"],
            "report_name": r["report_name"],
            "verdict": r.get("verdict") or "unknown",
            "path": r.get("path"),
            "wave": r.get("wave"),
            "missing_tables": r.get("missing_tables", 0),
            "missing_columns": r.get("missing_columns", 0),
            "flag_count": len(r.get("migration_flags") or []),
            "migration_status": _migration_status(
                latest_item.get(r["report_id"]),
                parity_by_item.get(latest_item[r["report_id"]].item_id, []) if r["report_id"] in latest_item else [],
            ),
        }
        for r in scanned
    ]
    waves = [
        {"wave": wave, "label": label, "reports": sorted((r for r in rows if r["wave"] == wave), key=lambda r: r["report_name"].lower())}
        for wave, label in WAVE_LABELS.items()
    ]
    return {
        "project_id": project_id,
        "scanned_at": (availability or {}).get("checked_at"),
        "medallion_configured": bool((availability or {}).get("medallion_configured")),
        "summary": {
            "total": len(rows),
            **{verdict: sum(1 for r in rows if r["verdict"] == verdict) for verdict in ("green", "amber", "red", "unknown")},
            "migrated": sum(1 for r in rows if r["migration_status"] in ("migrated", "verified", "parity_failed")),
            "verified": sum(1 for r in rows if r["migration_status"] == "verified"),
        },
        "waves": [w for w in waves if w["reports"] or w["wave"] is not None],
        "etl_checklist": (availability or {}).get("etl_checklist") or [],
        "amber_groups": (availability or {}).get("amber_groups") or [],
        "gold_builds": [
            {k: plan.get(k) for k in ("plan_id", "pbi_table", "target_fqn", "state", "reports", "validation_message")} for plan in gold_builds
        ],
    }

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from migration_factory.rationalization.scoring import hash_actor_id

USAGE_WINDOW_DAYS = 28


def aggregate_report_usage(events: list[dict[str, Any]], secret_salt: str, today: date) -> dict[str, dict[str, Any]]:
    """Per-report view counts for the window. Viewer identities are hashed here and only the counts are kept."""
    views: dict[str, int] = {}
    recent_views: dict[str, int] = {}
    viewers: dict[str, set[str]] = {}
    last_view: dict[str, date] = {}
    for event in events:
        report_id = str(event.get("ReportId") or "").lower()
        created = str(event.get("CreationTime") or "")
        if not report_id or not created:
            continue
        try:
            viewed_on = datetime.fromisoformat(created).date()
        except ValueError:
            continue
        age_days = (today - viewed_on).days
        if not 0 <= age_days < USAGE_WINDOW_DAYS:
            continue
        views[report_id] = views.get(report_id, 0) + 1
        if age_days < USAGE_WINDOW_DAYS // 2:
            recent_views[report_id] = recent_views.get(report_id, 0) + 1
        if event.get("UserId"):
            viewers.setdefault(report_id, set()).add(hash_actor_id(str(event["UserId"]), secret_salt))
        last_view[report_id] = max(last_view.get(report_id, viewed_on), viewed_on)
    return {
        report_id: {
            "report_id": report_id,
            "views_28d": total,
            "unique_viewers_28d": len(viewers.get(report_id, set())),
            "days_since_last_view": (today - last_view[report_id]).days,
            "trend_ratio": round(recent_views.get(report_id, 0) / total, 4),
        }
        for report_id, total in views.items()
    }

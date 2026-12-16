from __future__ import annotations

DASHBOARD_PAGE_LIMIT = 15
PDF_EXPORT_PAGE_LIMIT = 50


def build_migration_flags(
    page_count: int | None,
    premium_per_user: bool,
    sensitivity_label_id: str | None,
    rls_roles: list[str],
) -> list[dict[str, str]]:
    flags: list[dict[str, str]] = []
    if page_count is not None and page_count > DASHBOARD_PAGE_LIMIT:
        flags.append(
            {
                "code": "DASHBOARD_PAGE_LIMIT_EXCEEDED",
                "severity": "warning",
                "message": f"Report has {page_count} pages; a Databricks AI/BI dashboard holds up to {DASHBOARD_PAGE_LIMIT}. Split it into several dashboards.",
            }
        )
    if page_count is not None and page_count > PDF_EXPORT_PAGE_LIMIT:
        flags.append(
            {
                "code": "PDF_EXPORT_PAGE_LIMIT_EXCEEDED",
                "severity": "warning",
                "message": f"Report has {page_count} pages; Power BI exports at most {PDF_EXPORT_PAGE_LIMIT} per file, so the automated visual reference will fail. Attach one manually.",
            }
        )
    if premium_per_user:
        flags.append(
            {
                "code": "PREMIUM_PER_USER_NO_AUTO_EXPORT",
                "severity": "warning",
                "message": "Workspace is on Premium Per User; Power BI does not support automated export there. Attach the visual reference manually.",
            }
        )
    if sensitivity_label_id:
        flags.append(
            {
                "code": "SENSITIVITY_LABEL_PRESENT",
                "severity": "warning",
                "message": "Report carries a sensitivity label; a service principal cannot export it, and an encrypted label needs rights to remove it before extraction.",
            }
        )
    named_roles = [r for r in rls_roles if r]
    if named_roles:
        flags.append(
            {
                "code": "RLS_ROLES_NOT_MIGRATED",
                "severity": "warning",
                "message": f"Model defines row-level security roles ({', '.join(named_roles)}); they are not migrated. Rebuild them as Unity Catalog row filters and publish without embedded credentials.",
            }
        )
    return flags

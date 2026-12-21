from __future__ import annotations

import hashlib
import json
from typing import Any

STALE_SOURCE = "STALE_SOURCE"


def model_fingerprint(model_bim: dict[str, Any] | None) -> str:
    model = (model_bim or {}).get("model") or {}
    tables = []
    for table in sorted(model.get("tables") or [], key=lambda t: str(t.get("name") or "")):
        name = str(table.get("name") or "")
        if name.startswith(("LocalDateTable_", "DateTableTemplate_")):
            continue
        tables.append(
            {
                "name": name,
                "columns": sorted((str(c.get("name") or ""), str(c.get("dataType") or ""), str(c.get("expression") or "")) for c in table.get("columns") or []),
                "measures": sorted((str(m.get("name") or ""), str(m.get("expression") or "")) for m in table.get("measures") or []),
            }
        )
    canonical = {
        "tables": tables,
        "relationships": sorted(
            (str(r.get("fromTable")), str(r.get("fromColumn")), str(r.get("toTable")), str(r.get("toColumn"))) for r in model.get("relationships") or []
        ),
        "roles": rls_roles(model_bim),
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def rls_roles(model_bim: dict[str, Any] | None) -> list[dict[str, Any]]:
    roles = []
    for role in ((model_bim or {}).get("model") or {}).get("roles") or []:
        permissions = role.get("tablePermissions") or []
        roles.append(
            {
                "name": str(role.get("name") or ""),
                "row_filters": sorted(str(p.get("name") or "") for p in permissions if p.get("filterExpression")),
                "object_level": sorted(
                    {str(p.get("name") or "") for p in permissions if p.get("metadataPermission") == "none" or any(c.get("metadataPermission") == "none" for c in p.get("columnPermissions") or [])}
                ),
            }
        )
    return sorted(roles, key=lambda r: r["name"])


def _check(code: str, title: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "title": title, "status": status, "detail": detail, **extra}


def build_security_checks(
    *,
    roles: list[dict[str, Any]] | None,
    roles_error: str,
    uc_row_filters: list[str] | None,
    grants: list[dict[str, str]] | None,
    grants_error: str,
    schema_fqn: str,
    embed_credentials: bool,
    staged_fingerprint: str,
    current_fingerprint: str,
    drift_error: str,
    signoff: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    if roles is None:
        checks.append(_check("RLS_ROLES", "Power BI RLS / OLS roles", "review", f"Could not read the source model's roles: {roles_error}"))
    elif not roles:
        checks.append(_check("RLS_ROLES", "Power BI RLS / OLS roles", "pass", "The source semantic model defines no RLS or OLS roles."))
    else:
        names = ", ".join(r["name"] for r in roles)
        filtered = sorted({t for r in roles for t in r["row_filters"]})
        if uc_row_filters:
            detail = f"{len(roles)} source role(s) ({names}) filter {', '.join(filtered) or 'no tables'}; Unity Catalog row filters exist on {', '.join(uc_row_filters)}. Confirm they enforce the same rules."
        else:
            detail = f"{len(roles)} source role(s) ({names}) filter {', '.join(filtered) or 'no tables'}; no Unity Catalog row filter was found on {schema_fqn}. Apply a row filter or group grant before production."
        checks.append(_check("RLS_ROLES", "Power BI RLS / OLS roles", "review", detail, roles=roles))
    if grants is None:
        checks.append(_check("UC_GRANTS", "Unity Catalog grants", "review", f"Could not read grants on {schema_fqn}: {grants_error}"))
    else:
        readers = sorted({g["principal"] for g in grants if g.get("privilege") in ("SELECT", "ALL PRIVILEGES")})
        users = sorted({g["principal"] for g in grants if g.get("privilege") in ("USE SCHEMA", "ALL PRIVILEGES")})
        catalog_users = sorted({g["principal"] for g in grants if g.get("privilege") in ("USE CATALOG", "ALL PRIVILEGES") and g.get("securable") == "catalog"})
        status = "pass" if readers and users else "review"
        checks.append(
            _check(
                "UC_GRANTS",
                "Unity Catalog grants",
                status,
                f"USE CATALOG: {', '.join(catalog_users) or 'none'} · USE SCHEMA: {', '.join(users) or 'none'} · SELECT: {', '.join(readers) or 'none'} on {schema_fqn} (schema and inherited catalog grants).",
                grants=grants,
            )
        )
    checks.append(
        _check(
            "VIEWER_IDENTITY",
            "Dashboard viewer identity",
            "review" if embed_credentials else "pass",
            "Published with embedded credentials: every viewer reads data as the publisher, so Unity Catalog row filters do not apply per viewer."
            if embed_credentials
            else "Published without embedded credentials: each viewer queries with their own Unity Catalog permissions.",
        )
    )
    if not staged_fingerprint:
        checks.append(_check(STALE_SOURCE, "Source model drift", "review", "No source fingerprint was recorded when this report was staged; re-stage it to track drift."))
    elif not current_fingerprint:
        checks.append(_check(STALE_SOURCE, "Source model drift", "review", f"Could not read the current source model: {drift_error}"))
    elif staged_fingerprint != current_fingerprint:
        checks.append(
            _check(
                STALE_SOURCE,
                "Source model drift",
                "fail",
                f"STALE_SOURCE: the Power BI semantic model changed after migration (staged {staged_fingerprint[:12]}…, now {current_fingerprint[:12]}…). Re-stage and re-validate.",
            )
        )
    else:
        checks.append(_check(STALE_SOURCE, "Source model drift", "pass", f"The source model matches the staged version ({staged_fingerprint[:12]}…)."))
    if signoff:
        checks.append(_check("SIGNOFF", "Operator security sign-off", "pass", f"Signed off by {signoff['actor']} at {signoff['at']}.", signoff=signoff))
    else:
        checks.append(_check("SIGNOFF", "Operator security sign-off", "review", "Confirm RLS/OLS access policies have been independently verified before promoting to production."))
    return checks

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from migration_factory.live.fabric_client import (
    FABRIC_SCOPE,
    PBI_SCOPE,
    LiveFabricClient,
    MinIntervalThrottle,
)
from migration_factory.live.http import HttpSession

PBI_ADMIN = "https://api.powerbi.com/v1.0/myorg/admin/workspaces"
FABRIC_ADMIN_DOMAINS = "https://api.fabric.microsoft.com/v1/admin/domains"

MAX_WORKSPACES_PER_SCAN = 100
MAX_CONCURRENT_SCANS = 16
DEFAULT_POLL_INTERVAL_S = 30.0
DEFAULT_MAX_SCAN_WAIT_S = 1800.0
DOMAINS_MIN_INTERVAL_S = 60.0 / 24

UNASSIGNED_DOMAIN_NAME = "Unassigned"

ADMIN_API_REMEDIATION = [
    "A Fabric administrator must enable 'Service principals can access read-only admin APIs' "
    "(Admin portal > Tenant settings > Admin API settings) for a security group that contains this app.",
    "The app registration must not have any admin-consent-required Power BI application permissions in Entra ID.",
    "For table counts, also enable 'Enhance admin APIs responses with detailed metadata'.",
    "When signing in as a user instead of a service principal, the user must be a Fabric administrator "
    "and the token must carry Tenant.Read.All or Tenant.ReadWrite.All.",
]

TokenProvider = Callable[[str], str]


class _Http(Protocol):
    def get(self, url: str, **kwargs: Any) -> httpx.Response: ...

    def post(self, url: str, **kwargs: Any) -> httpx.Response: ...


class TenantScanError(Exception):
    def __init__(self, code: str, message: str, http_status: int | None = None, endpoint: str = "", remediation: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.endpoint = endpoint
        self.remediation = remediation or []

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "httpStatus": self.http_status,
            "endpoint": self.endpoint,
            "remediation": self.remediation,
        }


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except Exception:
        return (resp.text or "")[:300]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or "")[:300]
        return str(body.get("message") or body.get("errorCode") or err or "")[:300]
    return str(body)[:300]


def _admin_api_error(resp: httpx.Response, endpoint: str) -> TenantScanError:
    detail = _error_detail(resp)
    status = resp.status_code
    if status in (401, 403):
        return TenantScanError(
            "admin_api_unauthorized" if status == 401 else "admin_api_forbidden",
            f"Power BI admin scanner API refused the request (HTTP {status}"
            + (f": {detail}" if detail else "")
            + "). The service principal is not allowed to call read-only admin APIs.",
            status,
            endpoint,
            ADMIN_API_REMEDIATION,
        )
    if status == 429:
        retry_after = resp.headers.get("Retry-After") or "unknown"
        return TenantScanError(
            "rate_limited",
            f"Power BI admin API rate limit reached (Retry-After: {retry_after}s). Try the scan again later.",
            status,
            endpoint,
        )
    return TenantScanError("http_error", f"HTTP {status} from {endpoint}" + (f": {detail}" if detail else ""), status, endpoint)


def _totals(domains: int, workspaces: int, models: int, reports: int) -> dict[str, int]:
    return {"domains": domains, "workspaces": workspaces, "semanticModels": models, "reports": reports}


class TenantScanner:
    def __init__(
        self,
        token_provider: TokenProvider,
        http: _Http | None = None,
        *,
        tenant_id: str = "",
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        max_scan_wait_s: float = DEFAULT_MAX_SCAN_WAIT_S,
        max_concurrent_scans: int = MAX_CONCURRENT_SCANS,
        domains_min_interval_s: float = DOMAINS_MIN_INTERVAL_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token_provider
        self._http: _Http = http or HttpSession()
        self.tenant_id = tenant_id
        self.poll_interval_s = poll_interval_s
        self.max_scan_wait_s = max_scan_wait_s
        self.max_concurrent_scans = max(1, min(MAX_CONCURRENT_SCANS, max_concurrent_scans))
        self._domains_throttle = MinIntervalThrottle(domains_min_interval_s)
        self._sleep = sleep

    @classmethod
    def from_fabric_client(cls, client: LiveFabricClient, **kwargs: Any) -> TenantScanner:
        kwargs.setdefault("tenant_id", str(client.config.get("tenant_id") or ""))
        return cls(client._get_token, client._http, **kwargs)

    def _headers(self, scope: str) -> dict[str, str]:
        try:
            token = self._token(scope)
        except Exception as exc:
            raise TenantScanError("token_failed", f"Could not obtain an access token for {scope}: {exc}") from exc
        return {"Authorization": f"Bearer {token}"}

    def scan(self, *, exclude_personal_workspaces: bool = True, exclude_inactive_workspaces: bool = True) -> dict[str, Any]:
        started = datetime.now(timezone.utc).isoformat()
        notes: list[str] = []
        try:
            workspace_ids = self._list_workspace_ids(exclude_personal_workspaces, exclude_inactive_workspaces)
            scanned, failures = self._scan_workspaces(workspace_ids)
        except TenantScanError as exc:
            return {
                "status": "error",
                "tenantId": self.tenant_id,
                "scannedAt": started,
                "error": exc.as_dict(),
                "notes": notes,
                "totals": _totals(0, 0, 0, 0),
                "domains": [],
            }
        notes.extend(failures)
        domains, workspace_domain, domain_note = self._load_domains()
        if domain_note:
            notes.append(domain_note)
        tree = self._build_tree(scanned, domains, workspace_domain, notes)
        return {
            "status": "partial" if failures else "ok",
            "tenantId": self.tenant_id,
            "scannedAt": started,
            "error": None,
            "notes": notes,
            **tree,
        }

    def _list_workspace_ids(self, exclude_personal: bool, exclude_inactive: bool) -> list[str]:
        endpoint = f"{PBI_ADMIN}/modified"
        resp = self._http.get(
            endpoint,
            params={
                "excludePersonalWorkspaces": str(exclude_personal),
                "excludeInActiveWorkspaces": str(exclude_inactive),
            },
            headers=self._headers(PBI_SCOPE),
            timeout=60.0,
        )
        if resp.status_code != 200:
            raise _admin_api_error(resp, endpoint)
        body = resp.json()
        rows = body if isinstance(body, list) else body.get("value") or []
        return list(dict.fromkeys(str(row["id"]) for row in rows if isinstance(row, dict) and row.get("id")))

    def _start_scan(self, batch: list[str]) -> str:
        endpoint = f"{PBI_ADMIN}/getInfo"
        resp = self._http.post(
            endpoint,
            params={"lineage": "True", "datasetSchema": "True", "datasourceDetails": "False", "datasetExpressions": "False", "getArtifactUsers": "False"},
            json={"workspaces": batch},
            headers=self._headers(PBI_SCOPE),
            timeout=60.0,
        )
        if resp.status_code not in (200, 202):
            raise _admin_api_error(resp, endpoint)
        return str(resp.json()["id"])

    def _scan_status(self, scan_id: str) -> dict[str, Any]:
        endpoint = f"{PBI_ADMIN}/scanStatus/{scan_id}"
        resp = self._http.get(endpoint, headers=self._headers(PBI_SCOPE), timeout=30.0)
        if resp.status_code != 200:
            raise _admin_api_error(resp, endpoint)
        body = resp.json()
        return body if isinstance(body, dict) else {}

    def _scan_result(self, scan_id: str) -> list[dict[str, Any]]:
        endpoint = f"{PBI_ADMIN}/scanResult/{scan_id}"
        resp = self._http.get(endpoint, headers=self._headers(PBI_SCOPE), timeout=120.0)
        if resp.status_code != 200:
            raise _admin_api_error(resp, endpoint)
        return [ws for ws in resp.json().get("workspaces") or [] if isinstance(ws, dict)]

    def _scan_workspaces(self, workspace_ids: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
        batches = [workspace_ids[i : i + MAX_WORKSPACES_PER_SCAN] for i in range(0, len(workspace_ids), MAX_WORKSPACES_PER_SCAN)]
        scanned: list[dict[str, Any]] = []
        failures: list[str] = []
        for wave_start in range(0, len(batches), self.max_concurrent_scans):
            wave = batches[wave_start : wave_start + self.max_concurrent_scans]
            pending = {self._start_scan(batch): len(batch) for batch in wave}
            waited = 0.0
            while pending:
                self._sleep(self.poll_interval_s)
                waited += self.poll_interval_s
                for scan_id in list(pending):
                    status = self._scan_status(scan_id)
                    state = str(status.get("status") or "")
                    if state == "Succeeded":
                        scanned.extend(self._scan_result(scan_id))
                        pending.pop(scan_id)
                    elif state == "Failed":
                        err = status.get("error") or {}
                        detail = str(err.get("message") or err.get("code") or "no detail") if isinstance(err, dict) else str(err)
                        failures.append(f"Scan {scan_id} of {pending.pop(scan_id)} workspace(s) failed: {detail}")
                if pending and waited >= self.max_scan_wait_s:
                    for scan_id, count in pending.items():
                        failures.append(f"Scan {scan_id} of {count} workspace(s) did not finish within {int(self.max_scan_wait_s)}s.")
                    pending.clear()
        return scanned, failures

    def _domains_get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        self._domains_throttle.wait()
        return self._http.get(url, params=params, headers=self._headers(FABRIC_SCOPE), timeout=30.0)

    def _load_domains(self) -> tuple[list[dict[str, Any]], dict[str, str], str]:
        unavailable = (
            "Domains API unavailable ({reason}); all workspaces are shown under 'Unassigned'. "
            "Listing domains needs Fabric administrator rights (for a service principal, admin API access enabled in Admin API settings)."
        )
        try:
            resp = self._domains_get(FABRIC_ADMIN_DOMAINS)
            if resp.status_code != 200:
                return [], {}, unavailable.format(reason=f"HTTP {resp.status_code}: {_error_detail(resp)}".rstrip(": "))
            domains = [
                {
                    "id": str(d["id"]),
                    "name": str(d.get("displayName") or d["id"]),
                    "parentDomainId": d.get("parentDomainId"),
                }
                for d in resp.json().get("domains") or []
                if isinstance(d, dict) and d.get("id")
            ]
            workspace_domain: dict[str, str] = {}
            for domain in sorted(domains, key=lambda d: d["parentDomainId"] is None):
                url = f"{FABRIC_ADMIN_DOMAINS}/{domain['id']}/workspaces"
                token: str | None = None
                while True:
                    page = self._domains_get(url, {"continuationToken": token} if token else None)
                    if page.status_code != 200:
                        return domains, workspace_domain, (
                            f"Workspace list for domain '{domain['name']}' unavailable (HTTP {page.status_code}); "
                            "its workspaces may appear under 'Unassigned'."
                        )
                    body = page.json()
                    for ws in body.get("value") or []:
                        if isinstance(ws, dict) and ws.get("id"):
                            workspace_domain.setdefault(str(ws["id"]), domain["id"])
                    token = body.get("continuationToken")
                    if not token:
                        break
            return domains, workspace_domain, ""
        except TenantScanError as exc:
            return [], {}, unavailable.format(reason=exc.message)
        except httpx.HTTPError as exc:
            return [], {}, unavailable.format(reason=str(exc))

    def _build_tree(
        self,
        scanned: list[dict[str, Any]],
        domains: list[dict[str, Any]],
        workspace_domain: dict[str, str],
        notes: list[str],
    ) -> dict[str, Any]:
        workspaces: dict[str, dict[str, Any]] = {}
        for ws in scanned:
            if ws.get("id"):
                workspaces.setdefault(str(ws["id"]), ws)

        models: dict[str, dict[str, Any]] = {}
        model_workspace: dict[str, str] = {}
        for ws_id, ws in workspaces.items():
            for ds in ws.get("datasets") or []:
                if not isinstance(ds, dict) or not ds.get("id") or str(ds["id"]) in models:
                    continue
                tables = ds.get("tables")
                models[str(ds["id"])] = {
                    "id": str(ds["id"]),
                    "name": str(ds.get("name") or ds["id"]),
                    "configuredBy": ds.get("configuredBy"),
                    "tablesCount": len(tables) if isinstance(tables, list) and tables else None,
                    "schemaRetrievalError": ds.get("schemaRetrievalError"),
                    "reports": [],
                    "crossWorkspaceReports": [],
                }
                model_workspace[str(ds["id"])] = ws_id

        unbound: dict[str, list[dict[str, Any]]] = {ws_id: [] for ws_id in workspaces}
        report_count: dict[str, int] = {ws_id: 0 for ws_id in workspaces}
        seen_reports: set[str] = set()
        for ws_id, ws in workspaces.items():
            for rep in ws.get("reports") or []:
                if not isinstance(rep, dict) or not rep.get("id") or str(rep["id"]) in seen_reports:
                    continue
                seen_reports.add(str(rep["id"]))
                report_count[ws_id] += 1
                dataset_id = str(rep.get("datasetId") or "")
                entry = {
                    "id": str(rep["id"]),
                    "name": str(rep.get("name") or rep["id"]),
                    "reportType": rep.get("reportType"),
                    "workspaceId": ws_id,
                    "workspaceName": str(ws.get("name") or ws_id),
                }
                model = models.get(dataset_id)
                if model is None:
                    unbound[ws_id].append({**entry, "datasetId": dataset_id or None, "datasetWorkspaceId": rep.get("datasetWorkspaceId")})
                elif model_workspace[dataset_id] == ws_id:
                    model["reports"].append(entry)
                else:
                    model["crossWorkspaceReports"].append(entry)

        models_by_workspace: dict[str, list[dict[str, Any]]] = {ws_id: [] for ws_id in workspaces}
        for model_id, model in models.items():
            models_by_workspace[model_workspace[model_id]].append(model)

        if models and all(m["tablesCount"] is None for m in models.values()):
            notes.append(
                "No table metadata was returned. Enable 'Enhance admin APIs responses with detailed metadata' in Admin API settings to see table counts."
            )

        known_domains = {d["id"] for d in domains}
        domain_nodes: dict[str | None, dict[str, Any]] = {
            d["id"]: {"id": d["id"], "name": d["name"], "parentDomainId": d["parentDomainId"], "isUnassigned": False, "workspaces": []}
            for d in domains
        }
        unassigned = {"id": None, "name": UNASSIGNED_DOMAIN_NAME, "parentDomainId": None, "isUnassigned": True, "workspaces": []}

        for ws_id, ws in workspaces.items():
            node = {
                "id": ws_id,
                "name": str(ws.get("name") or ws_id),
                "type": ws.get("type"),
                "state": ws.get("state"),
                "reportCount": report_count[ws_id],
                "semanticModels": sorted(models_by_workspace[ws_id], key=lambda m: m["name"].lower()),
                "unboundReports": unbound[ws_id],
            }
            domain_id = workspace_domain.get(ws_id)
            target = domain_nodes[domain_id] if domain_id in known_domains else unassigned
            target["workspaces"].append(node)

        result_domains = sorted(domain_nodes.values(), key=lambda d: str(d["name"]).lower())
        if unassigned["workspaces"]:
            result_domains.append(unassigned)
        for domain in result_domains:
            domain["workspaces"].sort(key=lambda w: w["name"].lower())
            domain["totals"] = {
                "workspaces": len(domain["workspaces"]),
                "semanticModels": sum(len(w["semanticModels"]) for w in domain["workspaces"]),
                "reports": sum(w["reportCount"] for w in domain["workspaces"]),
            }

        return {
            "totals": _totals(len(domains), len(workspaces), len(models), len(seen_reports)),
            "domains": result_domains,
        }

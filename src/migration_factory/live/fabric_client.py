"""Live Microsoft Fabric & Power BI REST API Client + OAuth2 Device-Code Flow (No mocks)."""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid
import zipfile
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx

from migration_factory.models import LayoutFormat
from migration_factory.packager.pbir_adapter import pbir_to_legacy_report_json
from migration_factory.ports import LayoutBundle, ModelBundle

# Microsoft Azure CLI / Power BI first-party public client ID supporting delegated Fabric & Power BI scopes
FABRIC_PUBLIC_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
PBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"

_FLOW_LOCK = threading.Lock()
_DEVICE_FLOWS: dict[str, dict[str, Any]] = {}

# Power BI executeQueries allows 120 requests per minute per user.
DAX_MIN_INTERVAL_S = 60.0 / 110
DAX_MAX_ATTEMPTS = 4


class MinIntervalThrottle:
    def __init__(self, min_interval_s: float) -> None:
        self._min_interval_s = min_interval_s
        self._lock = threading.Lock()
        self._next_slot = 0.0

    def wait(self) -> float:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._min_interval_s
        delay = slot - now
        if delay > 0:
            time.sleep(delay)
        return delay


_DAX_THROTTLE = MinIntervalThrottle(DAX_MIN_INTERVAL_S)


def format_entra_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except Exception:
        body = {}
    if isinstance(body, dict):
        desc = (str(body.get("error_description") or body.get("message") or "").splitlines() or [""])[0].strip()
        if "AADSTS7000222" in desc:
            return "AADSTS7000222: Entra Service Principal client_secret has expired. Rotate the secret or click 'Sign in with Microsoft'."
        if "AADSTS7000215" in desc:
            return "AADSTS7000215: Invalid client secret provided — ensure you entered the Secret VALUE (not the Secret ID), or click 'Sign in with Microsoft'."
        if desc:
            return desc[:260]
    return f"Fabric API failed (HTTP {resp.status_code}): {resp.text[:200]}"


def start_fabric_device_login(tenant_id: str = "organizations") -> dict[str, Any]:
    """Starts real Microsoft OAuth2 Device-Code Flow via standard HTTP (zero extra deps)."""
    clean_tenant = tenant_id.strip() or "organizations"
    resp = httpx.post(
        f"https://login.microsoftonline.com/{clean_tenant}/oauth2/v2.0/devicecode",
        data={
            "client_id": FABRIC_PUBLIC_CLIENT_ID,
            "scope": f"{FABRIC_SCOPE} offline_access openid profile email",
        },
        timeout=20.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(format_entra_error(resp))
    data = resp.json()
    flow_id = f"msal_{uuid.uuid4().hex[:10]}"
    device_code = data["device_code"]
    interval = max(2, int(data.get("interval", 5)))
    expires_in = int(data.get("expires_in", 600))

    with _FLOW_LOCK:
        _DEVICE_FLOWS[flow_id] = {
            "status": "pending",
            "user_code": data["user_code"],
            "verification_uri": data.get("verification_uri") or "https://microsoft.com/devicelogin",
            "message": data.get("message") or "",
            "tenant_id": clean_tenant,
        }

    def _poll_token() -> None:
        deadline = time.time() + expires_in
        token_url = f"https://login.microsoftonline.com/{clean_tenant}/oauth2/v2.0/token"
        while time.time() < deadline:
            time.sleep(interval)
            try:
                tr = httpx.post(
                    token_url,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "client_id": FABRIC_PUBLIC_CLIENT_ID,
                        "device_code": device_code,
                    },
                    timeout=20.0,
                )
                body = tr.json()
                if tr.status_code == 200 and body.get("access_token"):
                    username = _extract_jwt_upn(body.get("id_token") or body["access_token"])
                    with _FLOW_LOCK:
                        if flow_id in _DEVICE_FLOWS:
                            _DEVICE_FLOWS[flow_id].update(
                                {
                                    "status": "succeeded",
                                    "username": username,
                                    "access_token": body["access_token"],
                                    "refresh_token": body.get("refresh_token", ""),
                                }
                            )
                    return
                err = body.get("error", "")
                if err in ("authorization_pending", "slow_down"):
                    if err == "slow_down":
                        time.sleep(5)
                    continue
                with _FLOW_LOCK:
                    if flow_id in _DEVICE_FLOWS:
                        _DEVICE_FLOWS[flow_id].update({"status": "failed", "error": body.get("error_description") or err})
                return
            except Exception as exc:
                with _FLOW_LOCK:
                    if flow_id in _DEVICE_FLOWS:
                        _DEVICE_FLOWS[flow_id].update({"status": "failed", "error": str(exc)})
                return
        with _FLOW_LOCK:
            if flow_id in _DEVICE_FLOWS and _DEVICE_FLOWS[flow_id]["status"] == "pending":
                _DEVICE_FLOWS[flow_id].update({"status": "failed", "error": "Device login code expired."})

    threading.Thread(target=_poll_token, daemon=True).start()
    return {
        "flow_id": flow_id,
        "user_code": data["user_code"],
        "verification_uri": data.get("verification_uri") or "https://microsoft.com/devicelogin",
        "message": data.get("message") or "",
    }


def poll_fabric_device_login(flow_id: str) -> dict[str, Any]:
    with _FLOW_LOCK:
        if flow_id not in _DEVICE_FLOWS:
            raise KeyError(flow_id)
        return dict(_DEVICE_FLOWS[flow_id])


def _extract_jwt_upn(jwt_token: str) -> str:
    try:
        parts = jwt_token.split(".")
        if len(parts) >= 2:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            return str(claims.get("preferred_username") or claims.get("upn") or claims.get("email") or "fabric_user")
    except Exception:
        pass
    return "fabric_user"


class LiveFabricClient:
    """Real Microsoft Fabric & Power BI REST client driven by Vault account credentials."""

    def __init__(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        self.config = config
        self.secrets = secrets

    def _get_token(self, scope: str = FABRIC_SCOPE) -> str:
        tenant_id = str(self.config.get("tenant_id") or "organizations").strip() or "organizations"

        # 1. Refresh delegated token if refresh_token is stored (works across both Fabric and Power BI scopes)
        refresh_tok = str(self.secrets.get("refresh_token") or "").strip()
        if refresh_tok:
            r = httpx.post(
                f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": FABRIC_PUBLIC_CLIENT_ID,
                    "refresh_token": refresh_tok,
                    "scope": f"{scope} offline_access",
                },
                timeout=20.0,
            )
            if r.status_code == 200 and r.json().get("access_token"):
                return str(r.json()["access_token"])

        # 2. Direct bearer token (for Fabric scope)
        if scope == FABRIC_SCOPE and self.secrets.get("access_token"):
            return self.secrets["access_token"].strip()

        # 3. Entra ID Service Principal (client_credentials)
        client_id = str(self.config.get("client_id") or "").strip()
        client_secret = str(self.secrets.get("client_secret") or "").strip()
        if tenant_id and client_id and client_secret:
            r = httpx.post(
                f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": scope,
                },
                timeout=20.0,
            )
            if r.status_code != 200:
                raise PermissionError(format_entra_error(r))
            return str(r.json()["access_token"])

        if self.secrets.get("access_token"):
            return self.secrets["access_token"].strip()

        raise PermissionError("No valid Fabric credentials found. Sign in with Microsoft or configure Service Principal in Accounts & Settings.")

    def list_workspaces(self) -> list[dict[str, Any]]:
        fabric_err: Exception | None = None
        try:
            token = self._get_token(FABRIC_SCOPE)
            resp = httpx.get(
                "https://api.fabric.microsoft.com/v1/workspaces",
                headers={"Authorization": f"Bearer {token}"},
                timeout=20.0,
            )
            if resp.status_code == 200:
                return [
                    {
                        "workspace_id": str(ws["id"]),
                        "name": str(ws.get("displayName") or ws["id"]),
                        "capacity_type": str(ws.get("type") or "Workspace"),
                    }
                    for ws in (resp.json().get("value") or [])
                    if ws.get("id")
                ]
            fabric_err = PermissionError(format_entra_error(resp))
        except Exception as exc:
            fabric_err = exc

        # Fallback: Power BI REST API (/v1.0/myorg/groups) for SPNs granted Power BI API scopes
        try:
            pbi_token = self._get_token(PBI_SCOPE)
            pbi_resp = httpx.get(
                "https://api.powerbi.com/v1.0/myorg/groups",
                headers={"Authorization": f"Bearer {pbi_token}"},
                timeout=20.0,
            )
            if pbi_resp.status_code == 200:
                return [
                    {
                        "workspace_id": str(g["id"]),
                        "name": str(g.get("name") or g["id"]),
                        "capacity_type": "Power BI Workspace",
                    }
                    for g in (pbi_resp.json().get("value") or [])
                    if g.get("id")
                ]
        except Exception:
            pass

        assert fabric_err is not None
        raise fabric_err

    def list_semantic_models(self, workspace_id: str) -> list[dict[str, Any]]:
        token = self._get_token(FABRIC_SCOPE)
        resp = httpx.get(
            f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/semanticModels",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20.0,
        )
        if resp.status_code != 200:
            raise PermissionError(format_entra_error(resp))
        return [
            {
                "model_id": str(sm["id"]),
                "name": str(sm.get("displayName") or sm["id"]),
                "description": str(sm.get("description") or ""),
            }
            for sm in (resp.json().get("value") or [])
            if sm.get("id")
        ]

    def list_reports(self, workspace_id: str) -> list[dict[str, Any]]:
        """Lists reports with datasetId binding via Power BI REST API (group + personal workspace), falling back to Fabric Items API."""
        # Prefer Power BI API because it includes exact datasetId (report -> semantic model link)
        try:
            pbi_token = self._get_token(PBI_SCOPE)
            r = httpx.get(
                f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports",
                headers={"Authorization": f"Bearer {pbi_token}"},
                timeout=20.0,
            )
            # Personal workspace ("My workspace") requires /v1.0/myorg/reports without /groups/{ws_id}
            if r.status_code == 401 and "GroupNotAccessible" in (r.text or ""):
                r = httpx.get(
                    "https://api.powerbi.com/v1.0/myorg/reports",
                    headers={"Authorization": f"Bearer {pbi_token}"},
                    timeout=20.0,
                )
            if r.status_code == 200:
                return [
                    {
                        "report_id": str(rep["id"]),
                        "name": str(rep.get("name") or rep["id"]),
                        "model_id": str(rep.get("datasetId") or ""),
                        "report_type": str(rep.get("reportType") or "PowerBIReport"),
                        "web_url": str(rep.get("webUrl") or ""),
                    }
                    for rep in (r.json().get("value") or [])
                    if rep.get("id")
                ]
        except Exception:
            pass

        # Fallback: Fabric Reports endpoint (match semantic model by name when datasetId is omitted)
        token = self._get_token(FABRIC_SCOPE)
        resp = httpx.get(
            f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/reports",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20.0,
        )
        if resp.status_code != 200:
            raise PermissionError(format_entra_error(resp))
        models_by_name: dict[str, str] = {}
        try:
            for m in self.list_semantic_models(workspace_id):
                models_by_name[str(m["name"]).strip().lower()] = str(m["model_id"])
        except Exception:
            pass
        return [
            {
                "report_id": str(rep["id"]),
                "name": str(rep.get("displayName") or rep["id"]),
                "model_id": models_by_name.get(str(rep.get("displayName") or "").strip().lower(), ""),
                "report_type": "PowerBIReport",
                "web_url": "",
            }
            for rep in (resp.json().get("value") or [])
            if rep.get("id")
        ]

    def _poll_lro(self, resp: httpx.Response, headers: dict[str, str]) -> dict[str, Any]:
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code != 202:
            raise PermissionError(format_entra_error(resp))

        op_url = resp.headers.get("Location") or ""
        if not op_url and resp.headers.get("x-ms-operation-id"):
            op_url = f"https://api.fabric.microsoft.com/v1/operations/{resp.headers['x-ms-operation-id']}"
        retry_s = max(1, min(int(resp.headers.get("Retry-After", "2")), 5))
        for _ in range(30):
            time.sleep(retry_s)
            poll = httpx.get(op_url, headers=headers, timeout=25.0)
            poll.raise_for_status()
            pdata = poll.json()
            status = str(pdata.get("status") or "")
            if status == "Succeeded":
                if "definition" in pdata:
                    return pdata
                if isinstance(pdata.get("result"), dict) and "definition" in pdata["result"]:
                    return pdata["result"]
                res = httpx.get(f"{op_url.rstrip('/')}/result", headers=headers, timeout=30.0)
                res.raise_for_status()
                return res.json()
            if status in ("Failed", "Cancelled"):
                raise RuntimeError(f"Fabric getDefinition LRO failed: {pdata}")
        raise TimeoutError("Fabric getDefinition LRO timed out.")

    def fetch_model_definition(self, workspace_id: str, model_id: str, model_name: str = "") -> ModelBundle:
        token = self._get_token(FABRIC_SCOPE)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        # 1. Fetch TMSL (model.bim) for .pbit DataModelSchema + M-expression inspection
        tmsl_resp = httpx.post(
            f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/semanticModels/{model_id}/getDefinition?format=TMSL",
            headers=headers,
            timeout=30.0,
        )
        tmsl_payload = self._poll_lro(tmsl_resp, headers)
        tmsl_bim: dict[str, Any] = {}
        for part in ((tmsl_payload.get("definition") or {}).get("parts")) or []:
            if str(part.get("path", "")).endswith("model.bim"):
                tmsl_bim = json.loads(base64.b64decode(part["payload"]).decode("utf-8"))

        # 2. Fetch TMDL parts for Wave 1 Genie /importBI
        tmdl_files: dict[str, str] = {}
        try:
            tmdl_resp = httpx.post(
                f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/semanticModels/{model_id}/getDefinition?format=TMDL",
                headers=headers,
                timeout=30.0,
            )
            tmdl_payload = self._poll_lro(tmdl_resp, headers)
            for part in ((tmdl_payload.get("definition") or {}).get("parts")) or []:
                ppath = str(part.get("path") or "")
                if ppath.endswith(".tmdl"):
                    tmdl_files[ppath] = base64.b64decode(part["payload"]).decode("utf-8")
        except Exception:
            if tmsl_bim:
                tmdl_files["model.bim.json"] = json.dumps(tmsl_bim, indent=2)

        m_expressions: dict[str, str] = {}
        for tbl in tmsl_bim.get("model", {}).get("tables", []):
            for part in tbl.get("partitions", []):
                expr = part.get("source", {}).get("expression")
                if expr:
                    m_expressions[tbl["name"]] = "\n".join(expr) if isinstance(expr, list) else str(expr)

        return ModelBundle(
            model_id=model_id,
            name=model_name or tmsl_bim.get("name") or model_id,
            tmsl_bim=tmsl_bim,
            tmdl_files=tmdl_files,
            m_expressions=m_expressions,
            last_refresh_utc=self.fetch_last_refresh(workspace_id, model_id),
        )

    def fetch_report_layout(self, workspace_id: str, report_id: str, report_name: str, model_id: str) -> LayoutBundle:
        """Tries Fabric getDefinition first, then falls back to Power BI ExportReport?downloadType=LiveConnect."""
        token = self._get_token(FABRIC_SCOPE)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            resp = httpx.post(
                f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/reports/{report_id}/getDefinition",
                headers=headers,
                timeout=30.0,
            )
            payload = self._poll_lro(resp, headers)
            parts = ((payload.get("definition") or {}).get("parts")) or []
            report_json: dict[str, Any] | None = None
            pbir_parts: dict[str, Any] = {}
            static_res: dict[str, bytes] = {}
            for p in parts:
                ppath = str(p.get("path") or "")
                raw_bytes = base64.b64decode(p["payload"])
                if ppath == "report.json":
                    report_json = json.loads(raw_bytes.decode("utf-8"))
                elif ppath.startswith("definition/") and ppath.endswith(".json"):
                    pbir_parts[ppath] = json.loads(raw_bytes.decode("utf-8"))
                elif ppath.startswith("StaticResources/"):
                    static_res[f"Report/{ppath}"] = raw_bytes
            if report_json is not None:
                return LayoutBundle(
                    report_id=report_id,
                    name=report_name,
                    model_id=model_id,
                    layout_format=LayoutFormat.PBIR_LEGACY.value,
                    report_json=report_json,
                    static_resources=static_res,
                )
            if pbir_parts:
                return LayoutBundle(
                    report_id=report_id,
                    name=report_name,
                    model_id=model_id,
                    layout_format=LayoutFormat.PBIR_ENHANCED.value,
                    report_json=pbir_to_legacy_report_json(pbir_parts),
                    pbir_parts=pbir_parts,
                    static_resources=static_res,
                )
        except Exception:
            pass

        # Fallback: Read-Only Power BI ExportReport?downloadType=LiveConnect
        pbi_token = self._get_token(PBI_SCOPE)
        exp = httpx.get(
            f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports/{report_id}/Export?downloadType=LiveConnect",
            headers={"Authorization": f"Bearer {pbi_token}"},
            timeout=60.0,
        )
        if exp.status_code == 200:
            static_res = {}
            report_json = None
            with zipfile.ZipFile(BytesIO(exp.content), "r") as zf:
                for member in zf.namelist():
                    if member == "Report/Layout":
                        raw = zf.read(member)
                        try:
                            txt = raw.decode("utf-16-le")
                        except UnicodeDecodeError:
                            txt = raw.decode("utf-8", errors="ignore")
                        report_json = json.loads(txt.lstrip("\ufeff").replace("\x00", ""))
                    elif member.startswith("Report/StaticResources/"):
                        static_res[member] = zf.read(member)
            if report_json:
                return LayoutBundle(
                    report_id=report_id,
                    name=report_name,
                    model_id=model_id,
                    layout_format=LayoutFormat.PBIR_LEGACY.value,
                    report_json=report_json,
                    static_resources=static_res,
                )

        return LayoutBundle(
            report_id=report_id,
            name=report_name,
            model_id=model_id,
            layout_format=LayoutFormat.UNSUPPORTED.value,
        )

    def fetch_last_refresh(self, workspace_id: str, dataset_id: str) -> str | None:
        try:
            pbi_token = self._get_token(PBI_SCOPE)
            r = httpx.get(
                f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/datasets/{dataset_id}/refreshes?$top=1",
                headers={"Authorization": f"Bearer {pbi_token}"},
                timeout=15.0,
            )
            if r.status_code == 200:
                vals = r.json().get("value") or []
                if vals:
                    return str(vals[0].get("endTime") or vals[0].get("startTime") or "") or None
        except Exception:
            pass
        return None

    def execute_dax(self, workspace_id: str, dataset_id: str, dax_query: str) -> list[dict[str, Any]]:
        pbi_token = self._get_token(PBI_SCOPE)
        for attempt in range(DAX_MAX_ATTEMPTS):
            _DAX_THROTTLE.wait()
            r = httpx.post(
                f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/datasets/{dataset_id}/executeQueries",
                headers={"Authorization": f"Bearer {pbi_token}", "Content-Type": "application/json"},
                json={"queries": [{"query": dax_query}], "serializerSettings": {"includeNulls": True}},
                timeout=30.0,
            )
            if r.status_code != 429 or attempt == DAX_MAX_ATTEMPTS - 1:
                break
            time.sleep(min(float(r.headers.get("Retry-After") or 2 ** (attempt + 1)), 60.0))
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            return []
        tables = results[0].get("tables") or []
        return tables[0].get("rows", []) if tables else []

    def export_report_pdf(
        self,
        workspace_id: str,
        report_id: str,
        timeout_s: float = 75.0,
        page_names: list[str] | None = None,
    ) -> tuple[bytes | None, str]:
        return self._export_report_file(workspace_id, report_id, "PDF", timeout_s, page_names=page_names)

    def export_report_screenshots(
        self,
        workspace_id: str,
        report_id: str,
        timeout_s: float = 75.0,
        page_names: list[str] | None = None,
    ) -> tuple[list[bytes], str]:
        """One PNG per report page. Power BI returns a single .png for one page and a .zip of them for several."""
        content, status = self._export_report_file(workspace_id, report_id, "PNG", timeout_s, page_names=page_names)
        if not content:
            return [], status
        if not content.startswith(b"PK"):
            return [content], "Exported 1 page screenshot"
        try:
            order_map = {n: i for i, n in enumerate(page_names or [])}
            with zipfile.ZipFile(BytesIO(content), "r") as zf:
                png_names = [n for n in zf.namelist() if n.lower().endswith(".png")]
                png_names.sort(key=lambda n: (0, order_map[Path(n).stem]) if Path(n).stem in order_map else (1, n))
                pages = [zf.read(n) for n in png_names]
        except zipfile.BadZipFile:
            return [], "PNG export returned an unreadable archive."
        return pages, f"Exported {len(pages)} page screenshot(s)"

    def _export_report_file(
        self,
        workspace_id: str,
        report_id: str,
        export_format: str,
        timeout_s: float,
        page_names: list[str] | None = None,
    ) -> tuple[bytes | None, str]:
        """
        Exports a rendered visual reference of a Power BI report via the Power BI REST ExportTo API.
        Works automatically on Fabric F-SKU / Premium P-SKU / Embedded A-SKU capacities; degrades
        gracefully with a clear explanation on Pro/Personal shared capacities. PNG also needs the
        "Export reports as image files" tenant setting, which is off by default.
        """
        try:
            pbi_token = self._get_token(PBI_SCOPE)
        except Exception as exc:
            return None, f"{export_format} export skipped (Power BI token unavailable): {exc}"

        headers = {"Authorization": f"Bearer {pbi_token}", "Content-Type": "application/json"}
        base_url = f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports/{report_id}"
        clean_pages = [p for p in (page_names or []) if p]
        payload: dict[str, Any] = {"format": export_format}
        if clean_pages:
            payload["powerBIReportConfiguration"] = {"pages": [{"pageName": p} for p in clean_pages]}
        resp: httpx.Response | None = None
        for attempt in range(4):
            try:
                resp = httpx.post(f"{base_url}/ExportTo", headers=headers, json=payload, timeout=30.0)
                # Personal workspace ("My workspace") requires /myorg/reports/{id}/ExportTo without /groups/{ws_id}
                if resp.status_code == 401 and "GroupNotAccessible" in resp.text:
                    base_url = f"https://api.powerbi.com/v1.0/myorg/reports/{report_id}"
                    resp = httpx.post(f"{base_url}/ExportTo", headers=headers, json=payload, timeout=30.0)
                # Fall back to default visible-pages export if a report rejects explicit pageNames
                if resp.status_code == 400 and "powerBIReportConfiguration" in payload:
                    payload = {"format": export_format}
                    resp = httpx.post(f"{base_url}/ExportTo", headers=headers, json=payload, timeout=30.0)
                if resp.status_code == 429 and attempt < 3:
                    retry_after = float(resp.headers.get("Retry-After") or (2 ** (attempt + 1)))
                    time.sleep(min(retry_after, 15.0))
                    continue
                break
            except Exception as exc:
                if attempt == 3:
                    return None, f"{export_format} export request failed: {exc}"
                time.sleep(1.5 * (attempt + 1))

        if resp is None:
            return None, f"{export_format} export request returned no response."

        if resp.status_code not in (200, 202):
            txt = resp.text or ""
            if "not on dedicated capacity" in txt.lower() or "FeatureNotAvailableError" in txt:
                return (
                    None,
                    "Workspace is on Pro/shared capacity (Microsoft requires Fabric F-SKU / Premium capacity for automated ExportTo PDF). Visual & color spec extracted from .pbit automatically; you can also attach a manual PDF.",
                )
            return None, f"{export_format} export skipped (HTTP {resp.status_code}): {txt[:180]}"

        export_id = str((resp.json() or {}).get("id") or "")
        if not export_id:
            return None, f"{export_format} export returned no job id."

        poll_url = f"{base_url}/exports/{export_id}"
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            time.sleep(2.0)
            try:
                pr = httpx.get(poll_url, headers={"Authorization": f"Bearer {pbi_token}"}, timeout=20.0)
                if pr.status_code != 200:
                    continue
                pdata = pr.json() or {}
                status = str(pdata.get("status") or "")
                if status == "Succeeded":
                    fr = httpx.get(f"{poll_url}/file", headers={"Authorization": f"Bearer {pbi_token}"}, timeout=60.0)
                    if fr.status_code == 200 and fr.content:
                        return fr.content, f"Exported rendered {export_format} ({len(fr.content) / 1024:.1f} KB)"
                    return None, f"{export_format} download failed (HTTP {fr.status_code})."
                if status in ("Failed", "Cancelled"):
                    err_detail = (pdata.get("error") or {}).get("message") or status
                    return None, f"{export_format} export {status.lower()}: {err_detail}"
            except Exception as exc:
                return None, f"{export_format} export polling error: {exc}"

        return None, f"{export_format} export timed out after {int(timeout_s)}s."

    @staticmethod
    def _capacity_sku(capacity_id: str, fabric_token: str) -> str:
        try:
            r = httpx.get(
                "https://api.fabric.microsoft.com/v1/capacities",
                headers={"Authorization": f"Bearer {fabric_token}"},
                timeout=15.0,
            )
            if r.status_code != 200:
                return ""
            match = next((c for c in (r.json().get("value") or []) if str(c.get("id") or "").lower() == capacity_id.lower()), None)
            return str((match or {}).get("sku") or "")
        except Exception:
            return ""

    def count_report_pages(self, workspace_id: str, report_id: str) -> int | None:
        try:
            headers = {"Authorization": f"Bearer {self._get_token(PBI_SCOPE)}"}
            r = httpx.get(
                f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports/{report_id}/pages",
                headers=headers,
                timeout=20.0,
            )
            if r.status_code == 401 and "GroupNotAccessible" in (r.text or ""):
                r = httpx.get(f"https://api.powerbi.com/v1.0/myorg/reports/{report_id}/pages", headers=headers, timeout=20.0)
            if r.status_code != 200:
                return None
            return len(r.json().get("value") or [])
        except Exception:
            return None

    def fetch_report_view_events(self, days: int, today: date) -> list[dict[str, Any]] | None:
        """ViewReport activity for the last `days` days from the admin activity log; None when the caller may not read it."""
        try:
            headers = {"Authorization": f"Bearer {self._get_token(PBI_SCOPE)}"}
        except Exception:
            return None
        events: list[dict[str, Any]] = []
        for offset in range(days):
            day = (today - timedelta(days=offset)).isoformat()
            url: str | None = (
                "https://api.powerbi.com/v1.0/myorg/admin/activityevents"
                f"?startDateTime='{day}T00:00:00Z'&endDateTime='{day}T23:59:59Z'&$filter=Activity eq 'ViewReport'"
            )
            while url:
                try:
                    resp = httpx.get(url, headers=headers, timeout=30.0)
                except Exception:
                    return None
                if resp.status_code == 429:
                    time.sleep(min(float(resp.headers.get("Retry-After") or 5), 60.0))
                    continue
                if resp.status_code != 200:
                    return None
                body = resp.json() or {}
                events.extend(body.get("activityEventEntities") or [])
                url = body.get("continuationUri") if not body.get("lastResultSet") else None
        return events

    def list_sensitivity_labels(self, workspace_id: str, timeout_s: float = 40.0) -> dict[str, str] | None:
        """Maps report id to sensitivity label id through the admin metadata scan; None when the caller may not scan."""
        try:
            headers = {"Authorization": f"Bearer {self._get_token(PBI_SCOPE)}", "Content-Type": "application/json"}
            admin = "https://api.powerbi.com/v1.0/myorg/admin/workspaces"
            started = httpx.post(f"{admin}/getInfo", headers=headers, json={"workspaces": [workspace_id]}, timeout=20.0)
            if started.status_code not in (200, 202):
                return None
            scan_id = str((started.json() or {}).get("id") or "")
            if not scan_id:
                return None
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                status = httpx.get(f"{admin}/scanStatus/{scan_id}", headers=headers, timeout=20.0)
                if status.status_code != 200:
                    return None
                state = str((status.json() or {}).get("status") or "")
                if state == "Succeeded":
                    result = httpx.get(f"{admin}/scanResult/{scan_id}", headers=headers, timeout=30.0)
                    if result.status_code != 200:
                        return None
                    return {
                        str(rep.get("id")): str((rep.get("sensitivityLabel") or {}).get("labelId") or "")
                        for ws in (result.json().get("workspaces") or [])
                        for rep in (ws.get("reports") or [])
                        if rep.get("id")
                    }
                if state in ("Failed", "Cancelled"):
                    return None
                time.sleep(2.0)
            return None
        except Exception:
            return None

    def check_workspace_capacity(self, workspace_id: str) -> dict[str, Any]:
        """Checks whether a Fabric/Power BI workspace is on dedicated capacity (supports automated PDF export)."""
        try:
            token = self._get_token(FABRIC_SCOPE)
            r = httpx.get(
                f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=15.0,
            )
            if r.status_code == 200:
                ws = r.json() or {}
                cap_id = str(ws.get("capacityId") or "")
                ws_type = str(ws.get("type") or "Workspace")
                capacity_sku = self._capacity_sku(cap_id, token) if cap_id else ""
                premium_per_user = capacity_sku.upper().startswith("PP")
                dedicated = bool(cap_id) and ws_type.lower() != "personal" and not premium_per_user
                return {
                    "dedicated_capacity": dedicated,
                    "capacity_id": cap_id,
                    "capacity_sku": capacity_sku,
                    "premium_per_user": premium_per_user,
                    "workspace_type": ws_type,
                    "auto_pdf_supported": dedicated,
                    "message": (
                        "Fabric Dedicated Capacity detected — automated PDF visual export enabled."
                        if dedicated
                        else "Premium Per User workspace detected — Power BI does not support automated export there (manual attach available in Step 5)."
                        if premium_per_user
                        else "Pro / Personal workspace detected — visual & color spec auto-extracted from .pbit (manual PDF attach available in Step 5)."
                    ),
                }
        except Exception as exc:
            return {
                "dedicated_capacity": False,
                "capacity_id": "",
                "workspace_type": "Unknown",
                "auto_pdf_supported": False,
                "message": f"Could not verify workspace capacity ({exc}) — manual PDF attach available in Step 5.",
            }
        return {
            "dedicated_capacity": False,
            "capacity_id": "",
            "workspace_type": "Workspace",
            "auto_pdf_supported": False,
            "message": "Pro / Shared workspace — manual PDF attach available in Step 5.",
        }


class LocalFabricGitClient:
    """Real read-only Fabric Git Mirror scanner reading PBIP (.SemanticModel / .Report) folders from disk."""

    def __init__(self, local_repo_path: str) -> None:
        self.root = Path(local_repo_path)

    def list_workspaces(self) -> list[dict[str, Any]]:
        if not self.root.exists():
            raise FileNotFoundError(f"Fabric Git mirror path not found: {self.root}")
        # If root itself contains .SemanticModel / .Report directly, treat root as one workspace
        direct = list(self.root.glob("*.SemanticModel")) + list(self.root.glob("*.Report"))
        if direct:
            return [{"workspace_id": self.root.name, "name": self.root.name, "capacity_type": "Git Mirror"}]
        return [
            {"workspace_id": d.name, "name": d.name, "capacity_type": "Git Mirror"}
            for d in sorted(self.root.iterdir())
            if d.is_dir() and not d.name.startswith(".")
        ]

    def _ws_dir(self, workspace_id: str) -> Path:
        candidate = self.root / workspace_id
        return candidate if candidate.exists() else self.root

    def list_semantic_models(self, workspace_id: str) -> list[dict[str, Any]]:
        ws_dir = self._ws_dir(workspace_id)
        return [
            {"model_id": d.stem, "name": d.stem, "description": str(d)}
            for d in sorted(ws_dir.glob("*.SemanticModel"))
            if d.is_dir()
        ]

    def list_reports(self, workspace_id: str) -> list[dict[str, Any]]:
        ws_dir = self._ws_dir(workspace_id)
        models = self.list_semantic_models(workspace_id)
        default_model = models[0]["model_id"] if models else ""
        out = []
        for d in sorted(ws_dir.glob("*.Report")):
            if not d.is_dir():
                continue
            model_id = default_model
            pbir = d / "definition.pbir"
            if pbir.exists():
                try:
                    meta = json.loads(pbir.read_text(encoding="utf-8"))
                    by_path = str(((meta.get("datasetReference") or {}).get("byPath") or {}).get("path") or "")
                    if by_path:
                        model_id = Path(by_path).stem
                except Exception:
                    pass
            out.append({"report_id": d.stem, "name": d.stem, "model_id": model_id, "report_type": "PowerBIReport"})
        return out

    def export_report_pdf(
        self, workspace_id: str, report_id: str, timeout_s: float = 10.0, page_names: list[str] | None = None
    ) -> tuple[bytes | None, str]:
        ws_dir = self._ws_dir(workspace_id)
        for cand in [ws_dir / f"{report_id}.pdf", ws_dir / f"{report_id}.Report" / f"{report_id}.pdf"]:
            if cand.exists():
                data = cand.read_bytes()
                return data, f"Loaded sibling PDF from Git mirror ({len(data) / 1024:.1f} KB)"
        return None, "Local Git mirror has no sibling PDF (visual & color spec extracted from .pbit automatically)."

    def export_report_screenshots(
        self, workspace_id: str, report_id: str, timeout_s: float = 10.0, page_names: list[str] | None = None
    ) -> tuple[list[bytes], str]:
        ws_dir = self._ws_dir(workspace_id)
        found = sorted({*ws_dir.glob(f"{report_id}*.png"), *(ws_dir / f"{report_id}.Report").glob("*.png")})
        if not found:
            return [], "Local Git mirror has no sibling page screenshots."
        return [f.read_bytes() for f in found], f"Loaded {len(found)} sibling page screenshot(s) from Git mirror"

    def count_report_pages(self, workspace_id: str, report_id: str) -> int | None:
        report_dir = self._ws_dir(workspace_id) / f"{report_id}.Report"
        legacy = report_dir / "report.json"
        try:
            if legacy.exists():
                return len(json.loads(legacy.read_text(encoding="utf-8")).get("sections") or [])
            pages = list((report_dir / "definition" / "pages").glob("*/page.json"))
            return len(pages) if pages else None
        except Exception:
            return None

    def list_sensitivity_labels(self, workspace_id: str) -> dict[str, str] | None:
        return None

    def check_workspace_capacity(self, workspace_id: str) -> dict[str, Any]:
        return {
            "dedicated_capacity": False,
            "capacity_id": "",
            "workspace_type": "Git Mirror",
            "auto_pdf_supported": False,
            "message": "Local Fabric Git Mirror — loads sibling .pdf files if present, or attach manually in Step 5.",
        }


"""Live Databricks REST Client: Unity Catalog discovery (REST + SQL fallback), UC Volume upload, Lakeview & SQL Warehouse."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx


def _quote_id(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


class LiveDatabricksClient:
    """Real Databricks workspace client powered by Fernet Vault credentials."""

    def __init__(self, config: dict[str, Any], secrets: dict[str, str]) -> None:
        self.config = config
        self.secrets = secrets
        self.host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
        if not self.host:
            raise ValueError("Databricks Workspace Host is required in the saved account.")

    def _get_token(self) -> str:
        if self.secrets.get("access_token"):
            return self.secrets["access_token"].strip()
        client_id = str(self.config.get("client_id") or "").strip()
        client_secret = str(self.secrets.get("client_secret") or "").strip()
        if client_id and client_secret:
            resp = httpx.post(
                f"https://{self.host}/oidc/v1/token",
                auth=(client_id, client_secret),
                data={"grant_type": "client_credentials", "scope": "all-apis"},
                timeout=20.0,
            )
            resp.raise_for_status()
            return str(resp.json()["access_token"])
        raise PermissionError("Databricks account requires a Personal Access Token (dapi...) or OAuth M2M Client ID + Secret.")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._get_token()}"}

    def _resolve_warehouse_http_path(self) -> str:
        hp = str(self.config.get("http_path") or "").strip()
        if hp:
            return hp
        warehouses = self.list_sql_warehouses()
        if warehouses:
            return warehouses[0]["value"]
        raise RuntimeError("No SQL Warehouse configured or accessible for SQL statement fallback.")

    def get_current_user(self) -> str:
        resp = httpx.get(f"https://{self.host}/api/2.0/preview/scim/v2/Me", headers=self._headers(), timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("userName") or data.get("displayName") or "databricks_user")

    def list_sql_warehouses(self) -> list[dict[str, str]]:
        resp = httpx.get(f"https://{self.host}/api/2.0/sql/warehouses", headers=self._headers(), timeout=20.0)
        resp.raise_for_status()
        out = []
        for w in resp.json().get("warehouses") or []:
            wid = str(w.get("id") or "")
            if wid:
                hp = str(w.get("odbc_params", {}).get("path") or f"/sql/1.0/warehouses/{wid}")
                out.append({"value": hp, "label": f"{w.get('name', wid)} ({w.get('state', 'SQL')})"})
        return out

    def execute_sql(self, warehouse_http_path: str, statement: str, catalog: str = "", schema: str = "") -> list[dict[str, Any]]:
        warehouse_id = warehouse_http_path.rstrip("/").split("/")[-1]
        payload: dict[str, Any] = {
            "warehouse_id": warehouse_id,
            "statement": statement,
            "wait_timeout": "25s",
            "disposition": "INLINE",
            "format": "JSON_ARRAY",
        }
        if catalog:
            payload["catalog"] = catalog
        if schema:
            payload["schema"] = schema
        resp = httpx.post(
            f"https://{self.host}/api/2.0/sql/statements",
            headers={**self._headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=45.0,
        )
        resp.raise_for_status()
        data = resp.json()
        state = str((data.get("status") or {}).get("state") or "")
        if state == "FAILED":
            err = ((data.get("status") or {}).get("error") or {}).get("message") or "SQL statement failed"
            raise RuntimeError(err)
        cols = [c["name"] for c in ((data.get("manifest") or {}).get("schema") or {}).get("columns") or []]
        rows = (data.get("result") or {}).get("data_array") or []
        return [dict(zip(cols, row)) for row in rows]

    def list_catalogs(self) -> list[dict[str, str]]:
        resp = httpx.get(f"https://{self.host}/api/2.1/unity-catalog/catalogs", headers=self._headers(), timeout=20.0)
        if resp.status_code == 200:
            return [
                {"value": c["name"], "label": c["name"]}
                for c in (resp.json().get("catalogs") or [])
                if c.get("name") and c["name"] not in {"system", "__databricks_internal"}
            ]
        if resp.status_code == 403:
            # Scoped SQL token fallback: query via SQL Warehouse
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, "SHOW CATALOGS")
            out = []
            for row in rows:
                cname = str(row.get("catalog") or next(iter(row.values()), "") or "")
                if cname and cname not in {"system", "__databricks_internal"}:
                    out.append({"value": cname, "label": cname})
            return out
        resp.raise_for_status()
        return []

    def list_schemas(self, catalog: str) -> list[dict[str, str]]:
        resp = httpx.get(
            f"https://{self.host}/api/2.1/unity-catalog/schemas",
            params={"catalog_name": catalog},
            headers=self._headers(),
            timeout=20.0,
        )
        if resp.status_code == 200:
            return [
                {"value": s["name"], "label": s["name"]}
                for s in (resp.json().get("schemas") or [])
                if s.get("name") and s["name"] != "information_schema"
            ]
        if resp.status_code == 403:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"SHOW SCHEMAS IN {_quote_id(catalog)}")
            out = []
            for row in rows:
                sname = str(row.get("databaseName") or row.get("namespace") or next(iter(row.values()), "") or "")
                if sname and sname != "information_schema":
                    out.append({"value": sname, "label": sname})
            return out
        resp.raise_for_status()
        return []

    def list_volumes(self, catalog: str, schema: str) -> list[dict[str, str]]:
        resp = httpx.get(
            f"https://{self.host}/api/2.1/unity-catalog/volumes",
            params={"catalog_name": catalog, "schema_name": schema},
            headers=self._headers(),
            timeout=20.0,
        )
        if resp.status_code == 200:
            return [
                {
                    "value": f"/Volumes/{catalog}/{schema}/{v['name']}",
                    "label": f"/Volumes/{catalog}/{schema}/{v['name']}",
                }
                for v in (resp.json().get("volumes") or [])
                if v.get("name")
            ]
        if resp.status_code == 403:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"SHOW VOLUMES IN {_quote_id(catalog)}.{_quote_id(schema)}")
            out = []
            for row in rows:
                vname = str(row.get("volume_name") or row.get("name") or "")
                if vname:
                    full = f"/Volumes/{catalog}/{schema}/{vname}"
                    out.append({"value": full, "label": full})
            return out
        resp.raise_for_status()
        return []

    def list_tables(self, catalog: str, schema: str) -> list[dict[str, Any]]:
        resp = httpx.get(
            f"https://{self.host}/api/2.1/unity-catalog/tables",
            params={"catalog_name": catalog, "schema_name": schema},
            headers=self._headers(),
            timeout=25.0,
        )
        if resp.status_code == 200:
            return resp.json().get("tables") or []
        if resp.status_code == 403:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"SHOW TABLES IN {_quote_id(catalog)}.{_quote_id(schema)}")
            return [{"name": str(r.get("tableName") or r.get("table_name") or "")} for r in rows if r.get("tableName") or r.get("table_name")]
        resp.raise_for_status()
        return []

    def ensure_volume(self, uc_volume_root: str) -> tuple[bool, str]:
        """Ensures /Volumes/<catalog>/<schema>/<volume> exists via SQL Warehouse."""
        parts = [p for p in uc_volume_root.strip().split("/") if p]
        if len(parts) < 4 or parts[0].lower() != "volumes":
            return False, f"Invalid UC Volume path: {uc_volume_root}"
        cat, sch, vol = parts[1], parts[2], parts[3]
        try:
            hp = self._resolve_warehouse_http_path()
            self.execute_sql(hp, f"CREATE VOLUME IF NOT EXISTS {_quote_id(cat)}.{_quote_id(sch)}.{_quote_id(vol)}")
            return True, f"Volume {cat}.{sch}.{vol} verified."
        except Exception as exc:
            return False, f"Could not auto-create volume {cat}.{sch}.{vol}: {exc}"

    def upload_file_to_volume(self, local_file: Path, uc_volume_file_path: str) -> tuple[bool, str]:
        """Uploads a real .tmdl.zip / .pbit / handoff.json file to Databricks UC Volume via Files API."""
        clean_path = "/" + uc_volume_file_path.lstrip("/")
        url = f"https://{self.host}/api/2.0/fs/files{clean_path}"
        headers = {**self._headers(), "Content-Type": "application/octet-stream"}
        try:
            resp = httpx.put(
                url,
                params={"overwrite": "true"},
                headers=headers,
                content=local_file.read_bytes(),
                timeout=120.0,
            )
            if resp.status_code in (200, 201, 204):
                return True, clean_path
            try:
                msg = str(resp.json().get("message") or resp.text[:220])
            except Exception:
                msg = resp.text[:220]
            return False, f"HTTP {resp.status_code}: {msg}"
        except Exception as exc:
            return False, str(exc)

    def list_lakeview_dashboards(self) -> list[dict[str, Any]]:
        resp = httpx.get(f"https://{self.host}/api/2.0/lakeview/dashboards", headers=self._headers(), timeout=20.0)
        if resp.status_code != 200:
            return []
        return resp.json().get("dashboards") or []

    def get_lakeview_dashboard(self, dashboard_id: str) -> dict[str, Any] | None:
        resp = httpx.get(
            f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}",
            headers=self._headers(),
            timeout=20.0,
        )
        if resp.status_code != 200:
            return None
        return resp.json()

    def deploy_lakeview_dashboard(
        self,
        display_name: str,
        serialized_dashboard: str,
        warehouse_http_path: str = "",
        parent_path: str = "",
    ) -> dict[str, Any]:
        """Creates and publishes a live Databricks AI/BI Dashboard via Lakeview REST API."""
        hp = warehouse_http_path or self._resolve_warehouse_http_path()
        warehouse_id = hp.rstrip("/").split("/")[-1]
        payload: dict[str, Any] = {
            "display_name": display_name,
            "serialized_dashboard": serialized_dashboard,
            "warehouse_id": warehouse_id,
        }
        if parent_path:
            payload["parent_path"] = parent_path
        resp = httpx.post(
            f"https://{self.host}/api/2.0/lakeview/dashboards",
            headers={**self._headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=30.0,
        )
        if resp.status_code not in (200, 201):
            try:
                msg = str(resp.json().get("message") or resp.text[:240])
            except Exception:
                msg = resp.text[:240]
            raise PermissionError(f"Lakeview deploy failed (HTTP {resp.status_code}): {msg}")
        created = resp.json()
        dash_id = str(created.get("dashboard_id") or "")
        # Best-effort publish so users can open the published view immediately
        if dash_id:
            try:
                httpx.post(
                    f"https://{self.host}/api/2.0/lakeview/dashboards/{dash_id}/published",
                    headers={**self._headers(), "Content-Type": "application/json"},
                    json={"embed_credentials": True, "warehouse_id": warehouse_id},
                    timeout=20.0,
                )
            except Exception:
                pass
        return {
            "dashboard_id": dash_id,
            "display_name": created.get("display_name") or display_name,
            "url": f"https://{self.host}/dashboardsv3/{dash_id}" if dash_id else f"https://{self.host}/sql/dashboardsv3",
        }

    def list_table_columns(self, catalog: str, schema: str, table: str) -> list[tuple[str, str]]:
        """Returns [(col_name, simple_type), ...] for a Unity Catalog table via SQL DESCRIBE."""
        try:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"DESCRIBE TABLE {_quote_id(catalog)}.{_quote_id(schema)}.{_quote_id(table)}")
            out: list[tuple[str, str]] = []
            for r in rows:
                cname = str(r.get("col_name") or "").strip()
                dtype = str(r.get("data_type") or "string").lower()
                if not cname or cname.startswith("#"):
                    break
                simple = "double" if any(k in dtype for k in ("double", "float", "decimal")) else "integer" if "int" in dtype else "string"
                out.append((cname, simple))
            return out
        except Exception:
            return []

    def show_create_object(self, fqn: str) -> str | None:
        try:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"SHOW CREATE TABLE {fqn}")
            if rows:
                return str(next(iter(rows[0].values())))
        except Exception:
            pass
        return None

    def trash_lakeview_dashboard(self, dashboard_id: str) -> tuple[bool, str]:
        """Moves a Databricks AI/BI Dashboard to Trash (recoverable for 30 days)."""
        resp = httpx.delete(
            f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}",
            headers=self._headers(),
            timeout=20.0,
        )
        if resp.status_code in (200, 204, 404):
            return True, f"Dashboard `{dashboard_id}` moved to Databricks Trash."
        try:
            msg = str(resp.json().get("message") or resp.text[:200])
        except Exception:
            msg = resp.text[:200]
        return False, f"HTTP {resp.status_code}: {msg}"

    def restore_lakeview_dashboard(
        self,
        dashboard_id: str,
        previous_serialized_dashboard: str,
        warehouse_http_path: str = "",
    ) -> tuple[bool, str]:
        """Restores a Databricks AI/BI Dashboard to its exact pre-deploy snapshot JSON."""
        resp = httpx.patch(
            f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"serialized_dashboard": previous_serialized_dashboard},
            timeout=30.0,
        )
        if resp.status_code not in (200, 201):
            try:
                msg = str(resp.json().get("message") or resp.text[:200])
            except Exception:
                msg = resp.text[:200]
            return False, f"HTTP {resp.status_code}: {msg}"
        try:
            hp = warehouse_http_path or self._resolve_warehouse_http_path()
            wh_id = hp.rstrip("/").split("/")[-1]
            httpx.post(
                f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}/published",
                headers={**self._headers(), "Content-Type": "application/json"},
                json={"embed_credentials": True, "warehouse_id": wh_id},
                timeout=20.0,
            )
        except Exception:
            pass
        return True, f"Restored dashboard `{dashboard_id}` to pre-deploy snapshot."

    def drop_view(self, fqn: str) -> tuple[bool, str]:
        try:
            hp = self._resolve_warehouse_http_path()
            self.execute_sql(hp, f"DROP VIEW IF EXISTS {fqn}")
            return True, f"Dropped view `{fqn}`."
        except Exception as exc:
            return False, str(exc)

    def restore_view_ddl(self, ddl_sql: str) -> tuple[bool, str]:
        try:
            hp = self._resolve_warehouse_http_path()
            self.execute_sql(hp, ddl_sql)
            return True, "Restored previous Metric View DDL in Unity Catalog."
        except Exception as exc:
            return False, str(exc)

    def volume_explorer_url(self, volume_path: str) -> str:
        """Builds a direct Databricks Catalog Explorer URL for a Unity Catalog Volume path."""
        parts = [p for p in volume_path.strip().split("/") if p]
        if len(parts) >= 4 and parts[0].lower() == "volumes":
            cat, sch, vol = parts[1], parts[2], parts[3]
            return f"https://{self.host}/explore/data/volumes/{cat}/{sch}/{vol}"
        return f"https://{self.host}/explore/data"

    def check_readiness(
        self,
        catalog: str,
        schema: str,
        staging_volume_path: str,
        warehouse_http_path: str = "",
    ) -> dict[str, Any]:
        """Early pre-flight check for schema SELECT permissions and UC Volume `files` write scope."""
        schema_ok = False
        schema_msg = "Target catalog/schema not configured yet."
        table_count = 0
        if catalog and schema:
            try:
                tbls = self.list_tables(catalog, schema)
                table_count = len(tbls)
                if tbls:
                    hp = warehouse_http_path or self._resolve_warehouse_http_path()
                    first_t = str(tbls[0].get("name") or "")
                    if first_t:
                        self.execute_sql(hp, f"DESCRIBE TABLE {_quote_id(catalog)}.{_quote_id(schema)}.{_quote_id(first_t)}")
                schema_ok = True
                schema_msg = f"Verified access to `{catalog}.{schema}` ({table_count} table(s))."
            except Exception as exc:
                err_s = str(exc)
                if "PERMISSION_DENIED" in err_s:
                    schema_msg = f"Missing SELECT/USE SCHEMA on `{catalog}.{schema}` — run GRANT USE SCHEMA, SELECT."
                else:
                    schema_msg = f"Schema check warning: {err_s[:160]}"

        vol_ok = False
        vol_msg = "Staging UC Volume path not set."
        vol_path = staging_volume_path.strip()
        if vol_path.startswith("/Volumes/"):
            ensured_ok, ensured_msg = self.ensure_volume(vol_path)
            probe_target = f"{vol_path.rstrip('/')}/_factory_probe.txt"
            try:
                put_r = httpx.put(
                    f"https://{self.host}/api/2.0/fs/files{probe_target}",
                    params={"overwrite": "true"},
                    headers={**self._headers(), "Content-Type": "application/octet-stream"},
                    content=b"ok",
                    timeout=15.0,
                )
                if put_r.status_code in (200, 201, 204):
                    vol_ok = True
                    vol_msg = f"UC Volume `{vol_path}` write-ready ✓"
                    try:
                        httpx.delete(
                            f"https://{self.host}/api/2.0/fs/files{probe_target}",
                            headers=self._headers(),
                            timeout=10.0,
                        )
                    except Exception:
                        pass
                else:
                    try:
                        em = str(put_r.json().get("message") or put_r.text[:160])
                    except Exception:
                        em = put_r.text[:160]
                    vol_msg = f"UC Volume upload blocked (HTTP {put_r.status_code}): {em}"
            except Exception as exc:
                vol_msg = f"UC Volume probe failed: {exc}" if ensured_ok else ensured_msg

        return {
            "schema_ok": schema_ok,
            "schema_message": schema_msg,
            "table_count": table_count,
            "volume_ok": vol_ok,
            "volume_message": vol_msg,
            "workspace_url": f"https://{self.host}",
            "volume_explorer_url": self.volume_explorer_url(vol_path),
            "dashboards_url": f"https://{self.host}/dashboardsv3",
        }

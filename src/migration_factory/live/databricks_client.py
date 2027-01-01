"""Live Databricks REST Client: Unity Catalog discovery (REST + SQL fallback), UC Volume upload, Lakeview & SQL Warehouse."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from migration_factory.live.http import HttpSession, TokenCache

TYPE_COMPATIBLE = "compatible"
TYPE_INCOMPATIBLE = "incompatible"
TYPE_UNKNOWN = "unknown"

ROWS_PRESENT = "has_rows"
ROWS_EMPTY = "empty"
ROWS_UNKNOWN = "unknown"

_DBX_TYPE_FAMILIES: dict[str, str] = {
    "TINYINT": "integer",
    "BYTE": "integer",
    "SMALLINT": "integer",
    "SHORT": "integer",
    "INT": "integer",
    "INTEGER": "integer",
    "BIGINT": "integer",
    "LONG": "integer",
    "DECIMAL": "decimal",
    "DEC": "decimal",
    "NUMERIC": "decimal",
    "FLOAT": "float",
    "REAL": "float",
    "DOUBLE": "float",
    "STRING": "string",
    "VARCHAR": "string",
    "CHAR": "string",
    "BOOLEAN": "boolean",
    "DATE": "date",
    "TIMESTAMP": "timestamp",
    "TIMESTAMP_NTZ": "timestamp",
    "TIMESTAMP_LTZ": "timestamp",
    "BINARY": "binary",
    "ARRAY": "complex",
    "MAP": "complex",
    "STRUCT": "complex",
    "VARIANT": "complex",
    "OBJECT": "complex",
    "INTERVAL": "interval",
    "VOID": "null",
    "NULL": "null",
}

_PBI_ACCEPTED_FAMILIES: dict[str, frozenset[str]] = {
    "int64": frozenset({"integer", "decimal"}),
    "double": frozenset({"integer", "decimal", "float"}),
    "decimal": frozenset({"integer", "decimal", "float"}),
    "string": frozenset({"string"}),
    "datetime": frozenset({"date", "timestamp"}),
    "boolean": frozenset({"boolean"}),
    "binary": frozenset({"binary"}),
}

_PBI_FIXED_DECIMAL_SCALE = 4


def _quote_id(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _sql_str(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _split_fqn(fqn: str) -> tuple[str, str, str] | None:
    raw = fqn.strip()
    parts = re.findall(r"`((?:[^`]|``)*)`|([^.`]+)", raw)
    names = [quoted.replace("``", "`") if quoted else bare.strip() for quoted, bare in parts]
    if len(names) != 3 or not all(names):
        return None
    return names[0], names[1], names[2]


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def _decimal_scale(databricks_type: str) -> int | None:
    match = re.search(r"\(\s*\d+\s*(?:,\s*(\d+)\s*)?\)", databricks_type)
    if not match:
        return None
    return int(match.group(1) or 0)


def compare_powerbi_type(powerbi_type: str, databricks_type: str) -> tuple[str, str]:
    pbi = (powerbi_type or "").strip().lower()
    dbx = (databricks_type or "").strip()
    base = re.split(r"[(<\s]", dbx.upper(), maxsplit=1)[0] if dbx else ""
    family = _DBX_TYPE_FAMILIES.get(base)
    accepted = _PBI_ACCEPTED_FAMILIES.get(pbi)
    if accepted is None:
        return TYPE_UNKNOWN, f"Power BI type '{powerbi_type}' has no fixed Databricks mapping."
    if family is None:
        return TYPE_UNKNOWN, f"Databricks type '{databricks_type}' is not recognised."
    if family not in accepted:
        if pbi == "string":
            return TYPE_INCOMPATIBLE, f"Power BI treats this column as text but Databricks stores {dbx}; leading zeros are lost and it sorts and filters as numbers, not text."
        if family == "string":
            return TYPE_INCOMPATIBLE, f"Power BI treats this column as {powerbi_type} but Databricks stores text ({dbx}); sums, number formats and numeric sorting will not work until it is cast."
        return TYPE_INCOMPATIBLE, f"Power BI {powerbi_type} and Databricks {dbx} hold different kinds of values ({family}); cast the column to match."
    scale = _decimal_scale(dbx) if family == "decimal" else None
    if pbi == "int64" and family == "decimal" and scale:
        return TYPE_INCOMPATIBLE, f"Power BI int64 would drop the {scale} fractional digit(s) of {dbx}."
    if pbi == "decimal" and family == "decimal" and scale is not None and scale > _PBI_FIXED_DECIMAL_SCALE:
        return TYPE_COMPATIBLE, f"Power BI fixed decimal keeps {_PBI_FIXED_DECIMAL_SCALE} decimal places; {dbx} values will be rounded."
    if pbi == "decimal" and family == "float":
        return TYPE_COMPATIBLE, f"Databricks {dbx} is floating point; Power BI fixed decimal rounds to {_PBI_FIXED_DECIMAL_SCALE} places."
    if pbi == "datetime" and family == "date":
        return TYPE_COMPATIBLE, f"Databricks {dbx} has no time part; Power BI dateTime shows midnight."
    return TYPE_COMPATIBLE, f"Power BI {powerbi_type} matches Databricks {dbx}."


def _epoch_ms_to_iso(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class LiveDatabricksClient:
    """Real Databricks workspace client powered by Fernet Vault credentials."""

    def __init__(self, config: dict[str, Any], secrets: dict[str, str], embed_credentials: bool = False) -> None:
        self.config = config
        self.secrets = secrets
        self.embed_credentials = embed_credentials
        self.host = str(config.get("host") or "").strip().replace("https://", "").rstrip("/")
        if not self.host:
            raise ValueError("Databricks Workspace Host is required in the saved account.")
        self._http = HttpSession()
        self._tokens = TokenCache(skew_s=60.0)

    def _get_token(self) -> str:
        if self.secrets.get("access_token"):
            return self.secrets["access_token"].strip()
        client_id = str(self.config.get("client_id") or "").strip()
        client_secret = str(self.secrets.get("client_secret") or "").strip()
        if client_id and client_secret:
            def _fetch() -> tuple[str, float | int | str | None]:
                resp = self._http.post(
                    f"https://{self.host}/oidc/v1/token",
                    auth=(client_id, client_secret),
                    data={"grant_type": "client_credentials", "scope": "all-apis"},
                    timeout=20.0,
                )
                resp.raise_for_status()
                body = resp.json()
                return str(body["access_token"]), body.get("expires_in", 3600)

            return self._tokens.get_or_fetch(f"m2m:{client_id}", _fetch)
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
        resp = self._http.get(f"https://{self.host}/api/2.0/preview/scim/v2/Me", headers=self._headers(), timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("userName") or data.get("displayName") or "databricks_user")

    def list_sql_warehouses(self) -> list[dict[str, str]]:
        resp = self._http.get(f"https://{self.host}/api/2.0/sql/warehouses", headers=self._headers(), timeout=20.0)
        resp.raise_for_status()
        out = []
        for w in resp.json().get("warehouses") or []:
            wid = str(w.get("id") or "")
            if wid:
                hp = str(w.get("odbc_params", {}).get("path") or f"/sql/1.0/warehouses/{wid}")
                out.append({"value": hp, "label": f"{w.get('name', wid)} ({w.get('state', 'SQL')})"})
        return out

    def execute_sql(
        self,
        warehouse_http_path: str,
        statement: str,
        catalog: str = "",
        schema: str = "",
        max_wait_s: float = 300.0,
    ) -> list[dict[str, Any]]:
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
        resp = self._http.post(
            f"https://{self.host}/api/2.0/sql/statements",
            headers={**self._headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=45.0,
        )
        resp.raise_for_status()
        data = resp.json()
        statement_id = str(data.get("statement_id") or "")
        statement_url = f"https://{self.host}/api/2.0/sql/statements/{statement_id}"
        deadline = time.monotonic() + max_wait_s
        while str((data.get("status") or {}).get("state") or "") in {"PENDING", "RUNNING"}:
            if not statement_id or time.monotonic() >= deadline:
                if statement_id:
                    try:
                        self._http.post(f"{statement_url}/cancel", headers=self._headers(), timeout=10.0)
                    except Exception:
                        pass
                raise TimeoutError(f"SQL statement did not finish within {int(max_wait_s)}s")
            time.sleep(1.5)
            poll = self._http.get(statement_url, headers=self._headers(), timeout=30.0)
            poll.raise_for_status()
            data = poll.json()
        state = str((data.get("status") or {}).get("state") or "")
        if state == "FAILED":
            err = ((data.get("status") or {}).get("error") or {}).get("message") or "SQL statement failed"
            raise RuntimeError(err)
        if state in {"CANCELED", "CLOSED"}:
            raise RuntimeError(f"SQL statement {state.lower()}")
        cols = [c["name"] for c in ((data.get("manifest") or {}).get("schema") or {}).get("columns") or []]
        result = data.get("result") or {}
        rows = list(result.get("data_array") or [])
        next_link = result.get("next_chunk_internal_link")
        while next_link:
            chunk = self._http.get(f"https://{self.host}{next_link}", headers=self._headers(), timeout=45.0)
            chunk.raise_for_status()
            body = chunk.json()
            rows.extend(body.get("data_array") or [])
            next_link = body.get("next_chunk_internal_link")
        return [dict(zip(cols, row)) for row in rows]

    def list_catalogs(self) -> list[dict[str, str]]:
        resp = self._http.get(f"https://{self.host}/api/2.1/unity-catalog/catalogs", headers=self._headers(), timeout=20.0)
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
        resp = self._http.get(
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
        resp = self._http.get(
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

    def list_catalog_volumes(self, catalog: str, preferred_schema: str = "") -> list[dict[str, str]]:
        """Discovers Unity Catalog volumes across ALL schemas in `catalog` (default & preferred_schema first)."""
        from concurrent.futures import ThreadPoolExecutor

        schemas = [s["value"] for s in self.list_schemas(catalog) if s.get("value")]
        if not schemas:
            return []

        def _vols(sch: str) -> tuple[str, list[dict[str, str]]]:
            try:
                return sch, self.list_volumes(catalog, sch)
            except Exception:
                return sch, []

        by_schema: dict[str, list[dict[str, str]]] = {}
        with ThreadPoolExecutor(max_workers=min(6, len(schemas))) as pool:
            for sch, vols in pool.map(_vols, schemas):
                if vols:
                    by_schema[sch] = vols

        ordered_schemas: list[str] = []
        for s in (preferred_schema, "default"):
            if s and s in by_schema and s not in ordered_schemas:
                ordered_schemas.append(s)
        for s in sorted(by_schema.keys()):
            if s not in ordered_schemas:
                ordered_schemas.append(s)

        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for sch in ordered_schemas:
            for v in by_schema[sch]:
                val = v.get("value") or ""
                if val and val not in seen:
                    seen.add(val)
                    out.append(v)
        return out

    def list_tables(self, catalog: str, schema: str) -> list[dict[str, Any]]:
        resp = self._http.get(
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
            resp = self._http.put(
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
        out: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(20):
            params: dict[str, Any] = {"page_size": 100}
            if token:
                params["page_token"] = token
            resp = self._http.get(
                f"https://{self.host}/api/2.0/lakeview/dashboards",
                headers=self._headers(),
                params=params,
                timeout=20.0,
            )
            if resp.status_code != 200:
                break
            body = resp.json() or {}
            out.extend(body.get("dashboards") or [])
            token = body.get("next_page_token")
            if not token:
                break
        return out

    def get_lakeview_dashboard(self, dashboard_id: str) -> dict[str, Any] | None:
        resp = self._http.get(
            f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}",
            headers=self._headers(),
            timeout=20.0,
        )
        if resp.status_code != 200:
            return None
        return resp.json()

    def ensure_workspace_folder(self, folder_path: str) -> None:
        """Best-effort creation of a Databricks Workspace folder before deploying dashboards."""
        clean = str(folder_path or "").strip()
        if not clean or not clean.startswith("/"):
            return
        try:
            self._http.post(
                f"https://{self.host}/api/2.0/workspace/mkdirs",
                headers={**self._headers(), "Content-Type": "application/json"},
                json={"path": clean},
                timeout=15.0,
            )
        except Exception:
            pass

    def set_dashboard_permissions(
        self,
        dashboard_id: str,
        access_control_list: list[dict[str, str]] | None = None,
    ) -> tuple[bool, str]:
        """Applies explicit workspace ACL permissions to a deployed Lakeview dashboard (never defaults to all 'users')."""
        if not access_control_list:
            return True, f"No explicit ACL configured on project; kept creator-only permissions on `{dashboard_id}`."
        resp = self._http.patch(
            f"https://{self.host}/api/2.0/permissions/dashboards/{dashboard_id}",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"access_control_list": access_control_list},
            timeout=20.0,
        )
        if resp.status_code in (200, 201):
            return True, f"Applied {len(access_control_list)} ACL rule(s) on dashboard `{dashboard_id}`."
        try:
            msg = str(resp.json().get("message") or resp.text[:240])
        except Exception:
            msg = resp.text[:240]
        return False, f"Permissions update failed (HTTP {resp.status_code}): {msg}"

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
            self.ensure_workspace_folder(parent_path)
            payload["parent_path"] = parent_path
        resp = self._http.post(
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
                self._http.post(
                    f"https://{self.host}/api/2.0/lakeview/dashboards/{dash_id}/published",
                    headers={**self._headers(), "Content-Type": "application/json"},
                    json={"embed_credentials": self.embed_credentials, "warehouse_id": warehouse_id},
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

    def list_schema_table_columns(self, catalog: str, schema: str) -> dict[str, list[tuple[str, str]]]:
        try:
            fast = self._information_schema_tables(catalog, schema)
        except Exception:
            fast = {}
        if fast:
            return next(iter(self._legacy_column_shape(fast).values()))
        return self._list_schema_table_columns_rest(catalog, schema)

    def list_catalog_table_columns(self, catalog: str) -> dict[str, dict[str, list[tuple[str, str]]]]:
        try:
            fast = self._information_schema_tables(catalog)
        except Exception:
            fast = {}
        if fast:
            return self._legacy_column_shape(fast)
        return self._list_catalog_table_columns_rest(catalog)

    def describe_catalog_metadata(self, catalog: str, schema: str = "", warehouse_http_path: str = "") -> dict[str, Any]:
        try:
            schemas = self._information_schema_tables(catalog, schema, warehouse_http_path)
        except Exception as exc:
            schemas = {}
            fast_error = str(exc)[:300]
        else:
            fast_error = ""
        if schemas:
            tag_errors = self._attach_information_schema_tags(schemas, catalog, schema, warehouse_http_path)
            return {
                "catalog": catalog,
                "source": "information_schema",
                "tags_available": not tag_errors,
                "errors": tag_errors,
                "schemas": schemas,
            }
        return {
            "catalog": catalog,
            "source": "unity_catalog_rest",
            "tags_available": False,
            "errors": [fast_error] if fast_error else [],
            "schemas": self._rest_catalog_metadata(catalog, schema),
        }

    def check_table_data(
        self,
        tables: list[str],
        warehouse_http_path: str = "",
        batch_size: int = 50,
    ) -> dict[str, dict[str, Any]]:
        report: dict[str, dict[str, Any]] = {
            fqn: {"row_status": ROWS_UNKNOWN, "has_rows": None, "last_altered": None, "error": None} for fqn in tables
        }
        parsed: dict[str, tuple[str, str, str]] = {}
        for fqn in report:
            parts = _split_fqn(fqn)
            if parts is None:
                report[fqn]["error"] = "Not a catalog.schema.table name."
            else:
                parsed[fqn] = parts
        if not parsed:
            return report
        try:
            hp = warehouse_http_path or self._resolve_warehouse_http_path()
        except Exception as exc:
            for fqn in parsed:
                report[fqn]["error"] = str(exc)[:300]
            return report
        names = list(parsed)
        size = max(1, batch_size)
        for start in range(0, len(names), size):
            batch = names[start : start + size]
            self._fill_freshness(hp, batch, parsed, report)
            self._fill_row_presence(hp, batch, parsed, report)
        return report

    def _fill_freshness(
        self,
        hp: str,
        batch: list[str],
        parsed: dict[str, tuple[str, str, str]],
        report: dict[str, dict[str, Any]],
    ) -> None:
        predicates = " OR ".join(
            f"(table_catalog = {_sql_str(c.lower())} AND table_schema = {_sql_str(s.lower())} AND table_name = {_sql_str(t.lower())})"
            for c, s, t in (parsed[fqn] for fqn in batch)
        )
        try:
            rows = self.execute_sql(
                hp,
                "SELECT table_catalog, table_schema, table_name, last_altered "
                f"FROM system.information_schema.tables WHERE {predicates}",
                max_wait_s=45.0,
            )
        except Exception:
            return
        altered = {
            (str(r.get("table_catalog") or "").lower(), str(r.get("table_schema") or "").lower(), str(r.get("table_name") or "").lower()): r.get("last_altered")
            for r in rows
        }
        for fqn in batch:
            c, s, t = parsed[fqn]
            value = altered.get((c.lower(), s.lower(), t.lower()))
            report[fqn]["last_altered"] = str(value) if value is not None else None

    def _fill_row_presence(
        self,
        hp: str,
        batch: list[str],
        parsed: dict[str, tuple[str, str, str]],
        report: dict[str, dict[str, Any]],
    ) -> None:
        statement = " UNION ALL ".join(
            f"SELECT {_sql_str(fqn)} AS fqn, EXISTS(SELECT 1 FROM {'.'.join(_quote_id(p) for p in parsed[fqn])}) AS has_rows"
            for fqn in batch
        )
        try:
            rows = self.execute_sql(hp, statement, max_wait_s=45.0)
        except Exception as exc:
            table_specific = any(k in str(exc).upper() for k in ("PERMISSION_DENIED", "TABLE_OR_VIEW_NOT_FOUND", "INSUFFICIENT_PERMISSIONS", "DOES NOT HAVE"))
            if len(batch) == 1 or not table_specific:
                for fqn in batch:
                    report[fqn]["error"] = str(exc)[:300]
                return
            middle = len(batch) // 2
            self._fill_row_presence(hp, batch[:middle], parsed, report)
            self._fill_row_presence(hp, batch[middle:], parsed, report)
            return
        for r in rows:
            fqn = str(r.get("fqn") or "")
            if fqn in report:
                present = _truthy(r.get("has_rows"))
                report[fqn]["has_rows"] = present
                report[fqn]["row_status"] = ROWS_PRESENT if present else ROWS_EMPTY

    def _information_schema_tables(
        self, catalog: str, schema: str = "", warehouse_http_path: str = ""
    ) -> dict[str, dict[str, dict[str, Any]]]:
        hp = warehouse_http_path or self._resolve_warehouse_http_path()
        cat = _sql_str(catalog.lower())
        schema_filter = f" AND s.schema_name = {_sql_str(schema.lower())}" if schema else ""
        rows = self.execute_sql(
            hp,
            "SELECT s.schema_name AS table_schema, t.table_name, t.table_type, t.comment AS table_comment, t.last_altered, "
            "c.column_name, c.ordinal_position, c.data_type, c.full_data_type, c.is_nullable, c.comment AS column_comment "
            "FROM system.information_schema.schemata s "
            f"LEFT JOIN system.information_schema.tables t ON t.table_catalog = {cat} "
            "AND t.table_schema = s.schema_name "
            f"LEFT JOIN system.information_schema.columns c ON c.table_catalog = {cat} "
            "AND c.table_schema = t.table_schema AND c.table_name = t.table_name "
            f"WHERE s.catalog_name = {cat} AND s.schema_name <> 'information_schema'{schema_filter} "
            "ORDER BY s.schema_name, t.table_name, c.ordinal_position",
            max_wait_s=45.0,
        )
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for r in rows:
            sch = str(r.get("table_schema") or "")
            if not sch:
                continue
            tables = out.setdefault(sch, {})
            tname = str(r.get("table_name") or "")
            if not tname:
                continue
            table = tables.setdefault(
                tname,
                {
                    "table_type": r.get("table_type"),
                    "comment": r.get("table_comment"),
                    "last_altered": str(r["last_altered"]) if r.get("last_altered") is not None else None,
                    "tags": {},
                    "columns": [],
                },
            )
            cname = str(r.get("column_name") or "")
            if not cname:
                continue
            nullable_raw = r.get("is_nullable")
            table["columns"].append(
                {
                    "name": cname,
                    "data_type": str(r.get("data_type") or r.get("full_data_type") or "STRING").upper(),
                    "full_data_type": str(r.get("full_data_type") or r.get("data_type") or "string"),
                    "nullable": None if nullable_raw is None else str(nullable_raw).upper() == "YES",
                    "comment": r.get("column_comment"),
                    "ordinal_position": int(r["ordinal_position"]) if r.get("ordinal_position") is not None else None,
                    "tags": {},
                }
            )
        return out

    def _attach_information_schema_tags(
        self,
        schemas: dict[str, dict[str, dict[str, Any]]],
        catalog: str,
        schema: str,
        warehouse_http_path: str,
    ) -> list[str]:
        hp = warehouse_http_path or self._resolve_warehouse_http_path()
        where = f"WHERE catalog_name = {_sql_str(catalog.lower())}"
        if schema:
            where += f" AND schema_name = {_sql_str(schema.lower())}"
        statements = {
            "table_tags": f"SELECT schema_name, table_name, tag_name, tag_value FROM system.information_schema.table_tags {where}",
            "column_tags": f"SELECT schema_name, table_name, column_name, tag_name, tag_value FROM system.information_schema.column_tags {where}",
        }

        def _run(item: tuple[str, str]) -> tuple[str, list[dict[str, Any]] | None, str]:
            view, sql = item
            try:
                return view, self.execute_sql(hp, sql, max_wait_s=45.0), ""
            except Exception as exc:
                return view, None, f"{view} unreadable: {str(exc)[:200]}"

        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(_run, statements.items()))
        for view, rows, error in results:
            if rows is None:
                errors.append(error)
                continue
            for r in rows:
                table = schemas.get(str(r.get("schema_name") or ""), {}).get(str(r.get("table_name") or ""))
                if table is None:
                    continue
                tag_name = str(r.get("tag_name") or "")
                if view == "table_tags":
                    table["tags"][tag_name] = r.get("tag_value")
                    continue
                for col in table["columns"]:
                    if col["name"] == str(r.get("column_name") or ""):
                        col["tags"][tag_name] = r.get("tag_value")
        return errors

    @staticmethod
    def _legacy_column_shape(
        schemas: dict[str, dict[str, dict[str, Any]]],
    ) -> dict[str, dict[str, list[tuple[str, str]]]]:
        return {
            sch: {tname: [(c["name"], c["data_type"]) for c in table["columns"]] for tname, table in tables.items()}
            for sch, tables in schemas.items()
        }

    def _rest_catalog_metadata(self, catalog: str, schema: str = "") -> dict[str, dict[str, dict[str, Any]]]:
        schemas = [schema] if schema else [s["value"] for s in self.list_schemas(catalog) if s.get("value")]
        if not schemas:
            return {}

        def _scan(sch: str) -> tuple[str, dict[str, dict[str, Any]]]:
            try:
                raw_tables = self.list_tables(catalog, sch)
            except Exception:
                return sch, {}
            tables: dict[str, dict[str, Any]] = {}
            for t in raw_tables:
                tname = str(t.get("name") or "").strip()
                if not tname:
                    continue
                raw_cols = t.get("columns") or []
                if raw_cols:
                    columns = [
                        {
                            "name": str(c.get("name")),
                            "data_type": str(c.get("type_name") or c.get("type_text") or "STRING").upper(),
                            "full_data_type": str(c.get("type_text") or c.get("type_name") or "string"),
                            "nullable": c.get("nullable"),
                            "comment": c.get("comment"),
                            "ordinal_position": c.get("position"),
                            "tags": {},
                        }
                        for c in raw_cols
                        if str(c.get("name") or "").strip()
                    ]
                else:
                    columns = [
                        {
                            "name": cn,
                            "data_type": dt,
                            "full_data_type": dt.lower(),
                            "nullable": None,
                            "comment": None,
                            "ordinal_position": pos,
                            "tags": {},
                        }
                        for pos, (cn, dt) in enumerate(self._describe_table_columns(catalog, sch, tname))
                    ]
                tables[tname] = {
                    "table_type": t.get("table_type"),
                    "comment": t.get("comment"),
                    "last_altered": _epoch_ms_to_iso(t.get("updated_at")),
                    "tags": {},
                    "columns": columns,
                }
            return sch, tables

        with ThreadPoolExecutor(max_workers=min(6, len(schemas))) as pool:
            return dict(pool.map(_scan, schemas))

    def _describe_table_columns(self, catalog: str, schema: str, table: str) -> list[tuple[str, str]]:
        try:
            hp = self._resolve_warehouse_http_path()
            rows = self.execute_sql(hp, f"DESCRIBE TABLE {_quote_id(catalog)}.{_quote_id(schema)}.{_quote_id(table)}")
        except Exception:
            return []
        parsed: list[tuple[str, str]] = []
        for r in rows:
            cn = str(r.get("col_name") or "").strip()
            dt = str(r.get("data_type") or "STRING").strip().upper()
            if not cn or cn.startswith("#"):
                break
            parsed.append((cn, dt))
        return parsed

    def _list_schema_table_columns_rest(self, catalog: str, schema: str) -> dict[str, list[tuple[str, str]]]:
        tables = self.list_tables(catalog, schema)
        result: dict[str, list[tuple[str, str]]] = {}
        missing_col_tables: list[str] = []
        for t in tables:
            tname = str(t.get("name") or "").strip()
            if not tname:
                continue
            raw_cols = t.get("columns") or []
            if raw_cols:
                cols_parsed: list[tuple[str, str]] = []
                for c in raw_cols:
                    cname = str(c.get("name") or "").strip()
                    if not cname:
                        continue
                    dtype = str(c.get("type_name") or c.get("type_text") or "STRING").upper()
                    cols_parsed.append((cname, dtype))
                result[tname] = cols_parsed
            else:
                result[tname] = []
                missing_col_tables.append(tname)

        if missing_col_tables:
            with ThreadPoolExecutor(max_workers=min(6, len(missing_col_tables))) as pool:
                for tn, parsed in zip(
                    missing_col_tables,
                    pool.map(lambda tn: self._describe_table_columns(catalog, schema, tn), missing_col_tables),
                ):
                    result[tn] = parsed

        return result

    def _list_catalog_table_columns_rest(self, catalog: str) -> dict[str, dict[str, list[tuple[str, str]]]]:
        schemas = [s["value"] for s in self.list_schemas(catalog) if s.get("value")]
        out: dict[str, dict[str, list[tuple[str, str]]]] = {}
        if not schemas:
            return out

        def _scan_schema(sch: str) -> tuple[str, dict[str, list[tuple[str, str]]]]:
            try:
                return sch, self._list_schema_table_columns_rest(catalog, sch)
            except Exception:
                return sch, {}

        with ThreadPoolExecutor(max_workers=min(6, len(schemas))) as pool:
            for sch, tbl_cols in pool.map(_scan_schema, schemas):
                out[sch] = tbl_cols
        return out

    def show_create_object(self, fqn: str) -> str | None:
        hp = self._resolve_warehouse_http_path()
        try:
            rows = self.execute_sql(hp, f"SHOW CREATE TABLE {fqn}")
            if rows:
                return str(next(iter(rows[0].values())))
        except Exception:
            pass
        # Fallback for Unity Catalog METRIC_VIEW objects (reconstruct WITH METRICS LANGUAGE YAML DDL)
        try:
            desc_rows = self.execute_sql(hp, f"DESCRIBE TABLE EXTENDED {fqn}")
            is_mv = False
            view_text = ""
            for r in desc_rows:
                cname = str(r.get("col_name") or "").strip().lower()
                dtype = str(r.get("data_type") or "")
                if cname == "type" and "metric_view" in dtype.lower():
                    is_mv = True
                elif cname == "view text" and dtype.strip():
                    view_text = dtype
            if is_mv and view_text:
                return f"CREATE OR REPLACE VIEW {fqn}\nWITH METRICS\nLANGUAGE YAML\nAS $$\n{view_text.rstrip()}\n$$"
        except Exception:
            pass
        return None

    def deploy_metric_view(self, ddl_sql: str, warehouse_http_path: str = "") -> tuple[bool, str]:
        """Executes `CREATE OR REPLACE VIEW ... WITH METRICS LANGUAGE YAML` against Databricks SQL Warehouse."""
        try:
            hp = warehouse_http_path or self._resolve_warehouse_http_path()
            self.execute_sql(hp, ddl_sql)
            return True, "Metric View created/updated in Unity Catalog."
        except Exception as exc:
            return False, str(exc)

    def describe_query(self, select_sql: str) -> list[str]:
        """Column names a SELECT would return; Databricks compiles the query without running it."""
        rows = self.execute_sql(self._resolve_warehouse_http_path(), f"DESCRIBE QUERY {select_sql}")
        return [str(r.get("col_name") or "") for r in rows if r.get("col_name")]

    def list_serving_endpoints(self) -> list[dict[str, str]]:
        resp = self._http.get(f"https://{self.host}/api/2.0/serving-endpoints", headers=self._headers(), timeout=20.0)
        resp.raise_for_status()
        return [
            {"value": str(e["name"]), "label": f"{e['name']} ({(e.get('state') or {}).get('ready', 'UNKNOWN')})"}
            for e in (resp.json().get("endpoints") or [])
            if e.get("name")
        ]

    def invoke_chat_model(self, endpoint: str, system_prompt: str, user_prompt: str) -> str:
        resp = self._http.post(
            f"https://{self.host}/serving-endpoints/{endpoint}/invocations",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={
                "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
                "max_tokens": 4000,
            },
            timeout=120.0,
        )
        resp.raise_for_status()
        content = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content")
        if isinstance(content, list):
            return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return str(content or "")

    def metric_view_explorer_url(self, catalog: str, schema: str, view_name: str) -> str:
        return f"https://{self.host}/explore/data/{catalog}/{schema}/{view_name}"

    def trash_lakeview_dashboard(self, dashboard_id: str) -> tuple[bool, str]:
        """Moves a Databricks AI/BI Dashboard to Trash (recoverable for 30 days)."""
        resp = self._http.delete(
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
        resp = self._http.patch(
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
            self._http.post(
                f"https://{self.host}/api/2.0/lakeview/dashboards/{dashboard_id}/published",
                headers={**self._headers(), "Content-Type": "application/json"},
                json={"embed_credentials": self.embed_credentials, "warehouse_id": wh_id},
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
                put_r = self._http.put(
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
                        self._http.delete(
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

    def invoke_vision_model(
        self,
        endpoint: str,
        system_prompt: str,
        user_text: str,
        image_data_urls: list[str],
    ) -> str:
        """Calls a Databricks Model Serving multimodal endpoint with image data URLs (zero data leaves Databricks)."""
        content_parts: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        for url in image_data_urls:
            if url:
                content_parts.append({"type": "image_url", "image_url": {"url": url}})
        resp = self._http.post(
            f"https://{self.host}/serving-endpoints/{endpoint}/invocations",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content_parts},
                ],
                "max_tokens": 4000,
            },
            timeout=180.0,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Vision endpoint '{endpoint}' returned HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json() or {}
        choices = body.get("choices") or []
        if choices:
            msg = (choices[0] or {}).get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
            return str(content or "")
        return ""

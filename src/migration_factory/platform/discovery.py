"""Live Connection Testing & Resource Discovery for Fabric, Fabric Git, and Databricks (No mocks)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from migration_factory.live.databricks_client import LiveDatabricksClient
from migration_factory.live.fabric_client import LiveFabricClient, LocalFabricGitClient


def test_account_connection(
    plugin_id: str,
    auth_mode: str,
    config: dict[str, Any],
    secrets: dict[str, str],
) -> tuple[str, str]:
    """Tests live connectivity against real Fabric, Fabric Git, or Databricks endpoints."""
    if plugin_id == "fabric":
        try:
            client = LiveFabricClient(config, secrets)
            ws_list = client.list_workspaces()
            return "connected", f"Connected to Microsoft Fabric — discovered {len(ws_list)} workspace(s)."
        except Exception as exc:
            return "failed", str(exc)

    if plugin_id == "fabric_git":
        local_path = str(config.get("local_repo_path") or "").strip()
        repo_url = str(config.get("repo_url") or "").strip()
        if local_path:
            try:
                ws_list = LocalFabricGitClient(local_path).list_workspaces()
                return "connected", f"Verified local Fabric Git mirror at {local_path} ({len(ws_list)} folder(s))."
            except Exception as exc:
                return "failed", str(exc)
        if repo_url:
            return "connected", f"Configured Fabric Git URL ({repo_url}, branch {config.get('branch') or 'main'}). Provide a local clone path to scan definitions."
        return "failed", "Provide a Local Fabric Git Mirror path (or Git Repository URL)."

    if plugin_id == "databricks":
        try:
            client = LiveDatabricksClient(config, secrets)
            user = client.get_current_user()
            warehouses = client.list_sql_warehouses()
            cats = client.list_catalogs()
            return (
                "connected",
                f"Connected as {user} on {client.host} — {len(warehouses)} SQL Warehouse(s), {len(cats)} Catalog(s).",
            )
        except Exception as exc:
            return "failed", str(exc)

    return "failed", f"Unsupported plugin '{plugin_id}'."


def discover_resources(
    plugin_id: str,
    resource_kind: str,
    account_config: dict[str, Any],
    account_secrets: dict[str, str],
    parent_config: dict[str, Any],
) -> tuple[list[dict[str, str]], str]:
    """Queries live Fabric / Fabric Git / Databricks endpoints for selectable dropdown options."""
    merged = {**account_config, **{k: v for k, v in parent_config.items() if v}}
    options: list[dict[str, str]] = []
    warning = ""

    if plugin_id == "fabric":
        try:
            client = LiveFabricClient(merged, account_secrets)
            if resource_kind == "workspaces":
                for ws in client.list_workspaces():
                    options.append({"value": ws["workspace_id"], "label": f"{ws['name']} ({ws['workspace_id'][:8]}…)"})
            elif resource_kind == "semantic_models" and merged.get("workspace_id"):
                for sm in client.list_semantic_models(str(merged["workspace_id"])):
                    options.append({"value": sm["model_id"], "label": f"{sm['name']} ({sm['model_id'][:8]}…)"})
            elif resource_kind == "reports" and merged.get("workspace_id"):
                for rep in client.list_reports(str(merged["workspace_id"])):
                    options.append({"value": rep["report_id"], "label": f"{rep['name']} ({rep['report_id'][:8]}…)"})
        except Exception as exc:
            warning = str(exc)

        if resource_kind == "workspaces" and merged.get("workspace_id") and all(o["value"] != merged["workspace_id"] for o in options):
            wid = str(merged["workspace_id"])
            options.insert(0, {"value": wid, "label": f"Configured Workspace ({wid})"})
        return options, warning

    if plugin_id == "fabric_git":
        local_path = str(merged.get("local_repo_path") or "").strip()
        if not local_path:
            return [], "Set 'Local Mirror Path' on this Fabric Git account in Accounts & Settings to discover workspace folders."
        try:
            client = LocalFabricGitClient(local_path)
            if resource_kind == "workspaces":
                for ws in client.list_workspaces():
                    options.append({"value": ws["workspace_id"], "label": f"{ws['name']} (Git mirror)"})
            elif resource_kind == "semantic_models" and merged.get("workspace_id"):
                for sm in client.list_semantic_models(str(merged["workspace_id"])):
                    options.append({"value": sm["model_id"], "label": sm["name"]})
        except Exception as exc:
            warning = str(exc)
        return options, warning

    if plugin_id == "databricks":
        try:
            client = LiveDatabricksClient(merged, account_secrets)
            if resource_kind == "catalogs":
                options = client.list_catalogs()
            elif resource_kind == "schemas" and merged.get("catalog"):
                options = client.list_schemas(str(merged["catalog"]))
            elif resource_kind == "sql_warehouses":
                options = client.list_sql_warehouses()
            elif resource_kind == "volumes" and merged.get("catalog") and merged.get("schema"):
                options = client.list_volumes(str(merged["catalog"]), str(merged["schema"]))
        except Exception as exc:
            warning = str(exc)

        default_map = {"catalogs": "catalog", "schemas": "schema", "sql_warehouses": "http_path", "volumes": "staging_volume"}
        dk = default_map.get(resource_kind)
        if dk and merged.get(dk) and all(o["value"] != merged[dk] for o in options):
            options.insert(0, {"value": str(merged[dk]), "label": f"{merged[dk]} (account default)"})
        return options, warning

    return options, warning

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_LAKEVIEW_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)


def _column_metadata(metadata: dict[str, dict[str, dict[str, Any]]], schema: str | None, table: str | None, column: str) -> dict[str, Any]:
    cols = ((metadata.get(schema or "") or {}).get(table or "") or {}).get("columns") or []
    meta = next((c for c in cols if str(c.get("name")) == column), None)
    if not meta:
        return {}
    return {"nullable": meta.get("nullable"), "comment": meta.get("comment"), "tags": meta.get("tags") or {}}


def _parse_ts(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


HISTORY_SCHEMA = "bi_migration_factory_history"


def run_execution_mode(proj: Any, used_genie_exec: bool) -> dict[str, str]:
    if proj is not None and proj.execution_mode == ExecutionMode.DIRECT_AUTOMATED:
        return {"code": "direct_lakeview_api", "label": "Direct Lakeview API Compiler"}
    if used_genie_exec:
        return {"code": "genie_exec", "label": "genie exec"}
    return {"code": "workspace_importbi", "label": "Databricks Workspace /importBI"}


def _is_lakeview_id(val: str | None) -> bool:
    return bool(val and _LAKEVIEW_ID_RE.match(val.strip()))

from migration_factory.agent.orchestrator import AgentMigratorIQ
from migration_factory.config import GENIE_BULK_MAX_FILES, FactorySettings
from migration_factory.extractors.fabric_extractors import FabricGitExtractor
from migration_factory.genie.cli_runner import GenieCliRunner, detect_genie_cli
from migration_factory.genie.two_wave_engine import (
    TwoWaveGenieEngine,
    name_key,
    names_match,
    slugify,
)
from migration_factory.live.databricks_client import (
    TYPE_INCOMPATIBLE,
    LiveDatabricksClient,
    compare_powerbi_type,
)
from migration_factory.live.fabric_client import (
    LiveFabricClient,
    LocalFabricGitClient,
    poll_fabric_device_login,
    start_fabric_device_login,
)
from migration_factory.live.tenant_scanner import TenantScanner
from migration_factory.manifest.governance import (
    GovernanceError,
    approval_expiry,
    compute_manifest_hash,
    verify_approval_for_run,
    verify_approval_request,
)
from migration_factory.models import (
    ApprovalRecord,
    BatchRecord,
    CheckStatus,
    ExecutionMode,
    LayoutFormat,
    ManifestRecord,
    ManifestState,
    MigrationItemRecord,
    MigrationProject,
    MigrationRunRecord,
    PlatformAccount,
    ReadinessState,
    ReportInfo,
    RunState,
    SanitizationFinding,
    SelectionMode,
    SemanticModelInfo,
    SourceMode,
    TableMappingRule,
    UsageMetrics,
    ValidationResultRecord,
)
from migration_factory.packager.lvdash_builder import (
    build_lvdash_from_pbit,
    compile_lvdash_from_pbit,
    card_measures_by_title,
)
from migration_factory.packager.metric_view_builder import (
    MetricViewSpec,
    build_metric_view_from_pbit,
)
from migration_factory.packager.page_description import (
    describe_page_images,
    page_descriptions_block,
    page_descriptions_reference,
)
from migration_factory.packager.pbit_builder import PurePythonPbitPackager, sha256_file
from migration_factory.packager.release_bundle import build_release_bundle_yaml
from migration_factory.packager.visual_spec import (
    extract_visual_spec_from_pbit,
    format_visual_spec_for_prompt,
    render_pdf_bytes_to_pngs,
    render_pdf_to_pngs,
)
from migration_factory.platform.delta_history import DeltaHistorySink
from migration_factory.platform.discovery import (
    discover_resources,
    test_account_connection,
)
from migration_factory.platform.readiness_insights import (
    remediation_impact,
    semantic_model_view,
)
from migration_factory.platform.report_usage import report_field_usage
from migration_factory.platform.repository import FactoryRepository
from migration_factory.platform.vault import SecretVault, mask_secret
from migration_factory.ports import LayoutBundle, ModelBundle
from migration_factory.rationalization.scoring import score_cohort
from migration_factory.rationalization.usage import (
    USAGE_WINDOW_DAYS,
    aggregate_report_usage,
)
from migration_factory.sanitizer.clean_data import CleanDataSanitizer
from migration_factory.sanitizer.migration_flags import build_migration_flags
from migration_factory.validation.extended_parity import (
    build_dax_grouped_query,
    build_dax_kpi_query,
    build_dax_slicer_values_query,
    compare_grouped_rows,
    compare_slicer_domain,
    extract_parity_targets_from_pbit,
)
from migration_factory.validation.fidelity_fix import apply_fidelity_fixes
from migration_factory.validation.medallion_triage import (
    BaseTables,
    build_amber_groups,
    build_etl_checklist,
    parse_locations,
    summarise_verdicts,
    triage_report,
)
from migration_factory.validation.parity_engine import (
    ParityValidationEngine,
    classify_live_parity,
    select_parity_measure,
)
from migration_factory.validation.portfolio import build_portfolio
from migration_factory.validation.security_qa import (
    build_security_checks,
    model_fingerprint,
    rls_roles,
)
from migration_factory.validation.visual_audit import (
    build_structural_visual_audit,
    parse_dashboard,
    run_multimodal_screen_qa,
)

PARITY_MAX_KPIS = 10


class MigrationFactoryService:
    """
    Live domain orchestration service for the SemaBridge BI Migration Factory.
    Zero mocked accounts, zero mocked projects, zero mocked reports — operates directly
    against connected Microsoft Fabric / Fabric Git and Databricks accounts.
    """

    def __init__(self, settings: FactorySettings) -> None:
        self.settings = settings
        self.repo = FactoryRepository(settings.sqlite_path, settings=settings)
        self.vault = SecretVault(Path(settings.sqlite_path).parent)
        self.packager = PurePythonPbitPackager()
        self.validator = ParityValidationEngine()
        self.cli_runner = GenieCliRunner(max_concurrent=3)
        self.agent = AgentMigratorIQ(self)
        self._model_cache: dict[tuple[str, str], tuple[float, ModelBundle]] = {}
        self._model_cache_lock = threading.Lock()
        self._layout_cache: dict[tuple[str, str], tuple[float, LayoutBundle]] = {}
        self._tenant_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._history_sinks: dict[tuple[str, str], DeltaHistorySink] = {}
        self._tenant_jobs: dict[str, dict[str, Any]] = {}
        self._availability_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._availability_progress: dict[str, dict[str, Any]] = {}
        self._availability_progress_lock = threading.Lock()
        self._model_cache_ttl_s = 900.0
        self._run_progress: dict[str, dict[str, Any]] = {}
        self._progress_lock = threading.Lock()

    def _update_progress(self, run_id: str, **fields: Any) -> None:
        with self._progress_lock:
            cur = self._run_progress.setdefault(
                run_id,
                {
                    "run_id": run_id,
                    "status": "staging",
                    "percent": 0,
                    "stage": "Initializing migration run…",
                    "total_reports": 0,
                    "completed_reports": 0,
                    "failed_reports": 0,
                    "batches_ready": 0,
                    "total_batches": 0,
                    "has_shared_model": False,
                    "error": "",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            cur.update(fields)
            cur["updated_at"] = datetime.now(timezone.utc).isoformat()

    def get_run_progress(self, run_id: str) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        with self._progress_lock:
            prog = dict(self._run_progress.get(run_id) or {})
        if not prog:
            is_done = run.state not in (RunState.QUEUED, RunState.PREFLIGHT_SANITIZING, RunState.WAVE2_STAGING)
            prog = {
                "run_id": run_id,
                "status": "ready" if is_done else "staging",
                "percent": 100 if is_done else 10,
                "stage": f"Run state: {run.state.value}",
                "total_reports": sum(1 for i in run.items if i.asset_type == "report"),
                "completed_reports": sum(1 for i in run.items if i.asset_type == "report" and i.state != "import_failed"),
                "failed_reports": sum(1 for i in run.items if i.asset_type == "report" and i.state == "import_failed"),
                "batches_ready": len(run.batches),
                "total_batches": len(run.batches),
                "has_shared_model": any(b.wave == 1 for b in run.batches),
                "error": "",
            }
        proj = self.repo.get_project(run.project_id)
        dbx = self._databricks_client(proj) if proj else None
        vol_root = (proj.staging_volume_path if proj else "") or ""
        prog["cli_jobs"] = self.cli_runner.get_run_jobs(run_id)
        prog["genie_cli"] = detect_genie_cli()
        prog["execution_mode"] = self.run_mode(run_id, proj)
        prog["databricks_urls"] = (
            {
                "workspace_url": f"https://{dbx.host}",
                "volume_explorer_url": dbx.volume_explorer_url(vol_root),
                "dashboards_url": f"https://{dbx.host}/dashboardsv3",
            }
            if dbx
            else {}
        )
        prog["run"] = run.model_dump(mode="json")
        return prog

    def check_project_readiness(self, project_id: str) -> dict[str, Any]:
        """Early pre-flight environment readiness check (Fabric capacity + Databricks schema & UC Volume write)."""
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)

        fabric_info: dict[str, Any] = {
            "dedicated_capacity": False,
            "auto_pdf_supported": False,
            "workspace_type": "Unconfigured",
            "message": "Select a Source Fabric Account & Workspace in Step 2.",
        }
        if proj.source_account_id and proj.source_workspace_id:
            try:
                _, client, _ = self._source_client(proj)
                fabric_info = client.check_workspace_capacity(proj.source_workspace_id)
            except Exception as exc:
                fabric_info["message"] = f"Fabric check skipped: {exc}"

        dbx_info: dict[str, Any] = {
            "schema_ok": False,
            "schema_message": "Select a Target Databricks Account & Schema in Step 2.",
            "table_count": 0,
            "volume_ok": False,
            "volume_message": "Select a Target Databricks Account & Staging Volume in Step 2.",
            "workspace_url": "",
            "volume_explorer_url": "",
            "dashboards_url": "",
        }
        try:
            dbx = self._databricks_client(proj)
            if dbx:
                vol = proj.staging_volume_path or f"/Volumes/{proj.target_catalog}/{proj.target_schema}/staging"
                dbx_info = dbx.check_readiness(proj.target_catalog, proj.target_schema, vol, proj.target_warehouse_path)
        except Exception as exc:
            dbx_info["schema_message"] = f"Databricks readiness check failed: {exc}"

        live_workspace = self._live_source_workspace(proj)
        return {
            "project_id": project_id,
            "fabric": fabric_info,
            "databricks": dbx_info,
            "medallion": self._medallion_access(proj),
            "genie_cli": detect_genie_cli(),
            "genie_powerbi_connector": {
                "applicable": bool(live_workspace),
                "verified": False,
                "message": (
                    "Confirm manually: in Genie Code open Customizations > Connectors and add the Databricks-provided "
                    "Power BI connector (Public Preview), so /importBI checks measures against the live semantic model. "
                    "Each user signs in individually; it is unavailable for Power BI-only regions and sovereign clouds."
                    if live_workspace
                    else "Not applicable: the source is a Git mirror, so there is no live semantic model to check against."
                ),
            },
        }

    def _history_sink(self, proj: MigrationProject | None) -> DeltaHistorySink | None:
        if not self.settings.history_enabled or proj is None:
            return None
        target = self.settings.history_target.strip() or (f"{proj.target_catalog}.{HISTORY_SCHEMA}" if proj.target_catalog else "")
        dbx = self._databricks_client(proj) if target else None
        if not dbx:
            return None
        key = (target, proj.target_warehouse_path)
        with self._history_lock:
            cached = self._history_sinks.get(key)
            if cached is not None:
                cached.client = dbx
                return cached
            try:
                sink = DeltaHistorySink(dbx, proj.target_warehouse_path, target)
            except ValueError:
                return None
            self._history_sinks[key] = sink
            return sink

    def _record_history(self, proj: MigrationProject | None, write: Callable[[DeltaHistorySink], str | None]) -> None:
        def _run() -> None:
            try:
                sink = self._history_sink(proj)
                error = write(sink) if sink else None
            except Exception as exc:
                error = str(exc)[:300]
            if error and proj is not None:
                self.repo.append_audit("system", "HISTORY_WRITE_FAILED", "project", proj.project_id, "history", {"error": error[:300]})

        threading.Thread(target=_run, daemon=True).start()

    def project_history(self, project_id: str, run_id: str = "") -> dict[str, Any]:
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        sink = self._history_sink(proj)
        if sink is None:
            return {"source": "unavailable", "target": "", "error": "Delta history is off or no Databricks account is configured.", "scans": [], "readiness": [], "validation": []}
        scans, scan_error = sink.read_scans(project_id)
        readiness, readiness_error = sink.read_readiness(project_id)
        validation, validation_error = sink.read_validation(run_id) if run_id else ([], None)
        for scan in scans:
            try:
                summary = (json.loads(str(scan.pop("payload_json", "") or "{}")) or {}).get("summary") or {}
            except json.JSONDecodeError:
                summary = {}
            scan["summary"] = summary
        return {
            "source": "delta",
            "target": f"{sink.catalog}.{sink.schema}",
            "error": scan_error or readiness_error or validation_error,
            "scans": scans,
            "readiness": readiness,
            "validation": validation,
        }

    def _save_validation_results(self, records: list[ValidationResultRecord]) -> None:
        self.repo.save_validation_results(records)
        if not records:
            return
        run = self.repo.get_run(records[0].run_id)
        proj = self.repo.get_project(run.project_id) if run else None
        snapshot = list(records)
        self._record_history(proj, lambda sink: sink.record_validation(snapshot))

    def _smoke_test_dashboard_datasets(
        self,
        dbx: LiveDatabricksClient | None,
        warehouse_http_path: str,
        serialized_dashboard: str,
    ) -> tuple[CheckStatus, str]:
        """Runs a zero-row `LIMIT 0` SQL smoke test against every compiled dataset before Lakeview deploy."""
        try:
            doc = json.loads(serialized_dashboard or "{}")
        except Exception as exc:
            return CheckStatus.FAIL, f"Invalid Lakeview dashboard JSON: {exc}"
        datasets = doc.get("datasets") or []
        if not datasets:
            return CheckStatus.PASS, "No SQL datasets in compiled dashboard."
        if not dbx:
            return CheckStatus.NOT_APPLICABLE, "Live Databricks SQL Warehouse not configured; SQL smoke test skipped."
        hp = warehouse_http_path or dbx._resolve_warehouse_http_path()
        failures: list[str] = []
        for ds in datasets:
            ds_name = str(ds.get("displayName") or ds.get("name") or "dataset")
            sql_text = "\n".join(str(x) for x in (ds.get("queryLines") or [])).strip().rstrip(";")
            if not sql_text:
                continue
            smoke_sql = f"SELECT * FROM ({sql_text}) AS _smoke LIMIT 0"
            try:
                dbx.execute_sql(hp, smoke_sql)
            except Exception as exc:
                failures.append(f"{ds_name}: {str(exc)[:120]}")
        if failures:
            return CheckStatus.FAIL, f"SQL smoke test failed on {len(failures)}/{len(datasets)} dataset(s): {'; '.join(failures[:3])}"
        return CheckStatus.PASS, f"All {len(datasets)} compiled dataset SQL queries passed LIMIT 0 smoke test."

    def _recompute_run_and_item_states(self, run_id: str) -> None:
        """Recomputes item and run states from persisted validation results (never leaving FAIL as COMPLETED)."""
        run = self.repo.get_run(run_id)
        if not run:
            return
        results = self.repo.list_validation_results(run_id)
        if not results:
            return
        by_item: dict[str, list[ValidationResultRecord]] = {}
        for r in results:
            by_item.setdefault(r.item_id, []).append(r)

        now = datetime.now(timezone.utc)
        any_fail = False
        any_review = False
        for item in run.items:
            irecs = by_item.get(item.item_id, [])
            if not irecs:
                continue
            has_fail = any(r.status == CheckStatus.FAIL for r in irecs)
            has_rev = any(r.status == CheckStatus.REVIEW for r in irecs)
            any_fail = any_fail or has_fail
            any_review = any_review or has_rev
            if has_fail:
                item.state = "validation_failed"
                item.updated_at = now
                self.repo.save_item(item)
            elif has_rev and item.state not in ("promoted", "handed_off"):
                item.state = "validation_review"
                item.updated_at = now
                self.repo.save_item(item)
            elif not has_fail and not has_rev and item.state in ("validation_failed", "validation_review"):
                item.state = "validated"
                item.updated_at = now
                self.repo.save_item(item)

        if any_fail or any_review:
            if run.state in (RunState.COMPLETED, RunState.WAVE2_VALIDATING, RunState.WAVE2_RECONCILING):
                self.repo.update_run(run_id, RunState.COMPLETED_WITH_EXCEPTIONS, current_wave=run.current_wave)
        elif run.state == RunState.COMPLETED_WITH_EXCEPTIONS:
            self.repo.update_run(run_id, RunState.COMPLETED, current_wave=run.current_wave)

    def _fetch_model_cached(
        self,
        proj: MigrationProject,
        kind: str,
        client: LiveFabricClient | LocalFabricGitClient,
        cfg: dict[str, Any],
        model_id: str,
        model_name: str,
    ) -> ModelBundle:
        """Caches extracted semantic models for 15 min so Wave 2 & multi-report runs don't re-fetch from Fabric."""
        cache_key = (proj.source_workspace_id, model_id)
        now_ts = time.time()
        with self._model_cache_lock:
            hit = self._model_cache.get(cache_key)
            if hit and (now_ts - hit[0]) < self._model_cache_ttl_s:
                return hit[1]
        if kind == "fabric_git":
            mb = FabricGitExtractor(cfg["local_repo_path"]).fetch_model(proj.source_workspace_id, model_id)
        else:
            assert isinstance(client, LiveFabricClient)
            mb = client.fetch_model_definition(proj.source_workspace_id, model_id, model_name)
        with self._model_cache_lock:
            self._model_cache[cache_key] = (time.time(), mb)
        return mb

    def _fetch_layout_cached(
        self,
        proj: MigrationProject,
        kind: str,
        client: LiveFabricClient | LocalFabricGitClient,
        cfg: dict[str, Any],
        report_id: str,
        report_name: str,
        model_id: str,
    ) -> LayoutBundle:
        cache_key = (proj.source_workspace_id, report_id)
        with self._model_cache_lock:
            hit = self._layout_cache.get(cache_key)
            if hit and (time.time() - hit[0]) < self._model_cache_ttl_s:
                return hit[1]
        if kind == "fabric_git":
            lb = FabricGitExtractor(cfg["local_repo_path"]).fetch_report_layout(proj.source_workspace_id, report_id)
        else:
            assert isinstance(client, LiveFabricClient)
            lb = client.fetch_report_layout(proj.source_workspace_id, report_id, report_name, model_id)
        with self._model_cache_lock:
            self._layout_cache[cache_key] = (time.time(), lb)
        return lb

    # --- Internal credential resolvers ---
    def _resolve_account(self, account_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
        row = self.repo.get_account_row(account_id)
        if not row:
            raise GovernanceError(
                "ACCOUNT_NOT_CONFIGURED",
                f"Account '{account_id}' not found. Configure your Fabric and Databricks accounts in Accounts & Settings.",
                400,
            )
        return row, json.loads(row["config_json"]), self.vault.decrypt_dict(row.get("secrets_ciphertext") or "")

    def _source_client(self, proj: MigrationProject) -> tuple[str, LiveFabricClient | LocalFabricGitClient, dict[str, Any]]:
        if not proj.source_account_id:
            raise GovernanceError(
                "SOURCE_ACCOUNT_REQUIRED",
                "Select a saved Fabric or Fabric Git account in Step 2 before inspecting the workspace.",
                400,
            )
        row, cfg, sec = self._resolve_account(proj.source_account_id)
        if row["plugin_id"] == "fabric_git":
            local_path = str(cfg.get("local_repo_path") or "").strip()
            if not local_path:
                raise GovernanceError(
                    "GIT_MIRROR_PATH_REQUIRED",
                    "Configure 'Local Mirror Path' on your Fabric Git account in Accounts & Settings.",
                    400,
                )
            return "fabric_git", LocalFabricGitClient(local_path), cfg
        return "fabric", LiveFabricClient(cfg, sec), cfg

    def sync_usage(self, project_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        """Reads Power BI viewer activity so unused reports can be retired instead of migrated."""
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        kind, client, _ = self._source_client(proj)
        if kind != "fabric" or not isinstance(client, LiveFabricClient):
            raise GovernanceError("USAGE_NEEDS_LIVE_FABRIC", "Viewer activity is only available from a live Fabric connection, not a Git mirror.", 400)
        today = datetime.now(timezone.utc).date()
        events = client.fetch_report_view_events(USAGE_WINDOW_DAYS, today)
        if events is None:
            raise GovernanceError(
                "USAGE_ACTIVITY_UNAVAILABLE",
                "Power BI did not return the activity log. Reading it needs a Fabric administrator, or a service principal allowed to use the read-only admin APIs.",
                403,
            )
        reports = aggregate_report_usage(events, self.settings.actor_hash_salt, today)
        payload = {"synced_at": datetime.now(timezone.utc).isoformat(), "window_days": USAGE_WINDOW_DAYS, "reports": reports}
        self.repo.save_usage(project_id, payload)
        self.repo.append_audit(actor, "USAGE_SYNCED", "project", project_id, correlation_id, {"reports_with_views": len(reports), "events": len(events)})
        return {"synced_at": payload["synced_at"], "window_days": USAGE_WINDOW_DAYS, "reports_with_views": len(reports), "view_events": len(events)}

    def _scored_usage(self, project_id: str, report_ids: list[str]) -> dict[str, UsageMetrics]:
        saved = self.repo.get_usage(project_id)
        if not saved:
            return {}
        seen = saved.get("reports") or {}
        cohort = [
            seen.get(rid.lower())
            or {"report_id": rid.lower(), "views_28d": 0, "unique_viewers_28d": 0, "days_since_last_view": None, "trend_ratio": 0.0}
            for rid in report_ids
        ]
        return score_cohort(cohort, complete_days=int(saved.get("window_days") or 0), join_rate=1.0)

    def _medallion_access(self, proj: MigrationProject) -> list[dict[str, Any]]:
        layers = [
            ("gold", [f"{proj.target_catalog}.{proj.target_schema}"] if proj.target_catalog and proj.target_schema else []),
            ("silver", proj.silver_locations),
            ("bronze", proj.bronze_locations),
        ]
        try:
            dbx = self._databricks_client(proj)
        except GovernanceError:
            dbx = None
        checks: list[dict[str, Any]] = []
        for layer, locations in layers:
            if not locations:
                checks.append({"layer": layer, "location": "", "ok": False, "message": f"No {layer.capitalize()} location is set for this project."})
            for location in locations:
                catalog, _, schema = location.partition(".")
                if dbx is None:
                    checks.append({"layer": layer, "location": location, "ok": False, "message": "No target Databricks account is configured."})
                    continue
                try:
                    found = len(dbx.list_tables(catalog, schema)) if schema else len(dbx.list_schemas(catalog))
                    unit = "table(s)" if schema else "schema(s)"
                    checks.append({"layer": layer, "location": location, "ok": True, "message": f"Readable: {found} {unit} visible."})
                except Exception as exc:
                    checks.append({"layer": layer, "location": location, "ok": False, "message": f"Not readable: {str(exc)[:160]}"})
        return checks

    def get_portfolio(self, project_id: str) -> dict[str, Any]:
        if not self.repo.get_project(project_id):
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        runs = self.repo.list_runs(project_id)
        return build_portfolio(
            project_id,
            self.repo.get_availability(project_id),
            runs,
            [record for run in runs for record in self.repo.list_validation_results(run.run_id)],
            self.repo.list_gold_builds(project_id),
        )

    def list_model_endpoints(self, project_id: str) -> list[dict[str, str]]:
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        dbx = self._databricks_client(proj)
        if dbx is None:
            raise GovernanceError("TARGET_ACCOUNT_REQUIRED", "No target Databricks account is configured for this project.", 400)
        try:
            return dbx.list_serving_endpoints()
        except Exception as exc:
            raise GovernanceError("MODEL_ENDPOINTS_UNAVAILABLE", f"Could not list model serving endpoints: {str(exc)[:200]}", 502) from exc

    def _live_source_workspace(self, proj: MigrationProject) -> str:
        if not proj.source_account_id:
            return ""
        try:
            row, _, _ = self._resolve_account(proj.source_account_id)
        except GovernanceError:
            return ""
        if row["plugin_id"] == "fabric_git":
            return ""
        return proj.source_workspace_name or proj.source_workspace_id

    def _databricks_client(self, proj: MigrationProject) -> LiveDatabricksClient | None:
        if not proj.target_account_id:
            return None
        _, cfg, sec = self._resolve_account(proj.target_account_id)
        return LiveDatabricksClient(cfg, sec, embed_credentials=self.settings.publish_embed_credentials)

    # --- Encrypted Account Vault & OAuth Device Flow ---
    def _present_account(self, row: dict[str, Any]) -> PlatformAccount:
        decrypted = self.vault.decrypt_dict(row.get("secrets_ciphertext") or "")
        return PlatformAccount(
            account_id=row["account_id"],
            name=row["name"],
            plugin_id=row["plugin_id"],
            auth_mode=row["auth_mode"],
            config=json.loads(row["config_json"]),
            masked_secrets={k: mask_secret(v) for k, v in decrypted.items()},
            last_test_status=row["last_test_status"],
            last_test_message=row["last_test_message"],
            owner=row["owner"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def list_accounts(self, plugin_id: str | None = None) -> list[PlatformAccount]:
        return [self._present_account(r) for r in self.repo.list_account_rows(plugin_id)]

    def save_account(
        self,
        *,
        account_id: str,
        name: str,
        plugin_id: str,
        auth_mode: str,
        config: dict[str, Any],
        secrets: dict[str, Any],
        actor: str,
        correlation_id: str,
    ) -> PlatformAccount:
        aid = account_id.strip() or f"acc_{plugin_id}_{uuid.uuid4().hex[:8]}"
        ciphertext = self.vault.encrypt_dict(secrets) if secrets else ""
        self.repo.save_account_row(
            account_id=aid,
            name=name.strip(),
            plugin_id=plugin_id.strip().lower(),
            auth_mode=auth_mode.strip(),
            config={k: v for k, v in config.items() if v is not None},
            secrets_ciphertext=ciphertext,
            owner=actor,
        )
        self.repo.append_audit(actor, "ACCOUNT_SAVED", "account", aid, correlation_id, {"plugin_id": plugin_id, "auth_mode": auth_mode})
        row = self.repo.get_account_row(aid)
        assert row is not None
        return self._present_account(row)

    def test_account(self, account_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        row, cfg, sec = self._resolve_account(account_id)
        status, message = test_account_connection(row["plugin_id"], row["auth_mode"], cfg, sec)
        self.repo.update_account_test(account_id, status, message)
        self.repo.append_audit(actor, "ACCOUNT_TESTED", "account", account_id, correlation_id, {"status": status})
        updated = self.repo.get_account_row(account_id)
        assert updated is not None
        return {"status": status, "message": message, "account": self._present_account(updated).model_dump(mode="json")}

    def delete_account(self, account_id: str, actor: str, correlation_id: str) -> None:
        self.repo.delete_account_row(account_id)
        self.repo.append_audit(actor, "ACCOUNT_DELETED", "account", account_id, correlation_id, {})

    def start_fabric_oauth(self, tenant_id: str = "organizations") -> dict[str, Any]:
        return start_fabric_device_login(tenant_id)

    def poll_fabric_oauth(self, flow_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        state = poll_fabric_device_login(flow_id)
        if state.get("status") == "succeeded":
            username = str(state.get("username") or "fabric_user")
            aid = "acc_msal_" + hashlib.sha256(username.lower().encode("utf-8")).hexdigest()[:12]
            saved = self.save_account(
                account_id=aid,
                name=f"Microsoft Fabric ({username})",
                plugin_id="fabric",
                auth_mode="oauth",
                config={"user": username, "tenant_id": state.get("tenant_id", "organizations")},
                secrets={
                    "access_token": state.get("access_token", ""),
                    "refresh_token": state.get("refresh_token", ""),
                },
                actor=actor,
                correlation_id=correlation_id,
            )
            self.repo.update_account_test(saved.account_id, "connected", f"Signed in as {username} via Microsoft OAuth.")
            return {"status": "succeeded", "username": username, "account": self._present_account(self.repo.get_account_row(saved.account_id)).model_dump(mode="json")}  # type: ignore[arg-type]
        return {"status": state.get("status", "pending"), "error": state.get("error", "")}

    def import_env_accounts(self, actor: str, correlation_id: str) -> dict[str, Any]:
        imported: list[PlatformAccount] = []
        if os.getenv("DATABRICKS_HOST"):
            imported.append(
                self.save_account(
                    account_id="acc_env_databricks",
                    name="Environment Databricks",
                    plugin_id="databricks",
                    auth_mode="pat" if os.getenv("DATABRICKS_TOKEN") else "oauth_m2m",
                    config={
                        "host": os.getenv("DATABRICKS_HOST", ""),
                        "http_path": os.getenv("DATABRICKS_HTTP_PATH", ""),
                        "catalog": os.getenv("DATABRICKS_CATALOG", "main"),
                        "schema": os.getenv("DATABRICKS_SCHEMA", "default"),
                        "staging_volume": os.getenv("DATABRICKS_STAGING_VOLUME", ""),
                        "client_id": os.getenv("DATABRICKS_CLIENT_ID", ""),
                    },
                    secrets={
                        "access_token": os.getenv("DATABRICKS_TOKEN", ""),
                        "client_secret": os.getenv("DATABRICKS_CLIENT_SECRET", ""),
                    },
                    actor=actor,
                    correlation_id=correlation_id,
                )
            )
        if os.getenv("FABRIC_TENANT_ID") or os.getenv("FABRIC_CLIENT_ID"):
            imported.append(
                self.save_account(
                    account_id="acc_env_fabric",
                    name="Environment Microsoft Fabric",
                    plugin_id="fabric",
                    auth_mode="service_principal",
                    config={
                        "tenant_id": os.getenv("FABRIC_TENANT_ID", ""),
                        "workspace_id": os.getenv("FABRIC_WORKSPACE_ID", ""),
                        "client_id": os.getenv("FABRIC_CLIENT_ID", ""),
                    },
                    secrets={"client_secret": os.getenv("FABRIC_CLIENT_SECRET", "")},
                    actor=actor,
                    correlation_id=correlation_id,
                )
            )
        return {"imported_count": len(imported), "accounts": [a.model_dump(mode="json") for a in imported]}

    def discover_endpoint_resources(
        self,
        plugin_id: str,
        resource_kind: str,
        account_id: str,
        parent_config: dict[str, Any],
    ) -> dict[str, Any]:
        row = self.repo.get_account_row(account_id) if account_id else None
        if not row:
            rows = self.repo.list_account_rows(plugin_id)
            row = rows[0] if rows else None
        if not row:
            return {
                "plugin_id": plugin_id,
                "resource_kind": resource_kind,
                "account_id": "",
                "options": [],
                "message": f"No saved {plugin_id.upper()} account found. Add one in Accounts & Settings first.",
            }
        acc_cfg = json.loads(row["config_json"])
        acc_sec = self.vault.decrypt_dict(row.get("secrets_ciphertext") or "")
        options, warning = discover_resources(
            plugin_id=plugin_id,
            resource_kind=resource_kind,
            account_config=acc_cfg,
            account_secrets=acc_sec,
            parent_config=parent_config,
        )
        return {
            "plugin_id": plugin_id,
            "resource_kind": resource_kind,
            "account_id": row["account_id"],
            "options": options,
            "message": warning,
        }

    # --- Projects ---
    def list_projects(self) -> list[MigrationProject]:
        return self.repo.list_projects()

    def create_project(
        self,
        name: str,
        source_mode: SourceMode,
        selection_mode: SelectionMode,
        target_catalog: str,
        target_schema: str,
        dim_date_table: str,
        actor: str,
        correlation_id: str,
        execution_mode: ExecutionMode = ExecutionMode.GENIE_TWO_WAVE,
        source_account_id: str = "",
        source_workspace_id: str = "",
        source_workspace_name: str = "",
        target_account_id: str = "",
        target_warehouse_path: str = "",
        staging_volume_path: str = "",
    ) -> MigrationProject:
        proj = MigrationProject(
            project_id=f"prj_{uuid.uuid4().hex[:8]}",
            name=name.strip(),
            execution_mode=execution_mode,
            source_mode=source_mode,
            selection_mode=selection_mode,
            source_account_id=source_account_id,
            source_workspace_id=source_workspace_id,
            source_workspace_name=source_workspace_name or source_workspace_id,
            target_account_id=target_account_id,
            target_catalog=target_catalog.strip(),
            target_schema=target_schema.strip(),
            target_warehouse_path=target_warehouse_path.strip(),
            staging_volume_path=staging_volume_path.strip(),
            dim_date_table=dim_date_table.strip() or self.settings.default_dim_date_table,
            created_by=actor,
            created_at=datetime.now(timezone.utc),
        )
        self.repo.create_project(proj)
        self.repo.append_audit(actor, "PROJECT_CREATED", "project", proj.project_id, correlation_id, {"name": proj.name})
        return proj

    def delete_project(self, project_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        """Deletes project DB records plus all local staged .pbit/.tmdl and exported release files."""
        run_ids = self.repo.delete_project(project_id)
        removed_paths: list[str] = []
        for rid in run_ids:
            for p in (
                Path(self.settings.staging_root) / "runs" / rid,
                Path(self.settings.release_git_dir) / "release" / f"migration-{rid}",
            ):
                if p.exists():
                    shutil.rmtree(p, ignore_errors=True)
                    removed_paths.append(str(p))
        self.repo.append_audit(
            actor,
            "PROJECT_DELETED",
            "project",
            project_id,
            correlation_id,
            {"deleted_runs": run_ids, "removed_paths": removed_paths},
        )
        return {"status": "deleted", "project_id": project_id, "deleted_runs": run_ids, "removed_paths": removed_paths}

    def update_project_configuration(
        self,
        project_id: str,
        body: dict[str, Any],
        actor: str,
        correlation_id: str,
    ) -> MigrationProject:
        updated = self.repo.update_project_config(
            project_id,
            execution_mode=ExecutionMode(body["execution_mode"]) if body.get("execution_mode") else None,
            source_mode=SourceMode(body["source_mode"]) if body.get("source_mode") else None,
            selection_mode=SelectionMode(body["selection_mode"]) if body.get("selection_mode") else None,
            source_account_id=body.get("source_account_id"),
            source_workspace_id=body.get("source_workspace_id"),
            source_workspace_name=body.get("source_workspace_name") or body.get("source_workspace_id"),
            target_account_id=body.get("target_account_id"),
            target_catalog=body.get("target_catalog"),
            target_schema=body.get("target_schema"),
            target_warehouse_path=body.get("target_warehouse_path"),
            staging_volume_path=body.get("staging_volume_path"),
            dim_date_table=body.get("dim_date_table"),
            silver_locations=parse_locations(body["silver_locations"]) if "silver_locations" in body else None,
            bronze_locations=parse_locations(body["bronze_locations"]) if "bronze_locations" in body else None,
            agent_model_endpoint=str(body["agent_model_endpoint"]).strip() if "agent_model_endpoint" in body else None,
        )
        if not updated:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        self.repo.append_audit(
            actor,
            "PROJECT_WORKSPACES_CONFIGURED",
            "project",
            project_id,
            correlation_id,
            {
                "source_account_id": updated.source_account_id,
                "source_workspace_id": updated.source_workspace_id,
                "target_account_id": updated.target_account_id,
                "target": f"{updated.target_catalog}.{updated.target_schema}",
            },
        )
        return updated

    # --- LIVE Discovery & Clean-Data Pre-Flight ---
    def _fetch_live_model_and_layout(
        self,
        proj: MigrationProject,
        model_id: str,
        model_name: str,
        report_id: str,
        report_name: str,
    ) -> tuple[ModelBundle, LayoutBundle]:
        kind, client, cfg = self._source_client(proj)
        ws_id = proj.source_workspace_id
        m_bundle = self._fetch_model_cached(proj, kind, client, cfg, model_id, model_name)
        if kind == "fabric_git":
            git_ext = FabricGitExtractor(cfg["local_repo_path"])
            return m_bundle, git_ext.fetch_report_layout(ws_id, report_id)
        assert isinstance(client, LiveFabricClient)
        l_bundle = client.fetch_report_layout(ws_id, report_id, report_name, model_id)
        return m_bundle, l_bundle

    def evaluate_preflight(self, project_id: str) -> dict[str, Any]:
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        if not proj.source_workspace_id:
            raise GovernanceError("SOURCE_WORKSPACE_REQUIRED", "Select a Source Fabric Workspace in Step 2 first.", 400)

        kind, client, cfg = self._source_client(proj)
        ws_id = proj.source_workspace_id

        try:
            raw_models = client.list_semantic_models(ws_id)
            raw_reports = client.list_reports(ws_id)
        except Exception as exc:
            raise GovernanceError("SOURCE_DISCOVERY_FAILED", f"Failed to inspect workspace '{ws_id}': {exc}", 502) from exc

        model_lookup = {m["model_id"]: m for m in raw_models}
        overrides = self.repo.get_report_overrides(project_id)
        sanitizer = CleanDataSanitizer(dim_date_table=proj.dim_date_table)

        # Optionally inspect target Unity Catalog tables to auto-seed real TableMappingRules
        uc_tables_by_name: dict[str, dict[str, Any]] = {}
        try:
            dbx = self._databricks_client(proj)
            if dbx and proj.target_catalog and proj.target_schema:
                for t in dbx.list_tables(proj.target_catalog, proj.target_schema):
                    uc_tables_by_name[str(t.get("name", "")).lower()] = t
        except Exception:
            pass

        existing_mappings = self.repo.get_mappings(project_id)
        discovered_mappings: dict[tuple[str, str], TableMappingRule] = {
            (m.source_model_id, m.pbi_table): m for m in existing_mappings
        }

        models_out: list[SemanticModelInfo] = []
        sanitized_models_cache: dict[str, ModelBundle] = {}

        for m in raw_models:
            mid = m["model_id"]
            tables: list[str] = []
            measure_count = 0
            rls_roles: list[str] = []
            has_m = False
            local_date_cnt = 0

            # Pull real model definition for Git mirror (fast/local); for live Fabric API inspect lightweight first
            if kind == "fabric_git":
                try:
                    mb = FabricGitExtractor(cfg["local_repo_path"]).fetch_model(ws_id, mid)
                    sanitized_models_cache[mid] = mb
                    for tbl in mb.tmsl_bim.get("model", {}).get("tables", []):
                        tname = str(tbl.get("name") or "")
                        tables.append(tname)
                        measure_count += len(tbl.get("measures") or [])
                        if tname.startswith("LocalDateTable_"):
                            local_date_cnt += 1
                        elif tname and (mid, tname) not in discovered_mappings:
                            matched_uc = uc_tables_by_name.get(tname.lower())
                            discovered_mappings[(mid, tname)] = TableMappingRule(
                                source_model_id=mid,
                                pbi_table=tname,
                                uc_catalog=proj.target_catalog,
                                uc_schema=proj.target_schema,
                                uc_table=matched_uc["name"] if matched_uc else slugify(tname),
                                uc_verified=matched_uc is not None,
                                has_uc_comments=bool((matched_uc or {}).get("comment")),
                                has_pk_fk=bool((matched_uc or {}).get("table_constraints")),
                                match_method="exact_name" if matched_uc else "name_guess",
                                confidence=1.0 if matched_uc else 0.3,
                                approval_status="approved" if matched_uc else "pending",
                                decided_by="rule: exact name match" if matched_uc else "",
                            )
                    rls_roles = [r.get("name", "") for r in mb.tmsl_bim.get("model", {}).get("roles", [])]
                except Exception:
                    pass

            models_out.append(
                SemanticModelInfo(
                    model_id=mid,
                    workspace_id=ws_id,
                    name=m["name"],
                    storage_mode="Fabric",
                    tables=tables,
                    measure_count=measure_count,
                    rls_roles=rls_roles,
                    has_m_transforms=has_m,
                    local_date_table_count=local_date_cnt,
                )
            )

        if discovered_mappings:
            self.repo.save_mappings(project_id, list(discovered_mappings.values()))

        reports_out: list[ReportInfo] = []
        gold_stubs: list[dict[str, str]] = []

        models_by_slug = {slugify(m["name"]): m["model_id"] for m in raw_models if m.get("name")}
        usage_by_report = self._scored_usage(project_id, [r["report_id"] for r in raw_reports])
        for rep in raw_reports:
            rid = rep["report_id"]
            mid = rep.get("model_id") or models_by_slug.get(slugify(rep.get("name") or "")) or (raw_models[0]["model_id"] if raw_models else "")
            m_name = model_lookup.get(mid, {}).get("name") or mid or "Unbound Model"
            ov = overrides.get(rid, {"retired": False, "gold_view_resolved": False})
            rep_type = rep.get("report_type", "PowerBIReport")

            findings: list[SanitizationFinding] = []
            readiness = ReadinessState.READY
            layout_fmt = LayoutFormat.PBIR_LEGACY
            visual_count = 0
            page_count = 1

            if rep_type != "PowerBIReport":
                readiness = ReadinessState.UNSUPPORTED
                layout_fmt = LayoutFormat.UNSUPPORTED
                findings.append(
                    SanitizationFinding(
                        code="PAGINATED_REPORT_UNSUPPORTED",
                        severity="blocker",
                        message=f"Report type '{rep_type}' is unsupported by Genie Code /importBI.",
                    )
                )
            elif kind == "fabric_git" and mid in sanitized_models_cache:
                try:
                    lb = FabricGitExtractor(cfg["local_repo_path"]).fetch_report_layout(ws_id, rid)
                    layout_fmt = LayoutFormat(lb.layout_format)
                    if lb.report_json:
                        secs = lb.report_json.get("sections") or []
                        page_count = max(1, len(secs))
                        visual_count = sum(len(s.get("visualContainers") or []) for s in secs)
                    mb = sanitized_models_cache[mid]
                    resolved = set(mb.m_expressions.keys()) if ov["gold_view_resolved"] else set()
                    san = sanitizer.sanitize(mb, lb, views_28d=1, criticality=0.8, gold_view_resolved_tables=resolved)
                    readiness = san.readiness
                    findings = san.findings
                    for tbl, sql in san.gold_view_stubs.items():
                        gold_stubs.append({"report_id": rid, "report_name": rep["name"], "table_name": tbl, "sql_stub": sql})
                except Exception as exc:
                    readiness = ReadinessState.NEEDS_REVIEW
                    findings.append(SanitizationFinding(code="INSPECT_WARN", severity="warning", message=str(exc)))
            else:
                findings.append(
                    SanitizationFinding(
                        code="LIVE_FABRIC_DISCOVERED",
                        severity="info",
                        message="Live report discovered from Microsoft Fabric. Full TMDL/TMSL & layout extraction runs when staging Wave 1 & Wave 2.",
                    )
                )

            report_usage = usage_by_report.get(rid.lower())
            if report_usage is not None and report_usage.views_28d == 0 and readiness == ReadinessState.READY:
                readiness = ReadinessState.RETIRE_CANDIDATE
                findings.append(
                    SanitizationFinding(
                        code="ZERO_USAGE_RETIRE_CANDIDATE",
                        severity="info",
                        message="No views in the last 28 days — consider retiring this report instead of migrating it.",
                    )
                )

            reports_out.append(
                ReportInfo(
                    report_id=rid,
                    workspace_id=ws_id,
                    workspace_name=proj.source_workspace_name or ws_id,
                    name=rep["name"],
                    model_id=mid,
                    model_name=m_name,
                    owner=proj.created_by,
                    layout_format=layout_fmt,
                    visual_count=visual_count,
                    page_count=page_count,
                    readiness=readiness,
                    retired=bool(ov["retired"]),
                    usage=report_usage or UsageMetrics(confidence="None", review_tier=2),
                    findings=findings,
                )
            )

        summary = {
            "total_reports": len(reports_out),
            "ready": sum(1 for r in reports_out if r.readiness == ReadinessState.READY and not r.retired),
            "needs_gold_view": sum(1 for r in reports_out if r.readiness == ReadinessState.NEEDS_GOLD_VIEW),
            "needs_review": sum(1 for r in reports_out if r.readiness == ReadinessState.NEEDS_REVIEW),
            "retired_or_unused": sum(1 for r in reports_out if r.retired),
            "shared_models": len({r.model_id for r in reports_out if r.model_id and not r.retired}),
        }
        return {
            "project": proj.model_dump(mode="json"),
            "summary": summary,
            "reports": [r.model_dump(mode="json") for r in reports_out],
            "models": [m.model_dump(mode="json") for m in models_out],
            "gold_view_stubs": gold_stubs,
        }

    def toggle_report_override(
        self,
        project_id: str,
        report_id: str,
        retired: bool | None,
        gold_view_resolved: bool | None,
        actor: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        self.repo.set_report_override(project_id, report_id, retired=retired, gold_view_resolved=gold_view_resolved)
        self.repo.append_audit(
            actor,
            "REPORT_OVERRIDE_UPDATED",
            "report",
            report_id,
            correlation_id,
            {"project_id": project_id, "retired": retired, "gold_view_resolved": gold_view_resolved},
        )
        return self.evaluate_preflight(project_id)

    def get_saved_availability(self, project_id: str) -> dict[str, Any] | None:
        return self.repo.get_availability(project_id)

    def get_availability_progress(self, project_id: str) -> dict[str, Any]:
        with self._availability_progress_lock:
            prog = self._availability_progress.get(project_id)
            if prog:
                return dict(prog)
        saved = self.repo.get_availability(project_id)
        if saved:
            return {
                "project_id": project_id,
                "status": "ready",
                "percent": 100,
                "stage": f"Loaded saved availability ({saved.get('summary', {}).get('total_checked', 0)} report(s)).",
                "completed_reports": saved.get("summary", {}).get("total_checked", 0),
                "total_reports": saved.get("summary", {}).get("total_checked", 0),
                "result": saved,
            }
        return {
            "project_id": project_id,
            "status": "idle",
            "percent": 0,
            "stage": "Not scanned yet.",
            "completed_reports": 0,
            "total_reports": 0,
            "result": None,
        }

    def start_availability_scan_async(
        self,
        project_id: str,
        report_ids: list[str] | None = None,
        scope: str = "schema",
    ) -> dict[str, Any]:
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)

        init_prog = {
            "project_id": project_id,
            "status": "scanning",
            "percent": 5,
            "stage": "Starting Unity Catalog & Fabric availability scan…",
            "completed_reports": 0,
            "total_reports": len(report_ids) if report_ids else 0,
            "result": None,
            "error": None,
        }
        with self._availability_progress_lock:
            self._availability_progress[project_id] = init_prog

        def _bg() -> None:
            try:
                res = self.check_data_availability(
                    project_id=project_id,
                    report_ids=report_ids,
                    scope=scope,
                    _track_progress=True,
                )
                with self._availability_progress_lock:
                    self._availability_progress[project_id] = {
                        "project_id": project_id,
                        "status": "ready",
                        "percent": 100,
                        "stage": f"Scan complete — {res['summary']['ready']} Ready, {res['summary']['missing_columns'] + res['summary']['missing_tables']} Blocked.",
                        "completed_reports": res["summary"]["total_checked"],
                        "total_reports": res["summary"]["total_checked"],
                        "result": res,
                        "error": None,
                    }
            except Exception as exc:
                with self._availability_progress_lock:
                    self._availability_progress[project_id] = {
                        "project_id": project_id,
                        "status": "failed",
                        "percent": 100,
                        "stage": f"Scan failed: {exc}",
                        "completed_reports": 0,
                        "total_reports": 0,
                        "result": None,
                        "error": str(exc),
                    }

        threading.Thread(target=_bg, daemon=True).start()
        return init_prog

    def _update_avail_progress(self, project_id: str, **fields: Any) -> None:
        with self._availability_progress_lock:
            cur = self._availability_progress.setdefault(project_id, {"project_id": project_id, "status": "scanning"})
            cur.update(fields)

    def _persisted_availability_map(self, project_id: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        saved = self.repo.get_availability(project_id)
        if saved and isinstance(saved.get("reports"), list):
            for r in saved["reports"]:
                if r.get("report_id"):
                    out[str(r["report_id"])] = r
        out.update(self._availability_cache.get(project_id, {}))
        return out

    def check_data_availability(
        self,
        project_id: str,
        report_ids: list[str] | None = None,
        scope: str = "schema",
        _track_progress: bool = False,
    ) -> dict[str, Any]:
        """
        Live Table & Column Availability Advisor:
        Inspects each selected report's Power BI semantic model tables & columns and checks
        their availability against Databricks Unity Catalog:
          - scope='schema': checks only `target_catalog.target_schema`
          - scope='catalog': scans ALL accessible schemas in `target_catalog`
        Returns per-report availability status (`ready` | `missing_columns` | `missing_tables` | `error`)
        plus a complete table-by-table and column-by-column breakdown.
        """
        from migration_factory.packager.metric_view_builder import (
            _camel_to_snake,
            _norm_key,
        )

        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)

        scan_scope = "catalog" if str(scope or "").lower() == "catalog" else "schema"
        kind, client, cfg = self._source_client(proj)
        ws_id = proj.source_workspace_id or "default"
        raw_models = client.list_semantic_models(ws_id)
        raw_reports = client.list_reports(ws_id)
        model_lookup = {m["model_id"]: m for m in raw_models}
        models_by_slug = {slugify(m["name"]): m["model_id"] for m in raw_models if m.get("name")}

        selected_set = set(report_ids) if report_ids else None
        target_reports = [r for r in raw_reports if selected_set is None or r["report_id"] in selected_set]

        # Fetch UC tables & columns for either the target schema or the full catalog
        if _track_progress:
            self._update_avail_progress(
                project_id,
                percent=15,
                total_reports=len(target_reports),
                stage=f"Scanning Databricks {'full catalog ' + proj.target_catalog if scan_scope == 'catalog' else proj.target_catalog + '.' + proj.target_schema}…",
            )
        dbx = self._databricks_client(proj)
        uc_catalog_map: dict[str, dict[str, list[tuple[str, str]]]] = {}
        uc_metadata: dict[str, dict[str, dict[str, Any]]] = {}
        metadata_source = ""
        dbx_error: str | None = None
        if dbx and proj.target_catalog and (scan_scope == "catalog" or proj.target_schema):
            try:
                described = dbx.describe_catalog_metadata(
                    proj.target_catalog, "" if scan_scope == "catalog" else proj.target_schema, warehouse_http_path=proj.target_warehouse_path
                )
                if isinstance(described, dict) and isinstance(described.get("schemas"), dict) and described["schemas"]:
                    uc_metadata = described["schemas"]
                    metadata_source = str(described.get("source") or "")
                    uc_catalog_map = {
                        sch: {
                            tname: [(str(c["name"]), str(c.get("full_data_type") or c.get("data_type") or "STRING").upper()) for c in table.get("columns") or []]
                            for tname, table in tables.items()
                        }
                        for sch, tables in uc_metadata.items()
                    }
                elif scan_scope == "catalog":
                    uc_catalog_map = dbx.list_catalog_table_columns(proj.target_catalog)
                else:
                    uc_catalog_map = {
                        proj.target_schema: dbx.list_schema_table_columns(proj.target_catalog, proj.target_schema)
                    }
            except Exception as exc:
                dbx_error = str(exc)
            uc_catalog_map.pop(HISTORY_SCHEMA, None)
            uc_metadata.pop(HISTORY_SCHEMA, None)
        elif not dbx:
            dbx_error = "No target Databricks account configured for this project."

        schema_indexes: dict[str, tuple[dict[str, str], dict[str, str]]] = {}
        total_uc_tables = 0
        for sch_name, tbl_map in uc_catalog_map.items():
            tnames = list(tbl_map.keys())
            total_uc_tables += len(tnames)
            schema_indexes[sch_name] = (
                {t.lower(): t for t in tnames},
                {_norm_key(t): t for t in tnames},
            )

        mappings_by_key: dict[tuple[str, str], TableMappingRule] = {
            (m.source_model_id, m.pbi_table.lower()): m for m in self.repo.get_mappings(project_id) if m.approval_status == "approved"
        }
        mappings_by_table: dict[str, TableMappingRule] = {
            m.pbi_table.lower(): m for m in self.repo.get_mappings(project_id) if not m.model_scoped and m.approval_status == "approved"
        }

        def _match_in_schema(sch_name: str, mid: str, pbi_tbl: str) -> tuple[str | None, dict[str, str]]:
            rule = mappings_by_key.get((mid, pbi_tbl.lower())) or mappings_by_table.get(pbi_tbl.lower())
            renames = dict(rule.column_renames) if rule and rule.column_renames else {}
            by_ex, by_nm = schema_indexes.get(sch_name, ({}, {}))
            if rule and rule.uc_table and (not rule.uc_schema or rule.uc_schema.lower() == sch_name.lower()):
                cand = by_ex.get(rule.uc_table.lower()) or by_nm.get(_norm_key(rule.uc_table))
                if cand:
                    return cand, renames
            hit = by_ex.get(pbi_tbl.lower()) or by_ex.get(_camel_to_snake(pbi_tbl)) or by_nm.get(_norm_key(pbi_tbl))
            return hit, renames

        def _pick_best_schema(mid: str, rname: str, pbi_table_names: list[str]) -> str:
            if not uc_catalog_map:
                return proj.target_schema
            if scan_scope == "schema" or len(uc_catalog_map) == 1:
                return next(iter(uc_catalog_map.keys()))
            r_slug = slugify(rname)
            best_sch = proj.target_schema if proj.target_schema in uc_catalog_map else next(iter(uc_catalog_map.keys()))
            best_score: tuple[int, int, int] = (-1, -1, -1)
            for sch_name in uc_catalog_map:
                hits = sum(1 for tn in pbi_table_names if _match_in_schema(sch_name, mid, tn)[0] is not None)
                slug_bonus = 1 if slugify(sch_name) == r_slug else 0
                pref_bonus = 1 if sch_name == proj.target_schema else 0
                score = (hits, slug_bonus, pref_bonus)
                if score > best_score:
                    best_score = score
                    best_sch = sch_name
            return best_sch

        def _match_uc_tbl(mid: str, pbi_tbl: str, preferred_schema: str) -> tuple[str | None, str | None, dict[str, str]]:
            # 1. Check preferred schema first
            hit, renames = _match_in_schema(preferred_schema, mid, pbi_tbl)
            if hit:
                return preferred_schema, hit, renames
            # 2. In full-catalog mode, check all other schemas in the catalog
            if scan_scope == "catalog":
                for sch_name in uc_catalog_map:
                    if sch_name == preferred_schema:
                        continue
                    h2, r2 = _match_in_schema(sch_name, mid, pbi_tbl)
                    if h2:
                        return sch_name, h2, r2
            return None, None, renames

        def _match_uc_col(pbi_col: str, uc_cols: list[tuple[str, str]], renames: dict[str, str]) -> tuple[str, str] | None:
            mapped_name = renames.get(pbi_col) or renames.get(pbi_col.lower()) or pbi_col
            by_ex = {c.lower(): (c, t) for c, t in uc_cols}
            if mapped_name.lower() in by_ex:
                return by_ex[mapped_name.lower()]
            snake = _camel_to_snake(mapped_name)
            if snake in by_ex:
                return by_ex[snake]
            by_nm = {_norm_key(c): (c, t) for c, t in uc_cols}
            spelled_out = mapped_name.replace("%", " pct ")
            for candidate in (mapped_name, spelled_out, f"col_{mapped_name}", f"col_{spelled_out}"):
                if _norm_key(candidate) in by_nm:
                    return by_nm[_norm_key(candidate)]
            return None

        # Pre-fetch each unique semantic model ONCE in parallel (skip slow Report/Layout downloads!)
        unique_models: dict[str, str] = {}
        report_model_map: dict[str, tuple[str, str]] = {}
        for rep in target_reports:
            rid = rep["report_id"]
            rname = str(rep.get("name") or rid)
            mid = rep.get("model_id") or models_by_slug.get(slugify(rname)) or (raw_models[0]["model_id"] if raw_models else "")
            m_name = str(model_lookup.get(mid, {}).get("name") or mid or "Unbound Model")
            report_model_map[rid] = (mid, m_name)
            if mid and mid not in unique_models:
                unique_models[mid] = m_name

        fetched_models: dict[str, tuple[ModelBundle | None, str | None]] = {}
        if not dbx_error and unique_models:
            done_models = 0
            total_models = len(unique_models)
            model_lock = threading.Lock()
            if _track_progress:
                self._update_avail_progress(
                    project_id,
                    percent=35,
                    stage=f"Inspecting {total_models} Power BI semantic model(s) across {len(target_reports)} report(s)…",
                )

            def _load_model(pair: tuple[str, str]) -> tuple[str, ModelBundle | None, str | None]:
                nonlocal done_models
                m_id, m_nm = pair
                try:
                    mb = self._fetch_model_cached(proj, kind, client, cfg, m_id, m_nm)
                    res_m = (m_id, mb, None)
                except Exception as exc:
                    res_m = (m_id, None, str(exc)[:260])
                if _track_progress:
                    with model_lock:
                        done_models += 1
                        pct = min(92, 35 + int(55 * done_models / max(1, total_models)))
                        self._update_avail_progress(
                            project_id,
                            percent=pct,
                            completed_reports=min(len(target_reports), done_models),
                            stage=f"Inspected {done_models}/{total_models} semantic model(s) ({m_nm})…",
                        )
                return res_m

            items_m = list(unique_models.items())
            if len(items_m) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(items_m))) as pool:
                    for m_id, mb, merr in pool.map(_load_model, items_m):
                        fetched_models[m_id] = (mb, merr)
            else:
                m_id, mb, merr = _load_model(items_m[0])
                fetched_models[m_id] = (mb, merr)

        fetched_layouts: dict[str, LayoutBundle | None] = {}
        if not dbx_error and target_reports:
            if _track_progress:
                self._update_avail_progress(project_id, percent=93, stage=f"Reading which tables and columns {len(target_reports)} report(s) use…")

            def _load_layout(rep_row: dict[str, Any]) -> tuple[str, LayoutBundle | None]:
                r_id = rep_row["report_id"]
                try:
                    return r_id, self._fetch_layout_cached(proj, kind, client, cfg, r_id, str(rep_row.get("name") or r_id), report_model_map[r_id][0])
                except Exception:
                    return r_id, None

            with ThreadPoolExecutor(max_workers=min(4, len(target_reports))) as pool:
                for r_id, lb in pool.map(_load_layout, target_reports):
                    fetched_layouts[r_id] = lb

        def _inspect_one(rep: dict[str, Any]) -> dict[str, Any]:
            rid = rep["report_id"]
            rname = str(rep.get("name") or rid)
            mid, m_name = report_model_map[rid]

            if dbx_error:
                return {
                    "report_id": rid,
                    "report_name": rname,
                    "model_id": mid,
                    "model_name": m_name,
                    "status": "error",
                    "can_proceed": False,
                    "total_tables": 0,
                    "available_tables": 0,
                    "missing_tables": 0,
                    "total_columns": 0,
                    "available_columns": 0,
                    "missing_columns": 0,
                    "error": dbx_error,
                    "tables": [],
                }

            try:
                mb, merr = fetched_models.get(mid, (None, "No semantic model bound to this report."))
                if merr or mb is None:
                    raise RuntimeError(merr or "Failed to load semantic model definition.")
                model_node = mb.tmsl_bim.get("model") or {}
                rels = model_node.get("relationships") or []
                rel_tables = {
                    str(r.get("fromTable") or "").lower() for r in rels
                } | {
                    str(r.get("toTable") or "").lower() for r in rels
                }

                layout = fetched_layouts.get(rid)
                usage = report_field_usage(layout.report_json, layout.pbir_parts, model_node) if layout else None
                unused_tables: list[str] = []
                cand_pbi_tables = [
                    str(t.get("name") or "").strip()
                    for t in (model_node.get("tables") or [])
                    if str(t.get("name") or "").strip()
                    and not str(t.get("name") or "").startswith(("LocalDateTable_", "DateTableTemplate_"))
                    and (usage is None or str(t.get("name") or "").strip() in usage)
                ]
                preferred_schema = _pick_best_schema(mid, rname, cand_pbi_tables)

                table_reports: list[dict[str, Any]] = []
                total_tables = 0
                avail_tables = 0
                total_cols = 0
                avail_cols = 0

                for tbl in model_node.get("tables") or []:
                    tname = str(tbl.get("name") or "").strip()
                    if not tname or tname.startswith(("LocalDateTable_", "DateTableTemplate_")):
                        continue

                    part_types = {str((p.get("source") or {}).get("type") or "").lower() for p in (tbl.get("partitions") or [])}
                    is_param_only = bool(part_types) and part_types == {"calculated"} and tname.lower() not in rel_tables

                    if usage is not None and tname not in usage:
                        unused_tables.append(tname)
                        continue
                    raw_cols = [
                        c
                        for c in (tbl.get("columns") or [])
                        if str(c.get("name") or "").strip()
                        and not str(c.get("name") or "").startswith("RowNumber")
                        and str(c.get("type") or "").lower() != "rownumber"
                    ]
                    needed_cols = raw_cols if usage is None else [c for c in raw_cols if str(c.get("name") or "").strip() in usage[tname]]
                    # Skip disconnected parameter-only tables that aren't in Databricks (e.g. What-If slider tables)
                    matched_sch, matched_tbl, renames = _match_uc_tbl(mid, tname, preferred_schema)
                    if (is_param_only or not raw_cols) and not matched_tbl:
                        continue

                    uc_cols = uc_catalog_map.get(matched_sch or "", {}).get(matched_tbl or "", []) if matched_tbl else []
                    col_rows: list[dict[str, Any]] = []
                    t_avail_cols = 0
                    for c in needed_cols:
                        cname = str(c.get("name") or "").strip()
                        is_calc_col = str(c.get("type") or "").lower() in ("calculated", "calculatedtablecolumn")
                        mc = _match_uc_col(cname, uc_cols, renames) if matched_tbl else None
                        if mc:
                            t_avail_cols += 1
                            type_status, type_reason = compare_powerbi_type(str(c.get("dataType") or ""), mc[1])
                            col_rows.append(
                                {
                                    "pbi_column": cname,
                                    "dbx_column": mc[0],
                                    "data_type": mc[1],
                                    "pbi_data_type": str(c.get("dataType") or ""),
                                    "type_check": type_status,
                                    "type_reason": type_reason,
                                    **_column_metadata(uc_metadata, matched_sch, matched_tbl, mc[0]),
                                    "available": True,
                                    "is_calculated": is_calc_col,
                                }
                            )
                        else:
                            col_rows.append(
                                {
                                    "pbi_column": cname,
                                    "dbx_column": None,
                                    "data_type": "MISSING",
                                    "available": False,
                                    "is_calculated": is_calc_col,
                                }
                            )

                    t_total_cols = len(col_rows)
                    t_missing_cols = t_total_cols - t_avail_cols
                    total_tables += 1
                    total_cols += t_total_cols
                    avail_cols += t_avail_cols

                    if not matched_tbl:
                        t_status = "missing"
                    elif t_missing_cols > 0:
                        avail_tables += 1
                        t_status = "partial"
                    else:
                        avail_tables += 1
                        t_status = "available"

                    table_meta = ((uc_metadata.get(matched_sch or "") or {}).get(matched_tbl or "") or {}) if matched_tbl else {}
                    table_reports.append(
                        {
                            "pbi_table": tname,
                            "dbx_schema": matched_sch,
                            "dbx_table": matched_tbl,
                            "table_comment": table_meta.get("comment"),
                            "table_tags": table_meta.get("tags") or {},
                            "table_type": table_meta.get("table_type"),
                            "last_altered": table_meta.get("last_altered"),
                            "status": t_status,
                            "total_columns": t_total_cols,
                            "available_columns": t_avail_cols,
                            "missing_columns": t_missing_cols,
                            "columns": col_rows,
                        }
                    )

                # Sort missing tables first, then partial, then available
                rank = {"missing": 0, "partial": 1, "available": 2}
                table_reports.sort(key=lambda x: (rank.get(x["status"], 9), x["pbi_table"].lower()))

                missing_tables = total_tables - avail_tables
                missing_cols = total_cols - avail_cols
                if missing_tables > 0:
                    r_status = "missing_tables"
                    can_proceed = False
                elif missing_cols > 0:
                    r_status = "missing_columns"
                    can_proceed = False
                else:
                    r_status = "ready"
                    can_proceed = total_tables > 0

                return {
                    "report_id": rid,
                    "report_name": rname,
                    "model_id": mid,
                    "model_name": m_name,
                    "type_mismatches": [
                        {"table": t["pbi_table"], "column": c["pbi_column"], "pbi_type": c.get("pbi_data_type"), "databricks_type": c["data_type"], "reason": c.get("type_reason")}
                        for t in table_reports
                        for c in t["columns"]
                        if c.get("type_check") == TYPE_INCOMPATIBLE
                    ],
                    "matched_schema": preferred_schema if avail_tables > 0 else None,
                    "status": r_status,
                    "can_proceed": can_proceed,
                    "total_tables": total_tables,
                    "available_tables": avail_tables,
                    "missing_tables": missing_tables,
                    "total_columns": total_cols,
                    "available_columns": avail_cols,
                    "missing_columns": missing_cols,
                    "error": None,
                    "tables": table_reports,
                    "check_scope": "model" if usage is None else "report",
                    "unused_tables": sorted(unused_tables, key=str.lower),
                }
            except Exception as exc:
                return {
                    "report_id": rid,
                    "report_name": rname,
                    "model_id": mid,
                    "model_name": m_name,
                    "status": "error",
                    "can_proceed": False,
                    "total_tables": 0,
                    "available_tables": 0,
                    "missing_tables": 0,
                    "total_columns": 0,
                    "available_columns": 0,
                    "missing_columns": 0,
                    "error": str(exc)[:260],
                    "tables": [],
                }

        base_tables, medallion_errors = self._load_base_tables(dbx, proj)
        layers_configured = bool(proj.silver_locations or proj.bronze_locations)
        inspected = [_inspect_one(r) for r in target_reports]
        self._attach_data_quality(dbx, proj, inspected)
        report_results = [triage_report(r, base_tables, layers_configured) for r in inspected]
        label_by_report = self._attach_migration_flags(client, ws_id, report_results, fetched_models)

        # Merge into persisted per-project availability so single-report re-checks keep other reports intact
        proj_cache = self._availability_cache.setdefault(project_id, {})
        prev_saved = self.repo.get_availability(project_id)
        merged_by_id: dict[str, dict[str, Any]] = {}
        if selected_set is not None and prev_saved and prev_saved.get("scope") == scan_scope:
            for prev_r in prev_saved.get("reports") or []:
                if prev_r.get("report_id"):
                    merged_by_id[str(prev_r["report_id"])] = prev_r
        for rr in report_results:
            proj_cache[rr["report_id"]] = rr
            merged_by_id[rr["report_id"]] = rr
        final_reports = list(merged_by_id.values())

        summary = {
            "total_checked": len(final_reports),
            "ready": sum(1 for r in final_reports if r["status"] == "ready"),
            "missing_columns": sum(1 for r in final_reports if r["status"] == "missing_columns"),
            "missing_tables": sum(1 for r in final_reports if r["status"] == "missing_tables"),
            "errors": sum(1 for r in final_reports if r["status"] == "error"),
            **summarise_verdicts(final_reports),
        }
        payload = {
            "project_id": project_id,
            "scope": scan_scope,
            "target_catalog": proj.target_catalog,
            "target_schema": proj.target_schema,
            "schemas_scanned": sorted(uc_catalog_map.keys()),
            "metadata_source": metadata_source or "unity_catalog_rest",
            "available_uc_tables": {sch: sorted(tbls.keys()) for sch, tbls in uc_catalog_map.items()},
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "schema_table_count": total_uc_tables,
            "dbx_error": dbx_error,
            "sensitivity_label_scan": "checked" if label_by_report is not None else "unavailable",
            "medallion_configured": layers_configured,
            "medallion_errors": medallion_errors,
            "semantic_models": semantic_model_view(final_reports),
            "remediation_impact": remediation_impact(final_reports),
            "etl_checklist": build_etl_checklist(final_reports),
            "amber_groups": build_amber_groups(final_reports),
            "summary": summary,
            "reports": final_reports,
        }
        self.repo.save_availability(project_id, payload)
        history_payload = {k: v for k, v in payload.items() if k != "available_uc_tables"}
        self._record_history(
            proj,
            lambda sink: sink.record_scan(project_id, "data_availability", scan_scope, history_payload) or sink.record_readiness(project_id, final_reports),
        )
        return payload

    def _attach_data_quality(self, dbx: LiveDatabricksClient | None, proj: MigrationProject, reports: list[dict[str, Any]]) -> None:
        fqns = sorted(
            {
                f"{proj.target_catalog}.{t['dbx_schema']}.{t['dbx_table']}"
                for r in reports
                for t in r.get("tables") or []
                if t.get("dbx_table") and t.get("dbx_schema")
            }
        )
        stats: dict[str, dict[str, Any]] = {}
        if dbx and fqns:
            try:
                result = dbx.check_table_data(fqns, warehouse_http_path=proj.target_warehouse_path)
                stats = {k: v for k, v in result.items() if isinstance(v, dict)} if isinstance(result, dict) else {}
            except Exception as exc:
                stats = {fqn: {"row_status": "unknown", "has_rows": None, "last_altered": None, "error": str(exc)[:200]} for fqn in fqns}
        max_age_days = self.settings.freshness_max_age_days
        now = datetime.now(timezone.utc)
        for report in reports:
            counts = {"has_rows": 0, "empty": 0, "unknown": 0}
            stale = 0
            for table in report.get("tables") or []:
                if not (table.get("dbx_table") and table.get("dbx_schema")):
                    continue
                stat = stats.get(f"{proj.target_catalog}.{table['dbx_schema']}.{table['dbx_table']}") or {"row_status": "unknown"}
                table["row_status"] = stat.get("row_status") if stat.get("row_status") in counts else "unknown"
                table["last_altered"] = stat.get("last_altered") or table.get("last_altered")
                age_days = (now - _parse_ts(str(table["last_altered"]))).days if table.get("last_altered") else None
                table["age_days"] = age_days if age_days is not None and age_days < 36500 else None
                table["stale"] = table["age_days"] is not None and table["age_days"] > max_age_days
                stale += 1 if table["stale"] else 0
                counts[table["row_status"]] = counts.get(table["row_status"], 0) + 1
            report["data_quality"] = {
                "tables_checked": sum(counts.values()),
                "populated": counts["has_rows"],
                "empty": counts["empty"],
                "unknown": counts["unknown"],
                "stale": stale,
                "max_age_days": max_age_days,
                "type_mismatches": len(report.get("type_mismatches") or []),
            }

    @staticmethod
    def _load_base_tables(dbx: LiveDatabricksClient | None, proj: MigrationProject) -> tuple[BaseTables, list[str]]:
        base_tables: BaseTables = {"silver": {}, "bronze": {}}
        errors: list[str] = []
        if dbx is None:
            return base_tables, errors
        for layer, locations in (("silver", proj.silver_locations), ("bronze", proj.bronze_locations)):
            for location in locations:
                catalog, _, schema = location.partition(".")
                try:
                    by_schema = (
                        {schema: dbx.list_schema_table_columns(catalog, schema)}
                        if schema
                        else dbx.list_catalog_table_columns(catalog)
                    )
                except Exception as exc:
                    errors.append(f"{layer} location '{location}' could not be scanned: {str(exc)[:160]}")
                    continue
                for schema_name, tables in by_schema.items():
                    for table_name, columns in tables.items():
                        base_tables[layer][f"{catalog}.{schema_name}.{table_name}"] = columns
        return base_tables, errors

    @staticmethod
    def _artifact_integrity(item: MigrationItemRecord, label: str) -> tuple[CheckStatus, str]:
        recorded = item.artifact_sha256 or ""
        path = Path(item.artifact_path) if item.artifact_path else None
        if not recorded or path is None or not path.is_file():
            return CheckStatus.REVIEW, f"{label} could not be re-hashed (no staged file or recorded SHA-256)."
        actual = sha256_file(path)
        if actual != recorded:
            return CheckStatus.FAIL, f"{label} changed after staging: recorded SHA-256 {recorded[:12]}..., now {actual[:12]}...."
        return CheckStatus.PASS, f"{label} re-hashed and matches the recorded SHA-256 ({recorded[:12]}...)."

    def _describe_pages(
        self, dbx: LiveDatabricksClient | None, local_dir: Path, slug: str, page_images: list[bytes] | None = None
    ) -> tuple[list[str], str]:
        endpoint = self.settings.vision_endpoint.strip()
        images = page_images if page_images is not None else [
            shot.read_bytes() for shot in sorted((local_dir / "screenshots").glob(f"{slug}_page*.png"))
        ]
        if not images:
            return [], "No page images to describe."
        if dbx is None or not endpoint:
            return [], "Page descriptions are off (no Databricks connection or vision endpoint)."
        descriptions = describe_page_images(images, lambda sp, ut, urls: dbx.invoke_vision_model(endpoint, sp, ut, urls))
        described = sum(1 for d in descriptions if not d.startswith("(page not described"))
        return descriptions, f"Described {described}/{len(images)} page(s) with {endpoint}"

    @staticmethod
    def _stage_page_descriptions(
        dbx: LiveDatabricksClient | None,
        local_dir: Path,
        volume_dir: str,
        slug: str,
        report_name: str,
        descriptions: list[str],
        page_names: list[str],
    ) -> tuple[str, str]:
        block = page_descriptions_block(report_name, descriptions, page_names)
        if not block:
            return "", ""
        if dbx is None or not volume_dir.startswith("/Volumes/"):
            return block, ""
        filename = f"{slug}_pages.md"
        (local_dir / filename).write_text(block + "\n", encoding="utf-8")
        volume_path = f"{volume_dir}/{filename}"
        try:
            uploaded, _ = dbx.upload_file_to_volume(local_dir / filename, volume_path)
        except Exception:
            uploaded = False
        if not uploaded:
            return block, ""
        return page_descriptions_reference(report_name, volume_path), volume_path

    @staticmethod
    def _stage_screenshots(
        client: LiveFabricClient | LocalFabricGitClient,
        workspace_id: str,
        report_id: str,
        slug: str,
        local_dir: Path,
        dbx: LiveDatabricksClient | None,
        display_vol: str,
        pdf_bytes: bytes | None = None,
    ) -> tuple[list[str], str]:
        try:
            pages, status = client.export_report_screenshots(workspace_id, report_id)
        except Exception as exc:
            pages, status = [], f"Screenshot export failed: {str(exc)[:160]}"
        if not pages and pdf_bytes:
            try:
                pages = render_pdf_bytes_to_pngs(pdf_bytes)
                status = f"Rendered {len(pages)} page image(s) from the Power BI PDF ({status})"
            except Exception as exc:
                status = f"{status}; rendering the PDF to images failed: {str(exc)[:120]}"
        to_volume = bool(dbx) and display_vol.startswith("/Volumes/")
        staged: list[str] = []
        for page_no, png in enumerate(pages, start=1):
            shots_dir = local_dir / "screenshots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            name = f"{slug}_page{page_no:02d}.png"
            (shots_dir / name).write_bytes(png)
            volume_path = f"{display_vol}/screenshots/{name}"
            if to_volume and dbx is not None:
                try:
                    uploaded, _ = dbx.upload_file_to_volume(shots_dir / name, volume_path)
                except Exception:
                    uploaded = False
                if not uploaded:
                    continue
            staged.append(volume_path)
        return staged, status

    @staticmethod
    def _attach_migration_flags(
        client: LiveFabricClient | LocalFabricGitClient,
        workspace_id: str,
        report_results: list[dict[str, Any]],
        fetched_models: dict[str, tuple[ModelBundle | None, str | None]],
    ) -> dict[str, str] | None:
        try:
            premium_per_user = bool(client.check_workspace_capacity(workspace_id).get("premium_per_user"))
        except Exception:
            premium_per_user = False
        label_by_report = client.list_sensitivity_labels(workspace_id)

        report_ids = [rr["report_id"] for rr in report_results]
        if len(report_ids) > 1:
            with ThreadPoolExecutor(max_workers=min(8, len(report_ids))) as pool:
                page_counts = dict(zip(report_ids, pool.map(lambda rid: client.count_report_pages(workspace_id, rid), report_ids)))
        else:
            page_counts = {rid: client.count_report_pages(workspace_id, rid) for rid in report_ids}

        for rr in report_results:
            model = fetched_models.get(rr.get("model_id") or "", (None, None))[0]
            roles = [str(r.get("name") or "") for r in ((model.tmsl_bim.get("model") or {}).get("roles") or [])] if model else []
            rr["page_count"] = page_counts.get(rr["report_id"])
            rr["migration_flags"] = build_migration_flags(
                page_count=rr["page_count"],
                premium_per_user=premium_per_user,
                sensitivity_label_id=(label_by_report or {}).get(rr["report_id"]),
                rls_roles=roles,
            )
        return label_by_report

    # --- Mappings ---
    def get_mappings(self, project_id: str) -> list[TableMappingRule]:
        return self.repo.get_mappings(project_id)

    def mapping_type_checks(self, project_id: str) -> dict[str, dict[str, Any]]:
        saved = self.repo.get_availability(project_id) or {}
        checks: dict[str, dict[str, Any]] = {}
        for report in saved.get("reports") or []:
            for table in report.get("tables") or []:
                key = f"{report.get('model_id')}|{str(table.get('pbi_table') or '').lower()}"
                cols = [c for c in table.get("columns") or [] if c.get("available")]
                bad = [f"{c['pbi_column']}: {c.get('pbi_data_type')} vs {c.get('data_type')}" for c in cols if c.get("type_check") == TYPE_INCOMPATIBLE]
                checked = [c for c in cols if c.get("type_check")]
                checks[key] = {
                    "status": "incompatible" if bad else ("compatible" if checked else ("missing_table" if table.get("status") == "missing" else "unchecked")),
                    "checked_columns": len(checked),
                    "issues": bad,
                }
        return checks

    def decide_mapping(self, project_id: str, source_model_id: str, pbi_table: str, decision: str, actor: str, correlation_id: str) -> list[TableMappingRule]:
        if decision not in ("approved", "rejected"):
            raise GovernanceError("INVALID_DECISION", "Decision must be 'approved' or 'rejected'.", 400)
        rules = self.repo.get_mappings(project_id)
        rule = next((r for r in rules if r.source_model_id == source_model_id and r.pbi_table == pbi_table), None)
        if not rule:
            raise GovernanceError("MAPPING_NOT_FOUND", f"No mapping for '{pbi_table}' in model '{source_model_id}'.", 404)
        decided = rule.model_copy(update={"approval_status": decision, "decided_by": actor, "decided_at": datetime.now(timezone.utc).isoformat()})
        self.repo.save_mappings(project_id, [decided])
        self.repo.append_audit(actor, f"MAPPING_{decision.upper()}", "project", project_id, correlation_id, {"source_model_id": source_model_id, "pbi_table": pbi_table, "match_method": rule.match_method, "confidence": rule.confidence})
        return self.repo.get_mappings(project_id)

    def update_mappings(self, project_id: str, rules: list[TableMappingRule], actor: str, correlation_id: str) -> list[TableMappingRule]:
        existing = {(r.source_model_id, r.pbi_table): r for r in self.repo.get_mappings(project_id)}
        normalised: list[TableMappingRule] = []
        for rule in rules:
            before = existing.get((rule.source_model_id, rule.pbi_table))
            target_changed = before is None or (before.uc_catalog, before.uc_schema, before.uc_table, before.column_renames) != (rule.uc_catalog, rule.uc_schema, rule.uc_table, rule.column_renames)
            if before is not None and not target_changed:
                normalised.append(rule.model_copy(update={"approval_status": before.approval_status, "decided_by": before.decided_by, "decided_at": before.decided_at, "match_method": before.match_method, "confidence": before.confidence}))
            elif rule.match_method == "ai_suggested":
                normalised.append(rule.model_copy(update={"approval_status": "pending", "decided_by": "", "decided_at": ""}))
            else:
                normalised.append(rule.model_copy(update={"match_method": "manual", "confidence": 1.0, "approval_status": "approved", "decided_by": actor, "decided_at": datetime.now(timezone.utc).isoformat()}))
        rules = normalised
        self.repo.save_mappings(project_id, rules)
        self.repo.append_audit(actor, "MAPPINGS_UPDATED", "project", project_id, correlation_id, {"rule_count": len(rules)})
        return self.repo.get_mappings(project_id)

    # --- Manifest & Governance ---
    def freeze_manifest(
        self,
        project_id: str,
        report_ids: list[str],
        actor: str,
        correlation_id: str,
    ) -> ManifestRecord:
        proj = self.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)

        preflight = self.evaluate_preflight(project_id)
        all_reports = {r["report_id"]: r for r in preflight["reports"]}
        selected = [all_reports[rid] for rid in report_ids if rid in all_reports]
        if not selected:
            raise GovernanceError("EMPTY_SELECTION", "Select at least one active report before freezing a manifest.", 400)

        active_reports = [r for r in selected if not r["retired"] and r["readiness"] != ReadinessState.UNSUPPORTED.value]
        # Enforce Data Availability Gate (persisted across restarts): exclude any report checked as blocked
        avail_cache = self._persisted_availability_map(project_id)
        avail_blocked = [
            r["name"]
            for r in active_reports
            if r["report_id"] in avail_cache and not avail_cache[r["report_id"]].get("can_proceed", True)
        ]
        if avail_blocked:
            active_reports = [
                r
                for r in active_reports
                if r["report_id"] not in avail_cache or avail_cache[r["report_id"]].get("can_proceed", True)
            ]
            if not active_reports:
                raise GovernanceError(
                    "DATA_AVAILABILITY_BLOCKED",
                    f"Cannot proceed — missing required Databricks tables/columns for: {', '.join(avail_blocked)}. Fix them and re-check availability first.",
                    409,
                )
        retired_ids = [r["report_id"] for r in all_reports.values() if r["retired"]]
        blockers = [r["name"] for r in active_reports if r["readiness"] == ReadinessState.NEEDS_GOLD_VIEW.value]
        if blockers:
            active_reports = [r for r in active_reports if r["readiness"] != ReadinessState.NEEDS_GOLD_VIEW.value]
            if not active_reports:
                raise GovernanceError(
                    "M_QUERY_GOLD_VIEW_REQUIRED",
                    f"Materialize UC Gold Views first for: {', '.join(blockers)}.",
                    409,
                )

        dedup_models = sorted({r["model_id"] for r in active_reports if r.get("model_id")})
        canonical_payload = {
            "project_id": proj.project_id,
            "source_workspace_id": proj.source_workspace_id,
            "selection_mode": proj.selection_mode.value,
            "target_catalog": proj.target_catalog,
            "target_schema": proj.target_schema,
            "staging_volume_path": proj.staging_volume_path,
            "dim_date_table": proj.dim_date_table,
            "model_ids": dedup_models,
            "report_ids": sorted(r["report_id"] for r in active_reports),
            "retired_report_ids": sorted(retired_ids),
        }
        canonical_json, digest = compute_manifest_hash(canonical_payload)

        manifest = ManifestRecord(
            manifest_id=f"mf_{uuid.uuid4().hex[:8]}",
            project_id=proj.project_id,
            selection_mode=proj.selection_mode,
            target_catalog=proj.target_catalog,
            target_schema=proj.target_schema,
            model_ids=dedup_models,
            report_ids=canonical_payload["report_ids"],
            retired_report_ids=canonical_payload["retired_report_ids"],
            canonical_json=canonical_json,
            sha256=digest,
            state=ManifestState.FROZEN,
            created_by=actor,
            created_at=datetime.now(timezone.utc),
        )
        self.repo.save_manifest(manifest)
        self.repo.append_audit(
            actor,
            "MANIFEST_FROZEN",
            "manifest",
            manifest.manifest_id,
            correlation_id,
            {"sha256": digest, "models": len(dedup_models), "reports": len(manifest.report_ids), "excluded_reports": avail_blocked + blockers},
        )
        return manifest

    def approve_manifest(
        self,
        manifest_id: str,
        manifest_sha256: str,
        target_catalog: str,
        target_schema: str,
        approver: str,
        reason: str | None,
        correlation_id: str,
    ) -> tuple[ManifestRecord, ApprovalRecord]:
        manifest = self.repo.get_manifest(manifest_id)
        if not manifest:
            raise GovernanceError("MANIFEST_NOT_FOUND", f"Manifest '{manifest_id}' not found.", 404)

        verify_approval_request(
            manifest=manifest,
            submitted_sha256=manifest_sha256,
            target_catalog=target_catalog,
            target_schema=target_schema,
            approver=approver,
            allow_self_approval=self.settings.allow_self_approval,
        )

        approval = ApprovalRecord(
            approval_id=f"apr_{uuid.uuid4().hex[:8]}",
            manifest_id=manifest.manifest_id,
            manifest_sha256=manifest.sha256,
            target_catalog=manifest.target_catalog,
            target_schema=manifest.target_schema,
            decision="approved",
            approver=approver,
            reason=reason or "Approved for Two-Wave Genie /importBI migration",
            decided_at=datetime.now(timezone.utc),
            expires_at=approval_expiry(self.settings.default_approval_expiry_days),
        )
        self.repo.save_approval(approval)
        updated = self.repo.update_manifest_state(manifest.manifest_id, ManifestState.APPROVED, manifest.version)
        self.repo.append_audit(
            approver,
            "MANIFEST_APPROVED",
            "manifest",
            manifest.manifest_id,
            correlation_id,
            {"approval_id": approval.approval_id, "sha256": manifest.sha256},
        )
        return updated, approval

    # --- LIVE Single-Wait Smart Staging & Bulk Parallel Run Execution ---
    def start_run(
        self,
        manifest_id: str,
        actor: str,
        idempotency_key: str,
        correlation_id: str,
        async_mode: bool = False,
        batch_size: int | None = None,
    ) -> MigrationRunRecord:
        manifest = self.repo.get_manifest(manifest_id)
        if not manifest:
            raise GovernanceError("MANIFEST_NOT_FOUND", f"Manifest '{manifest_id}' not found.", 404)
        approval = self.repo.get_latest_approval(manifest_id)
        verify_approval_for_run(manifest, approval)

        proj = self.repo.get_project(manifest.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)

        now = datetime.now(timezone.utc)
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        effective_batch_size = max(1, min(int(batch_size or self.settings.default_batch_size), GENIE_BULK_MAX_FILES))

        # --- EXECUTION MODE B: Direct Automated Migration (Zero-Click Lakeview API) ---
        if proj.execution_mode == ExecutionMode.DIRECT_AUTOMATED:
            if async_mode:
                run = MigrationRunRecord(
                    run_id=run_id,
                    project_id=proj.project_id,
                    manifest_id=manifest.manifest_id,
                    state=RunState.PREFLIGHT_SANITIZING,
                    current_wave=2,
                    created_at=now,
                    updated_at=now,
                )
                self.repo.save_run(run, outbox_topic="run.direct_automated.started", idempotency_key=idempotency_key)
                self.repo.update_manifest_state(manifest.manifest_id, ManifestState.CONSUMED, manifest.version)
                self._update_progress(
                    run_id,
                    status="staging",
                    percent=5,
                    stage=f"Starting direct automated deployment of {len(manifest.report_ids)} report(s)…",
                    total_reports=len(manifest.report_ids),
                    total_batches=1,
                )
                threading.Thread(
                    target=self._execute_direct_automated_run,
                    kwargs=dict(
                        run_id=run_id,
                        proj=proj,
                        manifest=manifest,
                        dbx=dbx,
                        actor=actor,
                        idempotency_key=idempotency_key,
                        correlation_id=correlation_id,
                        already_created=True,
                    ),
                    daemon=True,
                ).start()
                loaded = self.repo.get_run(run_id)
                assert loaded is not None
                return loaded
            return self._execute_direct_automated_run(
                run_id=run_id,
                proj=proj,
                manifest=manifest,
                dbx=dbx,
                actor=actor,
                idempotency_key=idempotency_key,
                correlation_id=correlation_id,
            )

        # --- EXECUTION MODE A: Single-Wait Smart Genie Code /importBI (Standalone OR Shared-Model + Bulk Batching) ---
        run = MigrationRunRecord(
            run_id=run_id,
            project_id=proj.project_id,
            manifest_id=manifest.manifest_id,
            state=RunState.PREFLIGHT_SANITIZING,
            current_wave=2,
            created_at=now,
            updated_at=now,
        )
        self.repo.save_run(run, outbox_topic="run.single_wait.started", idempotency_key=idempotency_key)
        self.repo.update_manifest_state(manifest.manifest_id, ManifestState.CONSUMED, manifest.version)

        total_report_batches = max(1, (len(manifest.report_ids) + effective_batch_size - 1) // effective_batch_size)
        self._update_progress(
            run_id,
            status="staging",
            percent=5,
            stage=f"Discovering workspace metadata for {len(manifest.report_ids)} report(s)…",
            total_reports=len(manifest.report_ids),
            completed_reports=0,
            failed_reports=0,
            batches_ready=0,
            total_batches=total_report_batches,
        )

        if async_mode:
            threading.Thread(
                target=self._stage_genie_single_wait_worker,
                kwargs=dict(
                    run_id=run_id,
                    proj=proj,
                    manifest=manifest,
                    dbx=dbx,
                    actor=actor,
                    correlation_id=correlation_id,
                    batch_size=effective_batch_size,
                ),
                daemon=True,
            ).start()
            loaded = self.repo.get_run(run_id)
            assert loaded is not None
            return loaded

        self._stage_genie_single_wait_worker(
            run_id=run_id,
            proj=proj,
            manifest=manifest,
            dbx=dbx,
            actor=actor,
            correlation_id=correlation_id,
            batch_size=effective_batch_size,
        )
        loaded = self.repo.get_run(run_id)
        assert loaded is not None
        return loaded

    def _stage_genie_single_wait_worker(
        self,
        *,
        run_id: str,
        proj: MigrationProject,
        manifest: ManifestRecord,
        dbx: LiveDatabricksClient | None,
        actor: str,
        correlation_id: str,
        batch_size: int,
    ) -> None:
        """
        Single-Wait Smart Staging Worker:
          - Auto-detects whether 2+ reports share a semantic model.
          - If shared: stages Step A (.tmdl.zip) AND all Step B (.pbit + PDF + visual_spec) batches in ONE pass.
          - If standalone: stages Single-Pass (.pbit + PDF + visual_spec) batches directly with 1 combined /importBI command.
          - Supports bulk migrations (70+ reports) via configurable chunking (default 10/batch), 6-way parallel
            extraction/upload, 3-way bounded PDF export semaphore, and per-report fault isolation.
        """
        now = datetime.now(timezone.utc)
        mappings = [m for m in self.repo.get_mappings(proj.project_id) if m.approval_status == "approved"]
        sanitizer = CleanDataSanitizer(dim_date_table=proj.dim_date_table)
        uc_vol_root = proj.staging_volume_path or f"/Volumes/{proj.target_catalog}/{proj.target_schema}/staging"
        genie = TwoWaveGenieEngine(self.settings.staging_root, uc_vol_root, dashboard_folder=self.settings.dashboard_folder)

        try:
            volume_status_msg = ""
            if dbx and uc_vol_root.startswith("/Volumes/"):
                _, volume_status_msg = dbx.ensure_volume(uc_vol_root)

            kind, client, cfg = self._source_client(proj)
            raw_models = client.list_semantic_models(proj.source_workspace_id)
            raw_reports = client.list_reports(proj.source_workspace_id)
            models_meta = {m["model_id"]: m["name"] for m in raw_models}
            models_by_slug = {slugify(m["name"]): m["model_id"] for m in raw_models if m.get("name")}
            reps_meta = {r["report_id"]: r for r in raw_reports}

            # Resolve exact model_id per selected report and detect shared models
            report_model_map: dict[str, str] = {}
            model_usage_counts: dict[str, int] = {}
            for rid in manifest.report_ids:
                rmeta = reps_meta.get(rid, {"report_id": rid, "name": rid, "model_id": ""})
                mid = (
                    rmeta.get("model_id")
                    or models_by_slug.get(slugify(rmeta.get("name") or ""))
                    or (manifest.model_ids[0] if manifest.model_ids else "")
                )
                report_model_map[rid] = mid
                if mid:
                    model_usage_counts[mid] = model_usage_counts.get(mid, 0) + 1

            shared_model_ids = [mid for mid, cnt in model_usage_counts.items() if cnt >= 2]
            has_shared_model = len(shared_model_ids) > 0
            report_chunks = [
                manifest.report_ids[i : i + batch_size]
                for i in range(0, len(manifest.report_ids), batch_size)
            ] or [[]]
            total_batches = (1 if has_shared_model else 0) + len(report_chunks)
            batches_ready = 0

            self._update_progress(
                run_id,
                percent=10,
                stage=(
                    f"Shared model detected ({len(shared_model_ids)} shared model(s) across {len(manifest.report_ids)} reports) — staging Step A & {len(report_chunks)} dashboard batch(es)…"
                    if has_shared_model
                    else f"Standalone single-pass flow — staging {len(manifest.report_ids)} report(s) in {len(report_chunks)} batch(es)…"
                ),
                has_shared_model=has_shared_model,
                total_batches=total_batches,
            )

            # --- STEP A (Wave 1): Stage shared semantic models (.tmdl.zip) ONCE when shared ---
            shared_mv_fqns: list[str] = []
            if has_shared_model:
                local_w1_dir, display_w1_vol = genie.wave_volume_paths(run_id, wave=1, batch_no=1)
                wave1_batch_id = f"bat_{uuid.uuid4().hex[:8]}"
                wave1_item_ids: list[str] = []
                wave1_artifacts: list[dict[str, Any]] = []
                model_names: list[str] = []

                def _extract_shared(mid: str) -> tuple[str, str, ModelBundle]:
                    mn = models_meta.get(mid, mid)
                    return mid, mn, self._fetch_model_cached(proj, kind, client, cfg, mid, mn)

                if len(shared_model_ids) > 1:
                    with ThreadPoolExecutor(max_workers=min(6, len(shared_model_ids))) as pool:
                        extracted_shared = list(pool.map(_extract_shared, shared_model_ids))
                else:
                    extracted_shared = [_extract_shared(mid) for mid in shared_model_ids]

                for mid, m_name, m_bundle in extracted_shared:
                    model_names.append(m_name)
                    dummy_layout = LayoutBundle(report_id="_wave1", name="_wave1", model_id=mid, layout_format=LayoutFormat.PBIR_LEGACY.value)
                    san = sanitizer.sanitize(m_bundle, dummy_layout, views_28d=1, gold_view_resolved_tables=set(m_bundle.m_expressions.keys()))
                    slug = slugify(m_name)
                    out_path = str(local_w1_dir / f"{slug}.tmdl.zip")
                    receipt = self.packager.build_tmdl_bundle(san.clean_tmdl_files, out_path)

                    uploaded_uc = False
                    upload_error = ""
                    if dbx and uc_vol_root.startswith("/Volumes/"):
                        uploaded_uc, upload_detail = dbx.upload_file_to_volume(Path(out_path), f"{display_w1_vol}/{receipt.filename}")
                        if not uploaded_uc:
                            upload_error = upload_detail

                    item_id = f"itm_{uuid.uuid4().hex[:8]}"
                    mv_fqn = f"{proj.target_catalog}.{proj.target_schema}.mv_{slug}"
                    shared_mv_fqns.append(mv_fqn)
                    wave1_item_ids.append(item_id)
                    wave1_artifacts.append(
                        {
                            "item_id": item_id,
                            "filename": receipt.filename,
                            "sha256": receipt.sha256,
                            "byte_size": receipt.byte_size,
                            "format": receipt.format,
                            "uploaded_to_uc": uploaded_uc,
                            "upload_error": upload_error,
                            "volume_status": volume_status_msg,
                        }
                    )
                    self.repo.save_item(
                        MigrationItemRecord(
                            item_id=item_id,
                            run_id=run_id,
                            batch_id=wave1_batch_id,
                            asset_type="semantic_model",
                            source_id=mid,
                            display_name=m_name,
                            readiness_state=ReadinessState.READY,
                            artifact_sha256=receipt.sha256,
                            artifact_path=receipt.file_path,
                            target_object_id=mv_fqn,
                            state="handed_off",
                            updated_at=now,
                        )
                    )

                wave1_prompt = genie.generate_wave1_prompt(
                    source_workspace=self._live_source_workspace(proj),
                    volume_path=display_w1_vol,
                    target_catalog=proj.target_catalog,
                    target_schema=proj.target_schema,
                    dim_date_table=proj.dim_date_table,
                    mappings=[m for m in mappings if m.source_model_id in shared_model_ids],
                    model_names=model_names,
                )
                handoff_w1 = genie.write_handoff_manifest(
                    local_w1_dir,
                    {"run_id": run_id, "wave": 1, "manifest_sha256": manifest.sha256, "volume_path": display_w1_vol, "artifacts": wave1_artifacts, "prompt": wave1_prompt},
                )
                if dbx and uc_vol_root.startswith("/Volumes/"):
                    try:
                        dbx.upload_file_to_volume(handoff_w1, f"{display_w1_vol}/handoff.json")
                    except Exception:
                        pass

                self.repo.save_batch(
                    BatchRecord(
                        batch_id=wave1_batch_id,
                        run_id=run_id,
                        wave=1,
                        batch_no=1,
                        volume_path=display_w1_vol,
                        generated_prompt=wave1_prompt,
                        state="awaiting_operator",
                        item_ids=wave1_item_ids,
                        artifact_files=wave1_artifacts,
                    )
                )
                batches_ready += 1
                self._update_progress(
                    run_id,
                    percent=20,
                    stage=f"Step A (Shared Metrics) ready — staging {len(report_chunks)} dashboard batch(es)…",
                    batches_ready=batches_ready,
                )

            # --- STEP B / SINGLE-PASS: Stage all report batches (.pbit + visual_spec + PDF) in ONE pass ---
            pdf_semaphore = threading.Semaphore(3)
            completed_reports = 0
            failed_reports = 0
            progress_counter_lock = threading.Lock()
            total_reports = max(1, len(manifest.report_ids))

            for b_idx, chunk_rids in enumerate(report_chunks, start=1):
                if not chunk_rids:
                    continue
                local_dir, display_vol = genie.wave_volume_paths(run_id, wave=2, batch_no=b_idx)
                batch_id = f"bat_{uuid.uuid4().hex[:8]}"

                def _stage_one_report(rid: str) -> dict[str, Any]:
                    nonlocal completed_reports, failed_reports
                    rmeta = reps_meta.get(rid, {"report_id": rid, "name": rid, "model_id": ""})
                    mid = report_model_map.get(rid, "")
                    m_name = models_meta.get(mid, mid)
                    item_id = f"itm_{uuid.uuid4().hex[:8]}"
                    slug = slugify(rmeta["name"])
                    try:
                        m_bundle, l_bundle = self._fetch_live_model_and_layout(proj, mid, m_name, rid, rmeta["name"])
                        with pdf_semaphore:
                            pdf_bytes, pdf_status = client.export_report_pdf(proj.source_workspace_id, rid)
                            screenshot_paths, screenshot_status = self._stage_screenshots(
                                client, proj.source_workspace_id, rid, slug, local_dir, dbx, display_vol, pdf_bytes
                            )

                        san = sanitizer.sanitize(m_bundle, l_bundle, views_28d=1, gold_view_resolved_tables=set(m_bundle.m_expressions.keys()))
                        if san.clean_report_json is None:
                            with progress_counter_lock:
                                failed_reports += 1
                            return {
                                "ok": False,
                                "item": MigrationItemRecord(
                                    item_id=item_id,
                                    run_id=run_id,
                                    batch_id=None,
                                    asset_type="report",
                                    source_id=rid,
                                    display_name=rmeta["name"],
                                    readiness_state=ReadinessState.NEEDS_REVIEW,
                                    state="skipped",
                                    reason_code="PBIR_ENHANCED_OR_NO_LAYOUT",
                                    updated_at=now,
                                ),
                            }

                        out_path = str(local_dir / f"{slug}.pbit")
                        receipt = self.packager.build_pbit(
                            model_bim=san.clean_model_bim,
                            report_json=san.clean_report_json,
                            out_path=out_path,
                            static_resources=l_bundle.static_resources,
                        )
                        vspec = extract_visual_spec_from_pbit(out_path, report_name=rmeta["name"])
                        page_descriptions, page_description_status = self._describe_pages(dbx, local_dir, slug)
                        pages_brief, pages_path = self._stage_page_descriptions(
                            dbx, local_dir, display_vol, slug, rmeta["name"], page_descriptions, [pg["page_name"] for pg in vspec.get("pages") or []]
                        )
                        vspec_filename = f"{slug}_visual_spec.json"
                        vspec_path = local_dir / vspec_filename
                        vspec_path.write_text(json.dumps(vspec, indent=2), encoding="utf-8")

                        pdf_filename = ""
                        pdf_byte_size = 0
                        pdf_uploaded_uc = False
                        if pdf_bytes:
                            pdf_filename = f"{slug}.pdf"
                            (local_dir / pdf_filename).write_bytes(pdf_bytes)
                            pdf_byte_size = len(pdf_bytes)

                        uploaded_uc = False
                        upload_error = ""
                        if dbx and uc_vol_root.startswith("/Volumes/"):
                            uploaded_uc, upload_detail = dbx.upload_file_to_volume(Path(out_path), f"{display_vol}/{receipt.filename}")
                            if not uploaded_uc:
                                upload_error = upload_detail
                            try:
                                dbx.upload_file_to_volume(vspec_path, f"{display_vol}/{vspec_filename}")
                            except Exception:
                                pass
                            if pdf_filename:
                                try:
                                    pdf_uploaded_uc, _ = dbx.upload_file_to_volume(local_dir / pdf_filename, f"{display_vol}/{pdf_filename}")
                                except Exception:
                                    pdf_uploaded_uc = False

                        with progress_counter_lock:
                            completed_reports += 1
                            pct = min(95, 20 + int(75 * (completed_reports + failed_reports) / total_reports))
                            self._update_progress(
                                run_id,
                                percent=pct,
                                stage=f"Staged {completed_reports}/{total_reports} report(s) (Batch {b_idx}/{len(report_chunks)}: {rmeta['name']})…",
                                completed_reports=completed_reports,
                                failed_reports=failed_reports,
                            )

                        return {
                            "ok": True,
                            "report_name": rmeta["name"],
                            "pdf_filename": pdf_filename,
                            "screenshot_paths": screenshot_paths,
                            "visual_brief": "\n".join(
                                part
                                for part in (
                                    format_visual_spec_for_prompt(vspec, pdf_filename=pdf_filename or None),
                                    pages_brief,
                                )
                                if part
                            ),
                            "artifact": {
                                "item_id": item_id,
                                "filename": receipt.filename,
                                "sha256": receipt.sha256,
                                "byte_size": receipt.byte_size,
                                "format": receipt.format,
                                "uploaded_to_uc": uploaded_uc,
                                "upload_error": upload_error,
                                "volume_status": volume_status_msg,
                                "stripped_auto_dates": len(san.stripped_local_date_tables),
                                "source_model_fingerprint": model_fingerprint(m_bundle.tmsl_bim),
                                "pdf_filename": pdf_filename,
                                "pdf_byte_size": pdf_byte_size,
                                "pdf_uploaded_to_uc": pdf_uploaded_uc,
                                "pdf_status": pdf_status,
                                "screenshot_paths": screenshot_paths,
                                "screenshot_status": screenshot_status,
                                "page_descriptions": page_descriptions,
                                "page_description_status": page_description_status,
                                "page_descriptions_path": pages_path,
                                "visual_spec_filename": vspec_filename,
                                "color_palette": list(vspec.get("color_palette") or [])[:8],
                                "visual_type_counts": dict(vspec.get("visual_type_counts") or {}),
                            },
                            "item": MigrationItemRecord(
                                item_id=item_id,
                                run_id=run_id,
                                batch_id=batch_id,
                                asset_type="report",
                                source_id=rid,
                                display_name=rmeta["name"],
                                readiness_state=san.readiness,
                                artifact_sha256=receipt.sha256,
                                artifact_path=receipt.file_path,
                                target_object_id=None,
                                state="handed_off",
                                updated_at=now,
                            ),
                        }
                    except Exception as exc:
                        with progress_counter_lock:
                            failed_reports += 1
                            pct = min(95, 20 + int(75 * (completed_reports + failed_reports) / total_reports))
                            self._update_progress(
                                run_id,
                                percent=pct,
                                stage=f"Warning: failed on '{rmeta['name']}' (continuing other reports)…",
                                completed_reports=completed_reports,
                                failed_reports=failed_reports,
                            )
                        return {
                            "ok": False,
                            "item": MigrationItemRecord(
                                item_id=item_id,
                                run_id=run_id,
                                batch_id=batch_id,
                                asset_type="report",
                                source_id=rid,
                                display_name=rmeta["name"],
                                readiness_state=ReadinessState.NEEDS_REVIEW,
                                state="import_failed",
                                reason_code=str(exc)[:180],
                                updated_at=now,
                            ),
                        }

                if len(chunk_rids) > 1:
                    with ThreadPoolExecutor(max_workers=min(6, len(chunk_rids))) as pool:
                        results = list(pool.map(_stage_one_report, chunk_rids))
                else:
                    results = [_stage_one_report(chunk_rids[0])]

                batch_item_ids: list[str] = []
                batch_artifacts: list[dict[str, Any]] = []
                batch_report_names: list[str] = []
                batch_visual_briefs: list[str] = []
                batch_pdf_filenames: list[str] = []
                batch_screenshot_paths: list[str] = []

                for res in results:
                    it_rec: MigrationItemRecord = res["item"]
                    self.repo.save_item(it_rec)
                    if res["ok"]:
                        batch_item_ids.append(it_rec.item_id)
                        batch_artifacts.append(res["artifact"])
                        batch_report_names.append(res["report_name"])
                        batch_visual_briefs.append(res["visual_brief"])
                        if res["pdf_filename"]:
                            batch_pdf_filenames.append(res["pdf_filename"])
                        batch_screenshot_paths.extend(res["screenshot_paths"])

                batch_lbl = f"Batch {b_idx}/{len(report_chunks)} " if len(report_chunks) > 1 else ""
                # Route each batch to the exact data schema verified by Data Availability (when present)
                avail_map = self._persisted_availability_map(proj.project_id)
                batch_schemas = [
                    str(avail_map[rid].get("matched_schema"))
                    for rid in chunk_rids
                    if rid in avail_map and avail_map[rid].get("matched_schema")
                ]
                eff_schema = batch_schemas[0] if (batch_schemas and len(set(batch_schemas)) == 1) else proj.target_schema
                eff_mappings_dict: dict[tuple[str, str], TableMappingRule] = {
                    (m.source_model_id, m.pbi_table.lower()): m for m in mappings
                }
                for rid in chunk_rids:
                    av_r = avail_map.get(rid)
                    if not av_r:
                        continue
                    mid_r = str(av_r.get("model_id") or "")
                    for tr in av_r.get("tables") or []:
                        if tr.get("dbx_table") and tr.get("dbx_schema"):
                            k_m = (mid_r, str(tr["pbi_table"]).lower())
                            if k_m not in eff_mappings_dict:
                                eff_mappings_dict[k_m] = TableMappingRule(
                                    source_model_id=mid_r or "model",
                                    pbi_table=str(tr["pbi_table"]),
                                    uc_catalog=proj.target_catalog,
                                    uc_schema=str(tr["dbx_schema"]),
                                    uc_table=str(tr["dbx_table"]),
                                    uc_verified=True,
                                )
                eff_mappings = list(eff_mappings_dict.values())

                if has_shared_model:
                    prompt = genie.generate_wave2_prompt(
                        source_workspace=self._live_source_workspace(proj),
                        volume_path=display_vol,
                        target_catalog=proj.target_catalog,
                        target_schema=eff_schema,
                        validated_metric_views=shared_mv_fqns,
                        report_names=batch_report_names,
                        visual_briefs=batch_visual_briefs,
                        pdf_filenames=batch_pdf_filenames,
                        batch_label=batch_lbl,
                        screenshot_paths=batch_screenshot_paths,
                    )
                else:
                    prompt = genie.generate_single_pass_prompt(
                        source_workspace=self._live_source_workspace(proj),
                        volume_path=display_vol,
                        target_catalog=proj.target_catalog,
                        target_schema=eff_schema,
                        dim_date_table=proj.dim_date_table,
                        mappings=eff_mappings,
                        report_names=batch_report_names,
                        visual_briefs=batch_visual_briefs,
                        pdf_filenames=batch_pdf_filenames,
                        screenshot_paths=batch_screenshot_paths,
                    )

                handoff_file = genie.write_handoff_manifest(
                    local_dir,
                    {"run_id": run_id, "wave": 2, "batch_no": b_idx, "manifest_sha256": manifest.sha256, "volume_path": display_vol, "artifacts": batch_artifacts, "prompt": prompt},
                )
                if dbx and uc_vol_root.startswith("/Volumes/"):
                    try:
                        dbx.upload_file_to_volume(handoff_file, f"{display_vol}/handoff.json")
                    except Exception:
                        pass

                self.repo.save_batch(
                    BatchRecord(
                        batch_id=batch_id,
                        run_id=run_id,
                        wave=2,
                        batch_no=b_idx,
                        volume_path=display_vol,
                        generated_prompt=prompt,
                        state="awaiting_operator",
                        item_ids=batch_item_ids,
                        artifact_files=batch_artifacts,
                    )
                )
                batches_ready += 1
                self._update_progress(run_id, batches_ready=batches_ready)

            self.repo.update_run(run_id, RunState.WAVE2_AWAITING_OPERATOR, current_wave=2)
            self._update_progress(
                run_id,
                status="ready",
                percent=100,
                stage=f"Ready for Genie Code — {completed_reports}/{len(manifest.report_ids)} report(s) staged across {batches_ready} batch(es).",
                completed_reports=completed_reports,
                failed_reports=failed_reports,
                batches_ready=batches_ready,
            )
            self.repo.append_audit(
                actor,
                "RUN_STAGED_SINGLE_WAIT",
                "run",
                run_id,
                correlation_id,
                {"shared_model": has_shared_model, "batches": batches_ready, "reports_ok": completed_reports, "reports_failed": failed_reports},
            )
        except Exception as exc:
            self.repo.update_run(run_id, RunState.FAILED, current_wave=2)
            self._update_progress(run_id, status="failed", percent=100, stage=f"Staging failed: {exc}", error=str(exc))
            self.repo.append_audit(actor, "RUN_STAGING_FAILED", "run", run_id, correlation_id, {"error": str(exc)})
            if not threading.current_thread().daemon:
                raise

    def _resolve_report_data_schema(
        self,
        dbx: LiveDatabricksClient | None,
        catalog: str,
        configured_schema: str,
        report_name: str,
        preferred_schema: str | None = None,
    ) -> tuple[str, list[str], dict[str, list[tuple[str, str]]], str]:
        """
        Resolves the Databricks schema holding the report's actual source tables.
        Prefers `preferred_schema` (from Data Availability scan) first, then `configured_schema`,
        and only falls back to slug-matching a sibling schema when no tables exist in the primary schema.
        """
        if not dbx or not catalog:
            return preferred_schema or configured_schema, [], {}, ""

        chosen_schema = preferred_schema or configured_schema
        uc_tables: list[str] = []
        try:
            uc_tables = [str(t.get("name")) for t in dbx.list_tables(catalog, chosen_schema) if t.get("name")]
        except Exception:
            uc_tables = []

        if not uc_tables and preferred_schema and preferred_schema != configured_schema:
            chosen_schema = configured_schema
            try:
                uc_tables = [str(t.get("name")) for t in dbx.list_tables(catalog, configured_schema) if t.get("name")]
            except Exception:
                uc_tables = []

        if not uc_tables:
            rep_slug = slugify(report_name)
            try:
                all_schemas = [s["value"] for s in dbx.list_schemas(catalog)]
                # Exact slug match, then prefix/substring match (e.g. adventure_works_dw for adventure_works_dw_2020)
                matched_sch = next((s for s in all_schemas if slugify(s) == rep_slug), None)
                if not matched_sch:
                    matched_sch = next(
                        (s for s in all_schemas if s != "default" and (slugify(s) in rep_slug or rep_slug in slugify(s))),
                        None,
                    )
                if matched_sch:
                    chosen_schema = matched_sch
                    uc_tables = [str(t.get("name")) for t in dbx.list_tables(catalog, matched_sch) if t.get("name")]
            except Exception:
                pass

        cols_map: dict[str, list[tuple[str, str]]] = {}
        perm_warning = ""
        if uc_tables:
            try:
                hp = dbx._resolve_warehouse_http_path()
                # Probe first table to verify SELECT/USE SCHEMA access
                dbx.execute_sql(hp, f"DESCRIBE TABLE `{catalog}`.`{chosen_schema}`.`{uc_tables[0]}`")
                for tname in uc_tables[:10]:
                    cols_map[tname] = dbx.list_table_columns(catalog, chosen_schema, tname)
            except Exception as exc:
                if "PERMISSION_DENIED" in str(exc):
                    perm_warning = (
                        f"Missing Databricks SELECT permission on `{catalog}.{chosen_schema}`. "
                        f"Run: GRANT USE SCHEMA, SELECT ON SCHEMA {catalog}.{chosen_schema} TO `<your_user>`;"
                    )
        return chosen_schema, uc_tables, cols_map, perm_warning

    def _compile_and_deploy_metric_view(
        self,
        *,
        dbx: LiveDatabricksClient | None,
        proj: MigrationProject,
        run_id: str,
        batch_id: str,
        view_base_name: str,
        source_model_id: str,
        data_schema: str,
        pbit_path: str,
        uc_tables: list[str],
        cols_map: dict[str, list[tuple[str, str]]],
        local_dir: Path,
        record_item: bool = True,
    ) -> tuple[MetricViewSpec | None, bool, str, Path | None]:
        """
        Compiles a Power BI semantic model (.pbit) into a Databricks Unity Catalog Metric View
        (YAML v1.1), deploys it via Databricks SQL Warehouse, saves pre-deploy rollback snapshots,
        and records V3 validation evidence + a semantic_model migration item.
        """
        now = datetime.now(timezone.utc)
        # Prefer creating the Metric View in `data_schema` (where the data lives!) first
        view_schema = data_schema or proj.target_schema
        mv_spec = build_metric_view_from_pbit(
            view_base_name=view_base_name,
            target_catalog=proj.target_catalog,
            target_schema=view_schema,
            source_catalog=proj.target_catalog,
            source_schema=data_schema,
            pbit_path=pbit_path,
            available_uc_tables=uc_tables,
            table_columns_map=cols_map,
        )
        if mv_spec is None:
            return None, False, "Skipped Metric View (no matching UC tables resolved).", None

        deployed = False
        summary = (
            f"Compiled Metric View `{mv_spec.plain_fqn}` locally "
            f"({mv_spec.dimension_count} dims, {mv_spec.measure_count} measures, {mv_spec.join_count} joins)."
        )
        check_status = CheckStatus.REVIEW
        mv_item_id = f"itm_{uuid.uuid4().hex[:8]}"

        if dbx:
            candidate_schemas = list(dict.fromkeys(s for s in (data_schema, proj.target_schema) if s))
            prev_ddl: str | None = None
            ok = False
            detail = ""
            for idx_s, cand_schema in enumerate(candidate_schemas):
                cand_spec = (
                    mv_spec
                    if idx_s == 0
                    else build_metric_view_from_pbit(
                        view_base_name=view_base_name,
                        target_catalog=proj.target_catalog,
                        target_schema=cand_schema,
                        source_catalog=proj.target_catalog,
                        source_schema=data_schema,
                        pbit_path=pbit_path,
                        available_uc_tables=uc_tables,
                        table_columns_map=cols_map,
                    )
                )
                if cand_spec is None:
                    continue
                cand_prev = dbx.show_create_object(cand_spec.plain_fqn)
                cand_ok, cand_detail = dbx.deploy_metric_view(cand_spec.ddl_sql, proj.target_warehouse_path)
                mv_spec, prev_ddl, ok, detail = cand_spec, cand_prev, cand_ok, cand_detail
                if ok or "PERMISSION_DENIED" not in detail.upper():
                    break

            if ok:
                deployed = True
                check_status = CheckStatus.PASS
                action_taken = "updated" if prev_ddl else "created"
                self.repo.save_rollback_snapshot(
                    run_id=run_id,
                    item_id=mv_item_id,
                    asset_type="metric_view",
                    display_name=mv_spec.view_name,
                    target_object_id=mv_spec.plain_fqn,
                    action_taken=action_taken,
                    previous_payload=prev_ddl or "",
                )
                summary = (
                    f"{'Updated' if prev_ddl else 'Created'} live Unity Catalog Metric View `{mv_spec.plain_fqn}` "
                    f"({mv_spec.dimension_count} dimensions, {mv_spec.measure_count} measures, {mv_spec.join_count} joins)."
                )
            else:
                check_status = CheckStatus.REVIEW
                summary = (
                    f"Metric View `{mv_spec.plain_fqn}` SQL deploy skipped ({detail[:180]}); "
                    f"dashboard fell back to direct UC table queries."
                )

        mv_sql_path = local_dir / f"{mv_spec.view_name}.sql"
        mv_yaml_path = local_dir / f"{mv_spec.view_name}.metric_view.yaml"
        mv_sql_path.write_text(mv_spec.ddl_sql, encoding="utf-8")
        mv_yaml_path.write_text(mv_spec.yaml_body, encoding="utf-8")
        mv_sha = hashlib.sha256(mv_spec.ddl_sql.encode("utf-8")).hexdigest()

        if record_item:
            self.repo.save_item(
                MigrationItemRecord(
                    item_id=mv_item_id,
                    run_id=run_id,
                    batch_id=batch_id,
                    asset_type="semantic_model",
                    source_id=source_model_id or mv_spec.view_name,
                    display_name=mv_spec.view_name,
                    readiness_state=ReadinessState.READY if deployed or not dbx else ReadinessState.NEEDS_REVIEW,
                    artifact_sha256=mv_sha,
                    artifact_path=str(mv_sql_path),
                    target_object_id=mv_spec.plain_fqn if (deployed or not dbx) else None,
                    state="promoted" if deployed else "validated",
                    updated_at=now,
                )
            )
            self._save_validation_results(
                [
                    ValidationResultRecord(
                        evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                        run_id=run_id,
                        item_id=mv_item_id,
                        asset_name=mv_spec.view_name,
                        check_code="V3",
                        check_name="Unity Catalog Metric View Deployment",
                        status=check_status,
                        summary=summary,
                        executed_at=now,
                    )
                ]
            )

        # Only bind Lakeview dashboard SQL to the Metric View if it was deployed live (or offline compile mode)
        active_mv = mv_spec if (deployed or not dbx) else None
        return active_mv, deployed, summary, mv_sql_path

    def _execute_direct_automated_run(
        self,
        *,
        run_id: str,
        proj: MigrationProject,
        manifest: ManifestRecord,
        dbx: LiveDatabricksClient | None,
        actor: str,
        idempotency_key: str,
        correlation_id: str,
        already_created: bool = False,
    ) -> MigrationRunRecord:
        """
        Mode B (Direct Automated Migration):
        Extracts every selected report, sanitizes & packages .pbit evidence, compiles .lvdash.json,
        captures pre-deploy snapshots, and deploys live to Databricks Lakeview API in one unattended pass.
        """
        now = datetime.now(timezone.utc)
        if not already_created:
            run = MigrationRunRecord(
                run_id=run_id,
                project_id=proj.project_id,
                manifest_id=manifest.manifest_id,
                state=RunState.WAVE2_VALIDATING,
                current_wave=2,
                created_at=now,
                updated_at=now,
            )
            self.repo.save_run(run, outbox_topic="run.direct_automated.started", idempotency_key=idempotency_key)
            self.repo.update_manifest_state(manifest.manifest_id, ManifestState.CONSUMED, manifest.version)

        uc_vol_root = proj.staging_volume_path or f"/Volumes/{proj.target_catalog}/{proj.target_schema}/staging"
        genie = TwoWaveGenieEngine(self.settings.staging_root, uc_vol_root, dashboard_folder=self.settings.dashboard_folder)
        local_dir, display_vol = genie.wave_volume_paths(run_id, wave=2, batch_no=1)
        sanitizer = CleanDataSanitizer(dim_date_table=proj.dim_date_table)

        _, client, _ = self._source_client(proj)
        reps_meta = {r["report_id"]: r for r in client.list_reports(proj.source_workspace_id)}
        models_meta = {m["model_id"]: m["name"] for m in client.list_semantic_models(proj.source_workspace_id)}

        existing_dashboards: dict[str, str] = {}
        if dbx:
            try:
                existing_dashboards = {
                    name_key(str(d.get("display_name") or "")): str(d["dashboard_id"])
                    for d in dbx.list_lakeview_dashboards()
                    if d.get("dashboard_id")
                }
            except Exception:
                pass

        batch_id = f"bat_{uuid.uuid4().hex[:8]}"
        item_ids: list[str] = []
        artifacts: list[dict[str, Any]] = []
        any_errors = False
        deployed_mv_cache: dict[tuple[str, str], MetricViewSpec | None] = {}

        # Pre-fetch models + report layouts in parallel (uses shared model cache)
        def _prefetch_direct(rid: str) -> tuple[str, dict[str, Any], ModelBundle | None, LayoutBundle | None, Exception | None]:
            rmeta = reps_meta.get(rid, {"report_id": rid, "name": rid, "model_id": manifest.model_ids[0] if manifest.model_ids else ""})
            mid = rmeta.get("model_id") or (manifest.model_ids[0] if manifest.model_ids else "")
            m_name = models_meta.get(mid, mid)
            try:
                mb, lb = self._fetch_live_model_and_layout(proj, mid, m_name, rid, rmeta["name"])
                return rid, rmeta, mb, lb, None
            except Exception as exc:
                return rid, rmeta, None, None, exc

        if len(manifest.report_ids) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(manifest.report_ids))) as pool:
                prefetched = list(pool.map(_prefetch_direct, manifest.report_ids))
        else:
            prefetched = [_prefetch_direct(rid) for rid in manifest.report_ids]

        for rid, rmeta, m_bundle, l_bundle, fetch_err in prefetched:
            item_id = f"itm_{uuid.uuid4().hex[:8]}"
            slug = slugify(rmeta["name"])
            item_ids.append(item_id)

            try:
                if fetch_err is not None or m_bundle is None or l_bundle is None:
                    raise fetch_err or RuntimeError("Failed to fetch Power BI model or layout.")
                san = sanitizer.sanitize(m_bundle, l_bundle, views_28d=1, gold_view_resolved_tables=set(m_bundle.m_expressions.keys()))
                if san.clean_report_json is None:
                    any_errors = True
                    self.repo.save_item(
                        MigrationItemRecord(
                            item_id=item_id,
                            run_id=run_id,
                            batch_id=batch_id,
                            asset_type="report",
                            source_id=rid,
                            display_name=rmeta["name"],
                            readiness_state=ReadinessState.NEEDS_REVIEW,
                            state="skipped",
                            reason_code="PBIR_ENHANCED_OR_NO_LAYOUT",
                            updated_at=now,
                        )
                    )
                    continue

                out_pbit = str(local_dir / f"{slug}.pbit")
                receipt = self.packager.build_pbit(
                    model_bim=san.clean_model_bim,
                    report_json=san.clean_report_json,
                    out_path=out_pbit,
                    static_resources=l_bundle.static_resources,
                )
                avail_rec = self._persisted_availability_map(proj.project_id).get(rid) or {}
                data_schema, uc_tables, cols_map, perm_warn = self._resolve_report_data_schema(
                    dbx,
                    proj.target_catalog,
                    proj.target_schema,
                    rmeta["name"],
                    preferred_schema=avail_rec.get("matched_schema"),
                )
                mid = str(rmeta.get("model_id") or (manifest.model_ids[0] if manifest.model_ids else ""))
                m_base_name = models_meta.get(mid) or rmeta["name"]
                mv_cache_key = (mid or slug, data_schema)
                if mv_cache_key not in deployed_mv_cache:
                    mv_spec, mv_deployed, _, mv_sql_path = self._compile_and_deploy_metric_view(
                        dbx=dbx,
                        proj=proj,
                        run_id=run_id,
                        batch_id=batch_id,
                        view_base_name=m_base_name,
                        source_model_id=mid or rid,
                        data_schema=data_schema,
                        pbit_path=out_pbit,
                        uc_tables=uc_tables,
                        cols_map=cols_map,
                        local_dir=local_dir,
                        record_item=True,
                    )
                    deployed_mv_cache[mv_cache_key] = mv_spec
                    if mv_spec and mv_sql_path and mv_sql_path.exists():
                        artifacts.append(
                            {
                                "item_id": f"mv_{slugify(m_base_name)}",
                                "filename": mv_sql_path.name,
                                "sha256": hashlib.sha256(mv_sql_path.read_bytes()).hexdigest(),
                                "byte_size": mv_sql_path.stat().st_size,
                                "format": "metric_view_sql",
                                "uploaded_to_uc": mv_deployed,
                            }
                        )
                active_mv = deployed_mv_cache.get(mv_cache_key)

                serialized, drop_ledger = compile_lvdash_from_pbit(
                    pbit_path=out_pbit,
                    display_name=rmeta["name"],
                    target_catalog=proj.target_catalog,
                    target_schema=data_schema,
                    available_uc_tables=uc_tables,
                    table_columns_map=cols_map,
                    schema_permission_warning=perm_warn,
                    metric_view=active_mv,
                )

                smoke_status, smoke_summary = self._smoke_test_dashboard_datasets(
                    dbx, proj.target_warehouse_path, serialized
                )
                deployed_id: str | None = None
                deploy_summary = "Compiled .lvdash.json locally (no target Databricks account configured)."
                check_status = CheckStatus.REVIEW
                perm_status = CheckStatus.NOT_APPLICABLE
                perm_summary = "Workspace permissions check skipped (dashboard not deployed)."

                if smoke_status == CheckStatus.FAIL:
                    any_errors = True
                    check_status = CheckStatus.FAIL
                    deploy_summary = f"Skipped Lakeview deploy: {smoke_summary}"
                elif dbx:
                    prev_id = existing_dashboards.get(name_key(rmeta["name"]), "")
                    prev_json = ""
                    if prev_id:
                        cand = dbx.get_lakeview_dashboard(prev_id)
                        if cand and cand.get("serialized_dashboard"):
                            prev_json = str(cand["serialized_dashboard"])

                    if prev_id and prev_json:
                        ok, detail = dbx.restore_lakeview_dashboard(prev_id, serialized, proj.target_warehouse_path)
                        if not ok:
                            raise RuntimeError(detail)
                        deployed_id = prev_id
                        self.repo.save_rollback_snapshot(
                            run_id=run_id,
                            item_id=item_id,
                            asset_type="dashboard",
                            display_name=rmeta["name"],
                            target_object_id=prev_id,
                            action_taken="updated",
                            previous_payload=prev_json,
                        )
                        deploy_summary = f"Updated live Databricks dashboard `{prev_id}` (pre-deploy snapshot saved)."
                    else:
                        target_folder = getattr(proj, "target_folder", "") or "/Shared/bi-migration-factory"
                        dep = dbx.deploy_lakeview_dashboard(
                            display_name=rmeta["name"],
                            serialized_dashboard=serialized,
                            warehouse_http_path=proj.target_warehouse_path,
                            parent_path=target_folder,
                        )
                        deployed_id = dep["dashboard_id"]
                        self.repo.save_rollback_snapshot(
                            run_id=run_id,
                            item_id=item_id,
                            asset_type="dashboard",
                            display_name=rmeta["name"],
                            target_object_id=deployed_id,
                            action_taken="created",
                            previous_payload="",
                        )
                        deploy_summary = f"Created & published live Databricks dashboard `{deployed_id}` in `{target_folder}`."
                    if deployed_id:
                        p_ok, p_msg = dbx.set_dashboard_permissions(
                            deployed_id, getattr(proj, "dashboard_permissions", None) or None
                        )
                        perm_status = CheckStatus.PASS if p_ok else CheckStatus.REVIEW
                        perm_summary = p_msg
                    check_status = CheckStatus.PASS

                artifacts.append(
                    {
                        "item_id": item_id,
                        "filename": receipt.filename,
                        "sha256": receipt.sha256,
                        "byte_size": receipt.byte_size,
                        "format": "lvdash_auto",
                        "uploaded_to_uc": check_status == CheckStatus.PASS,
                        "drop_ledger_count": len(drop_ledger),
                        "drop_ledger": drop_ledger,
                    }
                )
                self.repo.save_item(
                    MigrationItemRecord(
                        item_id=item_id,
                        run_id=run_id,
                        batch_id=batch_id,
                        asset_type="report",
                        source_id=rid,
                        display_name=rmeta["name"],
                        readiness_state=san.readiness,
                        artifact_sha256=receipt.sha256,
                        artifact_path=receipt.file_path,
                        target_object_id=deployed_id,
                        state="validation_failed" if smoke_status == CheckStatus.FAIL else ("promoted" if deployed_id else "validated"),
                        updated_at=now,
                    )
                )
                ledger_dicts = [d if isinstance(d, dict) else d.to_dict() for d in drop_ledger]
                has_compile_fail = any(
                    (base := str(d.get("reason") or "").split(":", 1)[0]).endswith("_unsupported")
                    or base.endswith("_not_found")
                    or base.endswith("_path_not_found")
                    for d in ledger_dicts
                )
                compile_status = (
                    CheckStatus.PASS
                    if not ledger_dicts
                    else (CheckStatus.FAIL if has_compile_fail else CheckStatus.REVIEW)
                )
                top_reasons = Counter(str(d.get("reason") or "") for d in ledger_dicts if d.get("reason")).most_common(3)
                top_reason_text = ", ".join(f"{r} ({c})" for r, c in top_reasons)
                compile_summary = (
                    f"Compiled Lakeview .lvdash.json with {len(ledger_dicts)} drop/cap note(s)"
                    + (f" — top reasons: {top_reason_text}." if top_reason_text else ".")
                )

                self._save_validation_results(
                    [
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V1",
                            check_name="Artifact & .lvdash.json Integrity",
                            status=CheckStatus.PASS,
                            summary=f"Sanitized .pbit ({receipt.sha256[:12]}…) compiled to Lakeview .lvdash.json.",
                            diffs=ledger_dicts,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V6_COMPILE",
                            check_name="Lakeview Compile Drop & Unsupported Ledger",
                            status=compile_status,
                            summary=compile_summary,
                            diffs=ledger_dicts,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V6",
                            check_name="Compiled Dataset SQL Smoke Test (LIMIT 0)",
                            status=smoke_status,
                            summary=smoke_summary,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V2",
                            check_name="Direct Lakeview API Deployment",
                            status=check_status,
                            summary=deploy_summary,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V5",
                            check_name="Workspace Folder & Permissions",
                            status=perm_status,
                            summary=perm_summary,
                            executed_at=now,
                        ),
                    ]
                )
            except Exception as exc:
                any_errors = True
                self.repo.save_item(
                    MigrationItemRecord(
                        item_id=item_id,
                        run_id=run_id,
                        batch_id=batch_id,
                        asset_type="report",
                        source_id=rid,
                        display_name=rmeta["name"],
                        readiness_state=ReadinessState.NEEDS_REVIEW,
                        state="import_failed",
                        reason_code=str(exc)[:180],
                        updated_at=now,
                    )
                )
                self._save_validation_results(
                    [
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item_id,
                            asset_name=rmeta["name"],
                            check_code="V2",
                            check_name="Direct Lakeview API Deployment",
                            status=CheckStatus.FAIL,
                            summary=f"Automated deploy failed: {exc}",
                            executed_at=now,
                        )
                    ]
                )

        self.repo.save_batch(
            BatchRecord(
                batch_id=batch_id,
                run_id=run_id,
                wave=2,
                batch_no=1,
                volume_path=display_vol,
                generated_prompt="# Direct Automated Lakeview API Deployment (No Genie /importBI manual step required)",
                state="validated" if not any_errors else "completed_with_exceptions",
                item_ids=item_ids,
                artifact_files=artifacts,
            )
        )
        final_state = RunState.COMPLETED_WITH_EXCEPTIONS if any_errors else RunState.COMPLETED
        self.repo.update_run(run_id, final_state, current_wave=2)
        self._update_progress(
            run_id,
            status="ready",
            percent=100,
            stage=f"Direct automated deploy finished ({len(manifest.report_ids)} report(s)).",
            completed_reports=len(artifacts),
            failed_reports=max(0, len(manifest.report_ids) - len(artifacts)),
            batches_ready=1,
            total_batches=1,
        )
        self.repo.append_audit(
            actor,
            "DIRECT_AUTOMATED_RUN_COMPLETED",
            "run",
            run_id,
            correlation_id,
            {"reports": len(manifest.report_ids), "final_state": final_state.value},
        )
        loaded = self.repo.get_run(run_id)
        assert loaded is not None
        return loaded

    def complete_batch_and_advance(
        self,
        run_id: str,
        batch_id: str,
        actor: str,
        notes: str | None,
        correlation_id: str,
    ) -> MigrationRunRecord:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        batch = next((b for b in run.batches if b.batch_id == batch_id), None)
        if not batch:
            raise GovernanceError("BATCH_NOT_FOUND", f"Batch '{batch_id}' not found.", 404)

        manifest = self.repo.get_manifest(run.manifest_id)
        proj = self.repo.get_project(run.project_id)
        assert manifest is not None and proj is not None
        now = datetime.now(timezone.utc)
        dbx = self._databricks_client(proj)

        if batch.wave == 1:
            # Real reconciliation against Databricks Unity Catalog target schema
            existing_uc_names: set[str] = set()
            if dbx:
                try:
                    existing_uc_names = {str(t.get("name", "")).lower() for t in dbx.list_tables(proj.target_catalog, proj.target_schema)}
                except Exception:
                    pass

            validated_metric_views: list[str] = []
            for item in [i for i in run.items if i.batch_id == batch_id]:
                mv_fqn = item.target_object_id or f"{proj.target_catalog}.{proj.target_schema}.mv_{slugify(item.display_name)}"
                short_name = mv_fqn.split(".")[-1].lower()
                found_in_uc = short_name in existing_uc_names
                validated_metric_views.append(mv_fqn)
                integrity_status, integrity_summary = self._artifact_integrity(item, "Staged .tmdl bundle")

                self._save_validation_results(
                    [
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V1",
                            check_name="Artifact Integrity",
                            status=integrity_status,
                            summary=integrity_summary,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V3",
                            check_name="Unity Catalog Metric View Existence",
                            status=CheckStatus.PASS if found_in_uc else CheckStatus.REVIEW,
                            summary=(
                                f"Verified `{mv_fqn}` exists live in Databricks Unity Catalog."
                                if found_in_uc
                                else f"Expected `{mv_fqn}` not yet detected in `{proj.target_catalog}.{proj.target_schema}` — verify Genie Code output name."
                            ),
                            executed_at=now,
                        ),
                    ]
                )
                item.state = "validated" if found_in_uc else "validation_review"
                item.updated_at = now
                self.repo.save_item(item)

            self.repo.update_batch_state(batch_id, "validated")

            # If Wave 2 batches were already pre-staged (Single-Wait mode), don't duplicate them!
            if any(b.wave == 2 for b in run.batches):
                self.repo.update_run(run_id, RunState.WAVE2_AWAITING_OPERATOR, current_wave=2)
                self.repo.append_audit(actor, "STEP_A_SHARED_METRICS_VALIDATED", "run", run_id, correlation_id, {"notes": notes})
                updated = self.repo.get_run(run_id)
                assert updated is not None
                return updated

            # Stage Wave 2: Extract live reports + assemble real clean .pbit files + upload to Databricks UC Volume
            uc_vol_root = proj.staging_volume_path or f"/Volumes/{proj.target_catalog}/{proj.target_schema}/staging"
            genie = TwoWaveGenieEngine(self.settings.staging_root, uc_vol_root, dashboard_folder=self.settings.dashboard_folder)
            local_dir, display_vol = genie.wave_volume_paths(run_id, wave=2, batch_no=1)
            volume_status_msg = ""
            if dbx and uc_vol_root.startswith("/Volumes/"):
                _, volume_status_msg = dbx.ensure_volume(uc_vol_root)
            wave2_batch_id = f"bat_{uuid.uuid4().hex[:8]}"
            wave2_item_ids: list[str] = []
            wave2_artifacts: list[dict[str, Any]] = []
            report_names: list[str] = []
            sanitizer = CleanDataSanitizer(dim_date_table=proj.dim_date_table)

            kind, client, _ = self._source_client(proj)
            reps_meta = {r["report_id"]: r for r in client.list_reports(proj.source_workspace_id)}
            models_meta = {m["model_id"]: m["name"] for m in client.list_semantic_models(proj.source_workspace_id)}

            def _fetch_report_assets(rid: str) -> dict[str, Any]:
                rmeta = reps_meta.get(rid, {"report_id": rid, "name": rid, "model_id": manifest.model_ids[0] if manifest.model_ids else ""})
                mid = rmeta.get("model_id") or (manifest.model_ids[0] if manifest.model_ids else "")
                m_name = models_meta.get(mid, mid)
                m_bundle, l_bundle = self._fetch_live_model_and_layout(proj, mid, m_name, rid, rmeta["name"])
                pdf_bytes, pdf_status = client.export_report_pdf(proj.source_workspace_id, rid)
                return {
                    "rid": rid,
                    "rmeta": rmeta,
                    "m_bundle": m_bundle,
                    "l_bundle": l_bundle,
                    "pdf_bytes": pdf_bytes,
                    "pdf_status": pdf_status,
                }

            if len(manifest.report_ids) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(manifest.report_ids))) as pool:
                    fetched_reports = list(pool.map(_fetch_report_assets, manifest.report_ids))
            else:
                fetched_reports = [_fetch_report_assets(rid) for rid in manifest.report_ids]

            visual_briefs: list[str] = []
            pdf_filenames: list[str] = []
            screenshot_paths: list[str] = []

            for fr in fetched_reports:
                rid = fr["rid"]
                rmeta = fr["rmeta"]
                m_bundle = fr["m_bundle"]
                l_bundle = fr["l_bundle"]
                pdf_bytes: bytes | None = fr["pdf_bytes"]
                pdf_status: str = fr["pdf_status"]
                san = sanitizer.sanitize(m_bundle, l_bundle, views_28d=1, gold_view_resolved_tables=set(m_bundle.m_expressions.keys()))

                item_id = f"itm_{uuid.uuid4().hex[:8]}"
                slug = slugify(rmeta["name"])
                if san.clean_report_json is None:
                    self.repo.save_item(
                        MigrationItemRecord(
                            item_id=item_id,
                            run_id=run_id,
                            batch_id=None,
                            asset_type="report",
                            source_id=rid,
                            display_name=rmeta["name"],
                            readiness_state=ReadinessState.NEEDS_REVIEW,
                            state="skipped",
                            reason_code="PBIR_ENHANCED_OR_NO_LAYOUT",
                            updated_at=now,
                        )
                    )
                    continue

                out_path = str(local_dir / f"{slug}.pbit")
                receipt = self.packager.build_pbit(
                    model_bim=san.clean_model_bim,
                    report_json=san.clean_report_json,
                    out_path=out_path,
                    static_resources=l_bundle.static_resources,
                )

                # Extract visual types, coordinates, and Power BI hex color palette
                vspec = extract_visual_spec_from_pbit(out_path, report_name=rmeta["name"])
                vspec_filename = f"{slug}_visual_spec.json"
                vspec_path = local_dir / vspec_filename
                vspec_path.write_text(json.dumps(vspec, indent=2), encoding="utf-8")

                # Save rendered PDF visual reference if exported
                pdf_filename = ""
                pdf_byte_size = 0
                pdf_uploaded_uc = False
                if pdf_bytes:
                    pdf_filename = f"{slug}.pdf"
                    pdf_path = local_dir / pdf_filename
                    pdf_path.write_bytes(pdf_bytes)
                    pdf_byte_size = len(pdf_bytes)
                    pdf_filenames.append(pdf_filename)

                report_screenshots, screenshot_status = self._stage_screenshots(
                    client, proj.source_workspace_id, rid, slug, local_dir, dbx, display_vol, pdf_bytes
                )
                screenshot_paths.extend(report_screenshots)
                page_descriptions, page_description_status = self._describe_pages(dbx, local_dir, slug)
                pages_brief, pages_path = self._stage_page_descriptions(
                    dbx, local_dir, display_vol, slug, rmeta["name"], page_descriptions, [pg["page_name"] for pg in vspec.get("pages") or []]
                )
                visual_briefs.append(
                    "\n".join(
                        part
                        for part in (
                            format_visual_spec_for_prompt(vspec, pdf_filename=pdf_filename or None),
                            pages_brief,
                        )
                        if part
                    )
                )

                uploaded_uc = False
                upload_error = ""
                if dbx and uc_vol_root.startswith("/Volumes/"):
                    uploaded_uc, upload_detail = dbx.upload_file_to_volume(Path(out_path), f"{display_vol}/{receipt.filename}")
                    if not uploaded_uc:
                        upload_error = upload_detail
                    try:
                        dbx.upload_file_to_volume(vspec_path, f"{display_vol}/{vspec_filename}")
                    except Exception:
                        pass
                    if pdf_filename:
                        try:
                            pdf_uploaded_uc, _ = dbx.upload_file_to_volume(local_dir / pdf_filename, f"{display_vol}/{pdf_filename}")
                        except Exception:
                            pdf_uploaded_uc = False

                wave2_item_ids.append(item_id)
                report_names.append(rmeta["name"])
                wave2_artifacts.append(
                    {
                        "item_id": item_id,
                        "filename": receipt.filename,
                        "sha256": receipt.sha256,
                        "byte_size": receipt.byte_size,
                        "format": receipt.format,
                        "uploaded_to_uc": uploaded_uc,
                        "upload_error": upload_error,
                        "volume_status": volume_status_msg,
                        "stripped_auto_dates": len(san.stripped_local_date_tables),
                        "source_model_fingerprint": model_fingerprint(m_bundle.tmsl_bim),
                        "pdf_filename": pdf_filename,
                        "pdf_byte_size": pdf_byte_size,
                        "pdf_uploaded_to_uc": pdf_uploaded_uc,
                        "pdf_status": pdf_status,
                        "screenshot_paths": report_screenshots,
                        "screenshot_status": screenshot_status,
                        "page_descriptions": page_descriptions,
                        "page_description_status": page_description_status,
                        "page_descriptions_path": pages_path,
                        "visual_spec_filename": vspec_filename,
                        "color_palette": list(vspec.get("color_palette") or [])[:8],
                        "visual_type_counts": dict(vspec.get("visual_type_counts") or {}),
                    }
                )
                self.repo.save_item(
                    MigrationItemRecord(
                        item_id=item_id,
                        run_id=run_id,
                        batch_id=wave2_batch_id,
                        asset_type="report",
                        source_id=rid,
                        display_name=rmeta["name"],
                        readiness_state=san.readiness,
                        artifact_sha256=receipt.sha256,
                        artifact_path=receipt.file_path,
                        target_object_id=None,
                        state="handed_off",
                        updated_at=now,
                    )
                )

            wave2_prompt = genie.generate_wave2_prompt(
                source_workspace=self._live_source_workspace(proj),
                volume_path=display_vol,
                target_catalog=proj.target_catalog,
                target_schema=proj.target_schema,
                validated_metric_views=validated_metric_views,
                report_names=report_names,
                visual_briefs=visual_briefs,
                pdf_filenames=pdf_filenames,
                screenshot_paths=screenshot_paths,
            )
            handoff_file = genie.write_handoff_manifest(
                local_dir,
                {"run_id": run_id, "wave": 2, "manifest_sha256": manifest.sha256, "volume_path": display_vol, "artifacts": wave2_artifacts, "prompt": wave2_prompt},
            )
            if dbx and uc_vol_root.startswith("/Volumes/"):
                try:
                    dbx.upload_file_to_volume(handoff_file, f"{display_vol}/handoff.json")
                except Exception:
                    pass

            self.repo.save_batch(
                BatchRecord(
                    batch_id=wave2_batch_id,
                    run_id=run_id,
                    wave=2,
                    batch_no=1,
                    volume_path=display_vol,
                    generated_prompt=wave2_prompt,
                    state="awaiting_operator",
                    item_ids=wave2_item_ids,
                    artifact_files=wave2_artifacts,
                )
            )
            self.repo.update_run(run_id, RunState.WAVE2_AWAITING_OPERATOR, current_wave=2)
            self.repo.append_audit(actor, "WAVE1_VALIDATED_WAVE2_STAGED", "run", run_id, correlation_id, {"wave2_pbit_count": len(wave2_item_ids), "notes": notes})
        else:
            # Wave 2 live Lakeview Dashboard reconciliation (exact slug OR Genie timestamp/Migrated prefix match)
            live_dashboards = dbx.list_lakeview_dashboards() if dbx else []
            live_dashboards_sorted = sorted(
                live_dashboards,
                key=lambda d: str(d.get("update_time") or d.get("create_time") or ""),
                reverse=True,
            )
            has_open_reviews = False

            for item in [i for i in run.items if i.batch_id == batch_id]:
                target_slug = name_key(item.display_name)
                matched = next(
                    (
                        d for d in live_dashboards_sorted
                        if name_key(str(d.get("display_name") or "")) == target_slug
                    ),
                    None,
                ) or next(
                    (d for d in live_dashboards_sorted if names_match(item.display_name, str(d.get("display_name") or ""))),
                    None,
                )
                found = matched is not None
                similar_names = (
                    []
                    if found or not target_slug
                    else [
                        str(d.get("display_name") or "")
                        for d in live_dashboards_sorted
                        if target_slug in name_key(str(d.get("display_name") or ""))
                    ][:3]
                )
                integrity_status, integrity_summary = self._artifact_integrity(item, "Sanitized .pbit")
                if not found or integrity_status != CheckStatus.PASS:
                    has_open_reviews = True
                self._save_validation_results(
                    [
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V1",
                            check_name="Artifact Integrity",
                            status=integrity_status,
                            summary=integrity_summary,
                            executed_at=now,
                        ),
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V2",
                            check_name="Live Lakeview Dashboard Reconciliation",
                            status=CheckStatus.PASS if found else CheckStatus.REVIEW,
                            summary=(
                                f"Reconciled live Databricks AI/BI Dashboard `{matched.get('dashboard_id')}` ({matched.get('display_name')})."
                                if found
                                else f"No dashboard named exactly '{item.display_name}'. Similar: {', '.join(similar_names)} — rename it to match or accept an exception."
                                if similar_names
                                else "Dashboard not yet matched by display name in Lakeview API — confirm name in Databricks workspace or accept exception."
                            ),
                            executed_at=now,
                        ),
                    ]
                )
                item.target_object_id = str(matched.get("dashboard_id")) if found else None
                item.state = "validated" if found else "validation_review"
                item.updated_at = now
                self.repo.save_item(item)

            self.repo.update_batch_state(batch_id, "validated")
            refreshed_check = self.repo.get_run(run_id)
            assert refreshed_check is not None
            remaining_pending = [b for b in refreshed_check.batches if b.state == "awaiting_operator"]
            if not remaining_pending:
                any_review = has_open_reviews or any(i.state == "validation_review" for i in refreshed_check.items)
                final_state = RunState.COMPLETED_WITH_EXCEPTIONS if any_review else RunState.COMPLETED
                self.repo.update_run(run_id, final_state, current_wave=2)
                self.repo.append_audit(actor, "WAVE2_RECONCILED_AND_VALIDATED", "run", run_id, correlation_id, {"final_state": final_state.value, "notes": notes})
            else:
                self.repo.append_audit(actor, "BATCH_RECONCILED", "batch", batch_id, correlation_id, {"remaining_batches": len(remaining_pending)})

        updated = self.repo.get_run(run_id)
        assert updated is not None
        return updated

    def reconcile_all_batches(
        self,
        run_id: str,
        actor: str,
        notes: str | None,
        correlation_id: str,
    ) -> MigrationRunRecord:
        """One-click verification of all awaiting Step A (Shared Metrics) & Step B / Single-Pass (Dashboards) batches."""
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        pending = sorted(
            [b for b in run.batches if b.state == "awaiting_operator"],
            key=lambda b: (b.wave, b.batch_no),
        )
        for b in pending:
            run = self.complete_batch_and_advance(run_id, b.batch_id, actor, notes, correlation_id)
        return run

    def run_mode(self, run_id: str, proj: MigrationProject | None) -> dict[str, str]:
        return self.run_modes([(run_id, proj)])[run_id]

    def run_modes(self, runs: list[tuple[str, MigrationProject | None]]) -> dict[str, dict[str, str]]:
        cli_runs = {
            e.resource_id if e.action == "GENIE_CLI_PARALLEL_STARTED" else str(e.payload.get("run_id") or "")
            for e in self.repo.list_audit(limit=5000)
            if e.action in ("GENIE_CLI_PARALLEL_STARTED", "GENIE_CLI_BATCH_STARTED")
        }
        return {
            run_id: run_execution_mode(proj, run_id in cli_runs or bool(self.cli_runner.get_run_jobs(run_id)))
            for run_id, proj in runs
        }

    def _report_item(self, run_id: str, item_id: str) -> tuple[MigrationRunRecord, MigrationProject, MigrationItemRecord]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)
        return run, proj, item

    @staticmethod
    def _staged_model_bim(item: MigrationItemRecord) -> dict[str, Any] | None:
        if not item.artifact_path or not Path(item.artifact_path).is_file():
            return None
        try:
            with zipfile.ZipFile(item.artifact_path) as zf:
                raw = zf.read("DataModelSchema")
        except (KeyError, zipfile.BadZipFile):
            return None
        for encoding in ("utf-16-le", "utf-8-sig", "utf-8"):
            try:
                return json.loads(raw.decode(encoding).lstrip("\ufeff"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
        return None

    def _item_source_model(
        self, run: MigrationRunRecord, proj: MigrationProject, item: MigrationItemRecord, reports: list[dict[str, Any]] | None = None
    ) -> tuple[str, dict[str, Any] | None, str]:
        artifact = next((af for b in run.batches for af in b.artifact_files if af.get("item_id") == item.item_id), {})
        staged_fp = str(artifact.get("source_model_fingerprint") or "")
        try:
            kind, client, cfg = self._source_client(proj)
            listing = reports if reports is not None else client.list_reports(proj.source_workspace_id)
            report = next((r for r in listing if r.get("report_id") == item.source_id), None)
            if not report or not report.get("model_id"):
                return staged_fp, None, "the source report or its semantic model was not found in the Power BI workspace"
            if kind == "fabric_git":
                return staged_fp, FabricGitExtractor(cfg["local_repo_path"]).fetch_model(proj.source_workspace_id, report["model_id"]).tmsl_bim, ""
            assert isinstance(client, LiveFabricClient)
            return staged_fp, client.fetch_model_definition(proj.source_workspace_id, report["model_id"], str(report.get("model_name") or "")).tmsl_bim, ""
        except Exception as exc:
            return staged_fp, None, str(exc)[:240]

    def run_source_drift(self, run_id: str) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        try:
            _, client, _ = self._source_client(proj)
            listing: list[dict[str, Any]] | None = client.list_reports(proj.source_workspace_id)
        except Exception:
            listing = None
        items: dict[str, dict[str, Any]] = {}
        for item in [i for i in run.items if i.asset_type == "report"]:
            staged_fp, current_bim, error = self._item_source_model(run, proj, item, listing)
            current_fp = model_fingerprint(current_bim) if current_bim else ""
            if not staged_fp:
                status, detail = "unknown", "No fingerprint was recorded at staging; re-stage to track drift."
            elif not current_fp:
                status, detail = "unknown", f"Could not read the current source model: {error}"
            elif staged_fp != current_fp:
                status, detail = "stale", "STALE_SOURCE: the Power BI semantic model changed after migration."
            else:
                status, detail = "current", "Source model matches the staged version."
            items[item.item_id] = {"status": status, "detail": detail}
        return {"run_id": run_id, "checked_at": datetime.now(timezone.utc).isoformat(), "items": items}

    def _security_signoff(self, item_id: str) -> dict[str, Any] | None:
        event = next(
            (e for e in self.repo.list_audit(limit=5000) if e.action == "SECURITY_SIGNOFF" and e.resource_id == item_id),
            None,
        )
        return {"actor": event.actor, "at": event.occurred_at.isoformat(), "note": event.payload.get("note", "")} if event else None

    def get_item_security_checks(self, run_id: str, item_id: str) -> dict[str, Any]:
        run, proj, item = self._report_item(run_id, item_id)
        staged_fp, current_bim, drift_error = self._item_source_model(run, proj, item)
        roles_source = current_bim or self._staged_model_bim(item)
        dbx = self._databricks_client(proj)
        schemas: list[str] = []
        if dbx and _is_lakeview_id(item.target_object_id):
            live = dbx.get_lakeview_dashboard(str(item.target_object_id)) or {}
            for ds in parse_dashboard(live.get("serialized_dashboard")).get("datasets") or []:
                sql = "".join(str(x) for x in ds.get("queryLines") or []) or str(ds.get("query") or "")
                for cat, sch in re.findall(r"`?([A-Za-z0-9_]+)`?\.`?([A-Za-z0-9_]+)`?\.`?[A-Za-z0-9_]+`?", sql):
                    if f"{cat}.{sch}" not in schemas:
                        schemas.append(f"{cat}.{sch}")
        schema_fqn = schemas[0] if schemas else f"{proj.target_catalog}.{proj.target_schema}"
        grants: list[dict[str, str]] | None = None
        grants_error = "no Databricks connection"
        uc_row_filters: list[str] | None = None
        if dbx:
            cat, _, sch = schema_fqn.partition(".")
            try:
                grants = []
                for securable, target in (("SCHEMA", f"`{cat}`.`{sch}`"), ("CATALOG", f"`{cat}`")):
                    rows = dbx.execute_sql(proj.target_warehouse_path, f"SHOW GRANTS ON {securable} {target}")
                    grants.extend(
                        {
                            "principal": str(r.get("Principal") or r.get("principal") or ""),
                            "privilege": str(r.get("ActionType") or r.get("action_type") or "").upper(),
                            "securable": securable.lower(),
                        }
                        for r in rows
                    )
            except Exception as exc:
                grants = None
                grants_error = str(exc)[:240]
            try:
                rows = dbx.execute_sql(proj.target_warehouse_path, f"SELECT * FROM `{cat}`.information_schema.row_filters")
                uc_row_filters = sorted(
                    {
                        ".".join(str(v) for k, v in r.items() if k.endswith(("_catalog", "_schema", "_name")) and k.startswith(("table", "target")))
                        for r in rows
                        if sch in {str(v) for v in r.values()}
                    }
                )
            except Exception:
                uc_row_filters = None
        checks = build_security_checks(
            roles=rls_roles(roles_source) if roles_source else None,
            roles_error=drift_error or "the staged report has no model schema",
            uc_row_filters=uc_row_filters,
            grants=grants,
            grants_error=grants_error,
            schema_fqn=schema_fqn,
            embed_credentials=self.settings.publish_embed_credentials,
            staged_fingerprint=staged_fp,
            current_fingerprint=model_fingerprint(current_bim) if current_bim else "",
            drift_error=drift_error,
            signoff=self._security_signoff(item_id),
        )
        return {"run_id": run_id, "item_id": item_id, "report_name": item.display_name, "schemas": schemas or [schema_fqn], "checks": checks}

    def signoff_item_security(self, run_id: str, item_id: str, actor: str, note: str, correlation_id: str) -> dict[str, Any]:
        self._report_item(run_id, item_id)
        self.repo.append_audit(actor, "SECURITY_SIGNOFF", "item", item_id, correlation_id, {"run_id": run_id, "note": note})
        return {"signoff": self._security_signoff(item_id)}

    def build_evidence_pack(self, run_id: str, item_id: str) -> tuple[str, bytes]:
        run, proj, item = self._report_item(run_id, item_id)
        files: dict[str, bytes] = {}

        def _json(name: str, value: Any) -> None:
            files[name] = json.dumps(value, indent=2, default=str).encode("utf-8")

        report = self.get_item_validation_report(run_id, item_id)
        _json("validation_report.json", report)
        try:
            _json("security_checks.json", self.get_item_security_checks(run_id, item_id))
        except Exception as exc:
            _json("security_checks.json", {"error": str(exc)[:300]})
        _json(
            "validation_evidence.json",
            [e.model_dump(mode="json") for e in self.repo.list_validation_results(run_id) if e.item_id == item_id or e.asset_name == item.display_name],
        )
        _json(
            "audit_events.json",
            [e.model_dump(mode="json") for e in self.repo.list_audit(limit=5000) if e.resource_id in (run_id, item_id) or e.payload.get("run_id") == run_id],
        )
        _json("rollback_snapshots.json", [s for s in self.repo.list_rollback_snapshots(run_id, include_payload=False) if s.get("item_id") == item_id])
        _json("item.json", item.model_dump(mode="json"))
        _json("project.json", proj.model_dump(mode="json", exclude={"source_account_id", "target_account_id"}))
        dbx = self._databricks_client(proj)
        if dbx and _is_lakeview_id(item.target_object_id):
            live = dbx.get_lakeview_dashboard(str(item.target_object_id)) or {}
            if live.get("serialized_dashboard"):
                files["live_dashboard.lvdash.json"] = json.dumps(parse_dashboard(live["serialized_dashboard"]), indent=2).encode("utf-8")
        if item.artifact_path and Path(item.artifact_path).is_file():
            staged = Path(item.artifact_path)
            for extra in [staged, staged.with_suffix(".pdf"), staged.parent / f"{staged.stem}_visual_spec.json", staged.parent / f"{staged.stem}_pages.md"]:
                if extra.is_file():
                    files[f"source/{extra.name}"] = extra.read_bytes()
        _json("manifest.json", {
            "run_id": run_id,
            "item_id": item_id,
            "report_name": item.display_name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
        })
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        return f"evidence_pack_{slugify(item.display_name)}_{run_id}.zip", buffer.getvalue()

    def tenant_overview(self, account_id: str = "", refresh: bool = False) -> dict[str, Any]:
        fabric_rows = [r for r in self.repo.list_account_rows("fabric")]
        row = next((r for r in fabric_rows if r["account_id"] == account_id), None) if account_id else (fabric_rows[0] if fabric_rows else None)
        if not row:
            raise GovernanceError("ACCOUNT_NOT_CONFIGURED", "Add a Microsoft Fabric account in Accounts & Settings to scan the tenant.", 400)
        key = row["account_id"]
        with self._tenant_lock:
            job = self._tenant_jobs.get(key)
            if job and (job["status"] == "running" or not refresh):
                return {"account_id": key, "account_name": row["name"], **job}
            self._tenant_jobs[key] = {"status": "running", "started_at": datetime.now(timezone.utc).isoformat(), "result": None}

        def _scan() -> None:
            try:
                _, cfg, sec = self._resolve_account(key)
                result = TenantScanner.from_fabric_client(LiveFabricClient(cfg, sec)).scan()
                state = {"status": "done", "result": result}
            except Exception as exc:
                state = {"status": "done", "result": {"status": "error", "error": {"code": "scan_failed", "message": str(exc)[:300], "remediation": []}, "notes": [], "totals": {"domains": 0, "workspaces": 0, "semanticModels": 0, "reports": 0}, "domains": []}}
            with self._tenant_lock:
                self._tenant_jobs[key] = {**self._tenant_jobs.get(key, {}), **state, "finished_at": datetime.now(timezone.utc).isoformat()}

        threading.Thread(target=_scan, daemon=True).start()
        with self._tenant_lock:
            return {"account_id": key, "account_name": row["name"], **self._tenant_jobs[key]}

    def live_sync_status(self, run_id: str, since: str = "") -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)
        if not dbx:
            raise GovernanceError("NO_DATABRICKS_ACCOUNT", "No target Databricks account is configured for this project.", 409)
        since_key = since.strip() or run.created_at.isoformat()
        dashboards = [
            d for d in dbx.list_lakeview_dashboards()
            if d.get("dashboard_id") and str(d.get("lifecycle_state") or "ACTIVE") == "ACTIVE"
        ]
        dashboards.sort(key=lambda d: str(d.get("update_time") or d.get("create_time") or ""), reverse=True)
        reports = [i for i in run.items if i.asset_type == "report"]
        items: list[dict[str, Any]] = []
        for item in reports:
            match = next(
                (
                    d for d in dashboards
                    if (item.target_object_id and d.get("dashboard_id") == item.target_object_id)
                    or names_match(item.display_name, str(d.get("display_name") or ""))
                ),
                None,
            )
            if match and not match.get("update_time"):
                detail = dbx.get_lakeview_dashboard(str(match["dashboard_id"])) or {}
                match = {**match, "update_time": detail.get("update_time")}
            changed_at = str((match or {}).get("update_time") or (match or {}).get("create_time") or "")
            synced = bool(match) and (not since_key or _parse_ts(changed_at) >= _parse_ts(since_key))
            items.append(
                {
                    "item_id": item.item_id,
                    "report_name": item.display_name,
                    "synced": synced,
                    "dashboard_id": str(match["dashboard_id"]) if match else "",
                    "dashboard_name": str(match.get("display_name") or "") if match else "",
                    "synced_at": changed_at if synced else "",
                    "url": f"https://{dbx.host}/dashboardsv3/{match['dashboard_id']}" if match else "",
                }
            )
        synced_count = sum(1 for i in items if i["synced"])
        return {
            "run_id": run_id,
            "since": since_key,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "total": len(items),
            "synced": synced_count,
            "percent": round(100 * synced_count / len(items)) if items else 0,
            "items": items,
        }

    def apply_item_fidelity_fixes(self, run_id: str, item_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)
        target_id = item.target_object_id or ""
        dbx = self._databricks_client(proj)
        if not dbx or not _is_lakeview_id(target_id):
            raise GovernanceError("NO_LIVE_DASHBOARD", f"'{item.display_name}' has no live Databricks dashboard yet.", 409)
        if not item.artifact_path or not Path(item.artifact_path).exists():
            raise GovernanceError("NO_SOURCE_REPORT", f"The Power BI source of '{item.display_name}' is not staged.", 409)
        live = dbx.get_lakeview_dashboard(target_id)
        previous = str((live or {}).get("serialized_dashboard") or "")
        if not previous:
            raise GovernanceError("NO_LIVE_DASHBOARD", f"Dashboard `{target_id}` could not be read.", 502)
        vspec = extract_visual_spec_from_pbit(item.artifact_path, report_name=item.display_name)
        result = apply_fidelity_fixes(vspec, parse_dashboard(previous))
        summary = {"dashboard_id": target_id, "changes": result["changes"], "not_applied": result["not_applied"], "updated": False}
        if result["changes"]:
            ok, detail = dbx.restore_lakeview_dashboard(target_id, json.dumps(result["doc"]), proj.target_warehouse_path)
            if not ok:
                raise GovernanceError("DATABRICKS_DEPLOY_FAILED", detail, 502)
            self.repo.save_rollback_snapshot(
                run_id=run_id,
                item_id=item_id,
                asset_type="dashboard",
                display_name=item.display_name,
                target_object_id=target_id,
                action_taken="updated",
                previous_payload=previous,
            )
            summary["updated"] = True
        self.repo.append_audit(actor, "FIDELITY_FIXES_APPLIED", "item", item_id, correlation_id, summary)
        return summary

    def _collect_item_image_paths(
        self,
        run: MigrationRunRecord,
        item_id: str,
        *,
        include_target: bool = False,
        max_source_images: int = 4,
    ) -> list[str]:
        """Collects local PNG visual references for a report item (exported Fabric PNGs first, then PDF render fallback)."""
        imgs: list[str] = []
        item = next((i for i in run.items if i.item_id == item_id), None)
        # 1. Directly read locally saved Fabric PNG screenshots in <staging_dir>/screenshots/<slug>_page*.png
        if item and item.artifact_path:
            shots_dir = Path(item.artifact_path).parent / "screenshots"
            stem = Path(item.artifact_path).stem
            if shots_dir.exists():
                for shot in sorted(shots_dir.glob(f"{stem}_page*.png")):
                    if shot.is_file() and shot.stat().st_size > 0 and str(shot) not in imgs:
                        imgs.append(str(shot))
                    if len(imgs) >= max_source_images:
                        break
        # 2. Also check any local paths listed in artifact_files
        if len(imgs) < max_source_images:
            for b in run.batches:
                for af in b.artifact_files:
                    if af.get("item_id") != item_id:
                        continue
                    for sp in af.get("screenshot_paths") or []:
                        if sp and Path(sp).exists() and sp not in imgs:
                            imgs.append(sp)
                        if len(imgs) >= max_source_images:
                            break
        # 3. If no pre-extracted PNG screenshots exist, render pages from attached PDF reference
        if not imgs and item and item.artifact_path:
            pdf_p = Path(item.artifact_path).with_suffix(".pdf")
            if pdf_p.exists():
                for rendered in render_pdf_to_pngs(pdf_p, max_pages=max_source_images):
                    if rendered not in imgs:
                        imgs.append(rendered)
        if include_target and item:
            qa_dir = Path(item.artifact_path).parent if item.artifact_path else Path(self.settings.staging_root) / "runs" / run.run_id
            tgt = qa_dir / f"{slugify(item.display_name)}_target_screen.png"
            if tgt.exists() and str(tgt) not in imgs:
                imgs.append(str(tgt))
        return imgs

    def _collect_batch_image_paths(self, run: MigrationRunRecord, batch: BatchRecord) -> list[str]:
        """Collects up to 4 source visual reference PNGs across the reports in a Wave 2 batch."""
        imgs: list[str] = []
        per_report = 4 if len(batch.artifact_files) <= 1 else 2
        for af in batch.artifact_files:
            iid = str(af.get("item_id") or "")
            if not iid:
                continue
            for p in self._collect_item_image_paths(run, iid, include_target=False, max_source_images=per_report):
                if p not in imgs:
                    imgs.append(p)
                if len(imgs) >= 4:
                    return imgs
        return imgs

    def _build_genie_post_verify(
        self,
        run: MigrationRunRecord,
        batch: BatchRecord,
    ) -> Any:
        """Returns a lightweight post-run SQL check (`DESCRIBE QUERY`) callback for a Wave 2 Genie CLI batch."""
        if batch.wave != 2:
            return None
        proj = self.repo.get_project(run.project_id)
        if not proj:
            return None
        batch_items = [i for i in run.items if i.item_id in set(batch.item_ids) and i.asset_type == "report"]
        if not batch_items:
            return None

        def _verify() -> str | None:
            dbx = self._databricks_client(proj)
            if not dbx:
                return None
            dashboards = dbx.list_lakeview_dashboards() or []
            if not dashboards:
                return None
            issues: list[str] = []
            checked_dash_ids: list[str] = []
            uc_prefix = f"{proj.target_catalog}.{proj.target_schema}" if (proj.target_catalog and proj.target_schema) else proj.target_catalog

            for it in batch_items:
                matched = next(
                    (
                        d
                        for d in dashboards
                        if (it.target_object_id and d.get("dashboard_id") == it.target_object_id)
                        or names_match(it.display_name, str(d.get("display_name") or ""))
                    ),
                    None,
                )
                if not matched or not matched.get("dashboard_id"):
                    continue
                did = str(matched["dashboard_id"])
                checked_dash_ids.append(did)
                live_dash = dbx.get_lakeview_dashboard(did)
                if not live_dash or not live_dash.get("serialized_dashboard"):
                    continue
                try:
                    doc = json.loads(str(live_dash["serialized_dashboard"]))
                except Exception:
                    continue
                for ds in doc.get("datasets") or []:
                    if not isinstance(ds, dict):
                        continue
                    qlines = ds.get("queryLines")
                    sql = ("".join(str(x) for x in qlines) if isinstance(qlines, list) else str(ds.get("query") or "")).strip().rstrip(";")
                    if not sql or ":" in sql:
                        continue
                    try:
                        dbx.describe_query(sql)
                    except Exception as exc:
                        ds_label = str(ds.get("displayName") or ds.get("name") or "dataset")
                        err_short = " ".join(str(exc).split())[:300]
                        issues.append(f"Dashboard `{did}` (`{it.display_name}`), dataset `{ds_label}`: {err_short}")

            if not issues:
                return None

            return (
                f"Post-run SQL verification (`DESCRIBE QUERY`) detected {len(issues)} dataset compile error(s) in the deployed Databricks AI/BI Dashboard(s) "
                f"({', '.join(f'`{d}`' for d in checked_dash_ids)}).\n"
                f"Fix EVERY error in place (update the existing dashboard without creating duplicates) using 3-part fully-qualified Unity Catalog table names (`{uc_prefix}.<table>`) "
                "and re-verify every query before publishing:\n"
                + "\n".join(f"- {iss}" for iss in issues[:12])
            )

        return _verify

    def run_batch_via_genie_cli(
        self,
        run_id: str,
        batch_id: str,
        actor: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        batch = next((b for b in run.batches if b.batch_id == batch_id), None)
        if not batch:
            raise GovernanceError("BATCH_NOT_FOUND", f"Batch '{batch_id}' not found.", 404)
        img_paths = self._collect_batch_image_paths(run, batch) if batch.wave == 2 else []
        post_verify_fn = self._build_genie_post_verify(run, batch)
        try:
            job = self.cli_runner.start_batch(
                run_id,
                batch_id,
                batch.generated_prompt,
                image_paths=img_paths,
                post_verify_fn=post_verify_fn,
            )
        except RuntimeError as exc:
            raise GovernanceError("GENIE_CLI_UNAVAILABLE", str(exc), 400) from exc
        self.repo.append_audit(
            actor,
            "GENIE_CLI_BATCH_STARTED",
            "batch",
            batch_id,
            correlation_id,
            {"run_id": run_id, "attached_images": len(img_paths)},
        )
        return job

    def run_all_batches_via_genie_cli(
        self,
        run_id: str,
        actor: str,
        correlation_id: str,
    ) -> list[dict[str, Any]]:
        """Runs all awaiting dashboard batches concurrently via local `genie exec` (or Step A first if pending)."""
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        pending = sorted([b for b in run.batches if b.state == "awaiting_operator"], key=lambda b: (b.wave, b.batch_no))
        if not pending:
            raise GovernanceError("NO_PENDING_BATCHES", "No awaiting batches to run in Genie Code CLI.", 400)
        # If Step A (wave=1) is awaiting, run Step A first so shared Metric Views exist before Step B parallelizes
        w1 = [b for b in pending if b.wave == 1]
        targets = w1 if w1 else pending
        try:
            batch_specs = [
                (
                    b.batch_id,
                    b.generated_prompt,
                    self._collect_batch_image_paths(run, b) if b.wave == 2 else [],
                    self._build_genie_post_verify(run, b),
                )
                for b in targets
            ]
            jobs = self.cli_runner.start_batches_parallel(run_id, batch_specs)
        except RuntimeError as exc:
            raise GovernanceError("GENIE_CLI_UNAVAILABLE", str(exc), 400) from exc
        self.repo.append_audit(actor, "GENIE_CLI_PARALLEL_STARTED", "run", run_id, correlation_id, {"batch_count": len(jobs)})
        return jobs

    def run_live_parity_check(
        self,
        run_id: str,
        actor: str,
        correlation_id: str,
    ) -> list[ValidationResultRecord]:
        """
        Executes live numeric parity checks in Step 6:
        Runs the primary compiled KPI SQL on Databricks SQL Warehouse and compares it against
        Power BI's live DAX query (`executeQueries`) where supported.
        """
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)
        if not dbx:
            raise GovernanceError("TARGET_ACCOUNT_REQUIRED", "No target Databricks account configured for live parity.", 400)

        kind, client, _ = self._source_client(proj)
        now = datetime.now(timezone.utc)
        new_results: list[ValidationResultRecord] = []
        hp = dbx._resolve_warehouse_http_path()

        report_items = [i for i in run.items if i.asset_type == "report" and i.artifact_path and Path(i.artifact_path).exists()]
        mv_items = [i for i in run.items if i.asset_type == "semantic_model" and i.target_object_id]
        avail_map = self._persisted_availability_map(proj.project_id)

        for item in report_items:
            try:
                avail_rec = avail_map.get(item.source_id) or {}
                data_schema, uc_tables, cols_map, _ = self._resolve_report_data_schema(
                    dbx,
                    proj.target_catalog,
                    proj.target_schema,
                    item.display_name,
                    preferred_schema=avail_rec.get("matched_schema"),
                )
                # Prefer querying the deployed Unity Catalog Metric View (MEASURE(...)) when present!
                mv_fqn_for_item = ""
                rep_slug = slugify(item.display_name)
                matched_mv_item = next(
                    (
                        mi
                        for mi in mv_items
                        if slugify(mi.display_name) == rep_slug
                        or rep_slug in slugify(mi.display_name)
                        or slugify(mi.display_name) in rep_slug
                    ),
                    mv_items[0] if len(mv_items) == 1 else None,
                )
                if matched_mv_item and matched_mv_item.target_object_id:
                    mv_fqn_for_item = matched_mv_item.target_object_id

                mv_spec_parity = (
                    build_metric_view_from_pbit(
                        view_base_name=mv_fqn_for_item.split(".")[-1] if mv_fqn_for_item else item.display_name,
                        target_catalog=mv_fqn_for_item.split(".")[0] if mv_fqn_for_item.count(".") == 2 else proj.target_catalog,
                        target_schema=mv_fqn_for_item.split(".")[1] if mv_fqn_for_item.count(".") == 2 else data_schema,
                        source_catalog=proj.target_catalog,
                        source_schema=data_schema,
                        pbit_path=item.artifact_path or "",
                        available_uc_tables=uc_tables,
                        table_columns_map=cols_map,
                    )
                    if mv_fqn_for_item
                    else None
                )
                lvdash_json = build_lvdash_from_pbit(
                    pbit_path=item.artifact_path or "",
                    display_name=item.display_name,
                    target_catalog=proj.target_catalog,
                    target_schema=data_schema,
                    available_uc_tables=uc_tables,
                    table_columns_map=cols_map,
                    metric_view=mv_spec_parity,
                )
                doc = json.loads(lvdash_json)
                datasets = doc.get("datasets") or []
                if not datasets:
                    continue

                counter_names = [
                    w["queries"][0]["query"]["datasetName"]
                    for pg in doc.get("pages") or []
                    for lay in pg.get("layout") or []
                    if ((w := lay.get("widget") or {}).get("spec") or {}).get("widgetType") == "counter" and w.get("queries")
                ]
                counters = [d for name in dict.fromkeys(counter_names) for d in datasets if d["name"] == name]
                for chosen_ds in (counters or datasets[:1])[:PARITY_MAX_KPIS]:
                    dbx_sql = (chosen_ds.get("queryLines") or [""])[0]
                    try:
                        dbx_rows = dbx.execute_sql(hp, dbx_sql)
                    except Exception:
                        # If Metric View wasn't deployed yet on Databricks, gracefully fall back to direct table SQL
                        if mv_spec_parity is not None:
                            fallback_doc = json.loads(
                                build_lvdash_from_pbit(
                                    pbit_path=item.artifact_path or "",
                                    display_name=item.display_name,
                                    target_catalog=proj.target_catalog,
                                    target_schema=data_schema,
                                    available_uc_tables=uc_tables,
                                    table_columns_map=cols_map,
                                )
                            )
                            fb_ds = next(
                                (d for d in (fallback_doc.get("datasets") or []) if d.get("displayName") == chosen_ds.get("displayName")),
                                (fallback_doc.get("datasets") or [chosen_ds])[0],
                            )
                            dbx_sql = (fb_ds.get("queryLines") or [""])[0]
                            dbx_rows = dbx.execute_sql(hp, dbx_sql)
                        else:
                            raise
                    dbx_val: float | None = None
                    if dbx_rows:
                        first_val = next(iter(dbx_rows[0].values()), None)
                        try:
                            dbx_val = float(first_val) if first_val is not None else None
                        except Exception:
                            dbx_val = None

                    # Optionally query Power BI live DAX (now supporting visual-level filters via CALCULATE + TREATAS!)
                    pbi_val: float | None = None
                    pbi_dax = ""
                    pbi_note = ""
                    parity_targets = extract_parity_targets_from_pbit(item.artifact_path or "")
                    ds_title_low = str(chosen_ds.get("displayName") or "").strip().lower()
                    matched_card = next(
                        (c for c in parity_targets["cards"] if c["title"].strip().lower() == ds_title_low),
                        None,
                    )
                    card_filters = (matched_card or {}).get("filters") or []
                    if kind == "fabric" and isinstance(client, LiveFabricClient):
                        try:
                            reps = client.list_reports(proj.source_workspace_id)
                            rep_m = next((r for r in reps if r["report_id"] == item.source_id), None)
                            ds_id = (rep_m or {}).get("model_id") or ""
                            if ds_id:
                                meas_name = str(chosen_ds.get("displayName") or "")
                                all_meas = parity_targets["model_measures"]
                                card_measure = (matched_card or {}).get("measure") or card_measures_by_title(item.artifact_path or "").get(ds_title_low)
                                target_meas = select_parity_measure(card_measure or meas_name, all_meas)
                                if target_meas:
                                    if re.search(r"\bWHERE\b", dbx_sql, re.IGNORECASE) and not card_filters:
                                        pbi_note = "the card has a visual filter not expressible in simple DAX TREATAS"
                                    else:
                                        pbi_dax = build_dax_kpi_query(target_meas, card_filters)
                                        pbi_rows = client.execute_dax(proj.source_workspace_id, ds_id, pbi_dax)
                                        if pbi_rows:
                                            raw_v = next(iter(pbi_rows[0].values()), None)
                                            if raw_v is not None:
                                                pbi_val = float(raw_v)
                                else:
                                    pbi_note = f"no Power BI measure named '{meas_name}' in the source model"
                            else:
                                pbi_note = "report is not bound to a semantic model"
                        except Exception as pbi_exc:
                            pbi_note = f"Power BI live DAX query unavailable ({str(pbi_exc)[:90]})"
                    else:
                        pbi_note = "source is not a live Fabric connection"

                    status, summary, diffs = classify_live_parity(
                        str(chosen_ds.get("displayName") or "KPI"), pbi_val, dbx_val, pbi_note
                    )

                    new_results.append(
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V4",
                            check_name="Live KPI Parity (Databricks SQL vs Power BI)",
                            status=status,
                            pbi_query=pbi_dax or None,
                            dbx_query=dbx_sql,
                            summary=summary,
                            diffs=diffs,
                            executed_at=now,
                        )
                    )

                # --- EXPANDED PARITY: Charts & Tables (Grouped Grain: GROUP BY vs SUMMARIZECOLUMNS) ---
                ds_id_pbi = ""
                if kind == "fabric" and isinstance(client, LiveFabricClient):
                    try:
                        reps_p = client.list_reports(proj.source_workspace_id)
                        rep_mp = next((r for r in reps_p if r["report_id"] == item.source_id), None)
                        ds_id_pbi = str((rep_mp or {}).get("model_id") or "")
                    except Exception:
                        ds_id_pbi = ""

                parity_targets = extract_parity_targets_from_pbit(item.artifact_path or "")
                chart_ds_by_title = {str(d.get("displayName") or "").strip().lower(): d for d in datasets}
                for ch in parity_targets["charts"][:5]:
                    ch_ds = chart_ds_by_title.get(ch["title"].strip().lower())
                    if not ch_ds:
                        continue
                    ch_sql = (ch_ds.get("queryLines") or [""])[0]
                    if not ch_sql:
                        continue
                    try:
                        dbx_ch_rows = dbx.execute_sql(hp, ch_sql)
                    except Exception:
                        continue
                    pbi_ch_rows: list[dict[str, Any]] = []
                    pbi_ch_dax = ""
                    target_m = select_parity_measure(ch["measure"], parity_targets["model_measures"])
                    if ds_id_pbi and target_m and isinstance(client, LiveFabricClient):
                        pbi_ch_dax = build_dax_grouped_query(
                            dim_entity=ch["dim_entity"],
                            dim_col=ch["dim_col"],
                            measure_name=target_m,
                            series_entity=ch.get("series_entity") or "",
                            series_col=ch.get("series_col") or "",
                            filters=ch.get("filters") or [],
                        )
                        try:
                            pbi_ch_rows = client.execute_dax(proj.source_workspace_id, ds_id_pbi, pbi_ch_dax)
                        except Exception:
                            pbi_ch_rows = []
                    k_cnt = 2 if ch.get("series_col") else 1
                    grain = f"{ch['dim_col']} x {ch['series_col']}" if ch.get("series_col") else ch["dim_col"]
                    c_stat, c_sum, c_diffs = compare_grouped_rows(
                        ch["title"], ch["measure"], grain, pbi_ch_rows, dbx_ch_rows, key_count=k_cnt
                    )
                    new_results.append(
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V4_CHART",
                            check_name="Grouped Chart/Table Parity",
                            status=c_stat,
                            pbi_query=pbi_ch_dax or None,
                            dbx_query=ch_sql,
                            summary=c_sum,
                            diffs=c_diffs,
                            executed_at=now,
                        )
                    )

                # --- EXPANDED PARITY: Slicers & Global Filters (Distinct Option Domain Parity) ---
                from migration_factory.packager.lvdash_builder import (
                    _match_uc_col,
                    _match_uc_table,
                )

                for sl in parity_targets["slicers"][:3]:
                    uc_t = _match_uc_table(sl["entity"], uc_tables)
                    uc_c, _ = _match_uc_col(sl["col"], cols_map.get(uc_t))
                    sl_sql = f"SELECT DISTINCT `{uc_c}` FROM `{proj.target_catalog}`.`{data_schema}`.`{uc_t}` WHERE `{uc_c}` IS NOT NULL ORDER BY 1 LIMIT 100"
                    try:
                        dbx_sl_rows = dbx.execute_sql(hp, sl_sql)
                        dbx_vals = [str(next(iter(r.values()))) for r in dbx_sl_rows if r]
                    except Exception:
                        continue
                    pbi_vals: list[str] = []
                    sl_dax = ""
                    if ds_id_pbi and isinstance(client, LiveFabricClient):
                        sl_dax = build_dax_slicer_values_query(sl["entity"], sl["col"])
                        try:
                            pbi_sl_rows = client.execute_dax(proj.source_workspace_id, ds_id_pbi, sl_dax)
                            pbi_vals = [str(next(iter(r.values()))) for r in pbi_sl_rows if r]
                        except Exception:
                            pbi_vals = []
                    s_stat, s_sum, s_diffs = compare_slicer_domain(sl["title"], pbi_vals, dbx_vals)
                    new_results.append(
                        ValidationResultRecord(
                            evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                            run_id=run_id,
                            item_id=item.item_id,
                            asset_name=item.display_name,
                            check_code="V4_SLICER",
                            check_name="Slicer / Filter Domain Parity",
                            status=s_stat,
                            pbi_query=sl_dax or None,
                            dbx_query=sl_sql,
                            summary=s_sum,
                            diffs=s_diffs,
                            executed_at=now,
                        )
                    )
            except Exception as exc:
                new_results.append(
                    ValidationResultRecord(
                        evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                        run_id=run_id,
                        item_id=item.item_id,
                        asset_name=item.display_name,
                        check_code="V4",
                        check_name="Live Numeric Parity (Databricks SQL vs Power BI)",
                        status=CheckStatus.FAIL,
                        summary=f"Live parity query failed: {exc}",
                        executed_at=now,
                    )
                )

        if new_results:
            self._save_validation_results(new_results)
        self._recompute_run_and_item_states(run_id)
        self.repo.append_audit(actor, "LIVE_NUMERIC_PARITY_EXECUTED", "run", run_id, correlation_id, {"checks": len(new_results)})
        return self.repo.list_validation_results(run_id)

    def get_item_validation_report(self, run_id: str, item_id: str) -> dict[str, Any]:
        """Builds the full Step 6 Validation Report (Layer 1 Structural Audit + Parity + optional Layer 2 Vision QA)."""
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)

        vspec: dict[str, Any] = {}
        if item.artifact_path and Path(item.artifact_path).exists():
            vspec = extract_visual_spec_from_pbit(item.artifact_path, report_name=item.display_name)

        dbx = self._databricks_client(proj)
        target_serialized: str | None = None
        target_name = item.display_name
        target_id = item.target_object_id or ""
        if dbx and _is_lakeview_id(target_id):
            live_dash = dbx.get_lakeview_dashboard(target_id)
            if live_dash:
                target_serialized = live_dash.get("serialized_dashboard")
                target_name = str(live_dash.get("display_name") or item.display_name)

        all_ev = self.repo.list_validation_results(run_id)
        item_ev = [e for e in all_ev if e.item_id == item_id or e.asset_name == item.display_name]

        report = build_structural_visual_audit(
            report_name=item.display_name,
            source_visual_spec=vspec,
            target_serialized_dashboard=target_serialized,
            parity_records=item_ev,
            target_dashboard_id=target_id if _is_lakeview_id(target_id) else "",
            target_dashboard_name=target_name,
        )

        # Attach source PDF/PNG and any saved target screenshot + Layer 2 Vision AI QA
        has_source_pdf = any(
            af.get("item_id") == item_id and bool(af.get("pdf_filename"))
            for b in run.batches
            for af in b.artifact_files
        )
        source_screenshots = next(
            (af.get("screenshot_paths") or [] for b in run.batches for af in b.artifact_files if af.get("item_id") == item_id),
            [],
        )
        qa_dir = Path(item.artifact_path).parent if item.artifact_path else Path(self.settings.staging_root) / "runs" / run_id
        target_shot = qa_dir / f"{slugify(item.display_name)}_target_screen.png"
        vision_qa_file = qa_dir / f"{slugify(item.display_name)}_vision_qa.json"
        vision_qa = None
        if vision_qa_file.exists():
            try:
                vision_qa = json.loads(vision_qa_file.read_text(encoding="utf-8"))
            except Exception:
                vision_qa = None

        report["item_id"] = item_id
        report["run_id"] = run_id
        report["has_source_pdf"] = has_source_pdf
        report["source_pdf_url"] = f"/api/v1/migration-factory/runs/{run_id}/items/{item_id}/pdf" if has_source_pdf else None
        report["has_source_screenshot"] = bool(source_screenshots)
        report["has_target_screenshot"] = target_shot.exists()
        report["target_screenshot_url"] = (
            f"/api/v1/migration-factory/runs/{run_id}/items/{item_id}/target-screenshot" if target_shot.exists() else None
        )
        report["vision_qa"] = vision_qa
        report["genie_cli"] = detect_genie_cli()
        report["polish_job"] = self.cli_runner.get_batch_job(f"polish_{item_id}")
        report["execution_mode"] = self.run_mode(run_id, proj)
        report["genie_polish_prompt"] = self._build_polish_request(run, item, report)[0]
        report["target_dashboard_url"] = (
            f"https://{dbx.host}/dashboardsv3/{report['target_dashboard_id']}" if dbx and report.get("target_dashboard_id") else ""
        )
        return report

    def _build_polish_request(
        self, run: MigrationRunRecord, item: MigrationItemRecord, report: dict[str, Any], custom_instructions: str = ""
    ) -> tuple[str, list[str]]:
        proj = self.repo.get_project(run.project_id)
        target_catalog = (proj.target_catalog if proj else "").strip()
        target_schema = (proj.target_schema if proj else "").strip()
        available_tables: list[str] = []
        if proj:
            try:
                dbx = self._databricks_client(proj)
                resolved_schema, _, _, _ = self._resolve_report_data_schema(proj, item.display_name, dbx)
                if resolved_schema:
                    target_schema = resolved_schema
                if dbx and target_catalog and target_schema:
                    available_tables = [
                        f"{target_catalog}.{target_schema}.{t.get('name')}"
                        for t in (dbx.list_tables(target_catalog, target_schema) or [])
                        if t.get("name")
                    ][:20]
            except Exception:
                pass
        uc_fqn_prefix = f"{target_catalog}.{target_schema}" if (target_catalog and target_schema) else target_catalog

        target_ref = report.get("target_dashboard_id") or report.get("target_dashboard_name") or item.display_name
        src_palette = (report.get("colors") or {}).get("source_palette") or []
        vspec = (
            extract_visual_spec_from_pbit(item.artifact_path, report_name=item.display_name)
            if item.artifact_path and Path(item.artifact_path).exists()
            else {}
        )
        canvas_bg = vspec.get("canvas_background_color") or "#FFFFFF"
        widget_bg = vspec.get("widget_background_color") or "#FFFFFF"
        reference_pdf = next(
            (
                f"{b.volume_path}/{af['pdf_filename']}"
                for b in run.batches
                for af in b.artifact_files
                if af.get("item_id") == item.item_id and af.get("pdf_filename") and af.get("pdf_uploaded_to_uc")
            ),
            "",
        )

        polish_lines: list[str] = [
            f"Polish and update live Databricks AI/BI Dashboard `{target_ref}` (Report: `{item.display_name}`) to match the Power BI source faithfully.",
            "Edit the existing draft dashboard in place: keep its datasets and metric views, do not create new dashboards, tables or metric views, and do not publish.",
        ]
        if uc_fqn_prefix:
            polish_lines.append(f"Target Unity Catalog schema: `{uc_fqn_prefix}`")
        if available_tables:
            polish_lines.append(f"Verified Unity Catalog tables/views in `{uc_fqn_prefix}`: {', '.join(f'`{t}`' for t in available_tables)}")
        if reference_pdf:
            polish_lines.append(f"Power BI reference (rendered pages): `{reference_pdf}`")
        page_images = [
            path
            for b in run.batches
            for af in b.artifact_files
            if af.get("item_id") == item.item_id
            for path in af.get("screenshot_paths") or []
        ]
        item_artifact = next(
            (af for b in run.batches for af in b.artifact_files if af.get("item_id") == item.item_id and af.get("page_descriptions")),
            {},
        )
        page_descriptions = item_artifact.get("page_descriptions") or []
        if item_artifact.get("page_descriptions_path"):
            polish_lines.append(page_descriptions_reference(item.display_name, str(item_artifact["page_descriptions_path"])))
        elif page_descriptions:
            polish_lines.append(page_descriptions_block(item.display_name, page_descriptions, [pg["page_name"] for pg in vspec.get("pages") or []]))
        elif page_images:
            polish_lines.append("Power BI page images (stored in the volume; attach them to this chat if you can view attachments):")
            polish_lines.extend(f"- `{path}`" for path in page_images)
        polish_lines.append("")
        if report.get("gap_notes"):
            polish_lines.append("Detected Structural Gaps:")
            for g in report["gap_notes"]:
                polish_lines.append(f"- {g}")
            polish_lines.append("")
        if report.get("platform_limits"):
            polish_lines.append("Known AI/BI limits — keep the closest equivalent and do not spend effort on these:")
            for limit in report["platform_limits"]:
                polish_lines.append(f"- {limit}")
            polish_lines.append("")

        vision_qa = report.get("vision_qa") or {}
        if isinstance(vision_qa, dict) and (vision_qa.get("polish_actions") or []):
            polish_lines.append("Vision AI QA Findings:")
            for act in vision_qa["polish_actions"][:6]:
                polish_lines.append(f"- {act}")
            polish_lines.append("")

        polish_lines.extend(
            [
                "Mandatory Visual, Color & Accuracy Polish Checklist:",
                f"1. STRICT SQL QUALIFICATION: Every dataset query MUST use 3-part fully-qualified Unity Catalog table/view names (`{uc_fqn_prefix or '<catalog>.<schema>'}.<table>`). NEVER write unqualified names like `FROM employee` (the warehouse default catalog may differ). Verify every dataset SQL runs with zero `TABLE_OR_VIEW_NOT_FOUND` errors before publishing.",
                f"2. Apply exact Power BI series colors `{', '.join(src_palette[:8]) or 'from attached Power BI screenshot'}` to `uiSettings.theme.visualizationColors` and set canvas/card background (`canvasBackgroundColor`: `{canvas_bg}`, `widgetBackgroundColor`: `{widget_bg}`).",
                "3. Fix any alphabetical month/quarter sorting: order all Month/Quarter axes chronologically by `MonthNumber` / `MONTH(date)` (Jan -> Dec).",
                "4. Verify all YoY % Change, ratio, and `%` visuals compute true percentages (not raw counts), format axes as percentages, and enable data labels on bar/column charts.",
                "5. Match exact 6-column Lakeview side-by-side grid proportions from the Power BI layout (do not stretch narrow charts to 100% width or clip donut legends).",
                "6. Edit the existing dashboard in place and set every format, colour and label on the widget itself (number formats go in each field's `format`, colours in the field's scale `mappings` or colour scale). After each edit, re-open the saved dashboard and confirm the setting is in its JSON; report a gap as fixed only when it is there.",
            ]
        )
        if vspec.get("pages"):
            polish_lines.extend(["", "Reference — the Power BI report page by page and visual by visual; make the dashboard match it:", format_visual_spec_for_prompt(vspec)])
        if custom_instructions.strip():
            polish_lines.extend(["", "Additional Operator Instructions:", custom_instructions.strip()])

        imgs = self._collect_item_image_paths(run, item.item_id, include_target=True, max_source_images=2)
        if imgs:
            polish_lines.append("")
            polish_lines.append(
                "Compare the attached image(s) carefully (Power BI source screenshot and/or current Databricks screenshot) and close every color, layout, sort, and metric gap directly in the live dashboard."
            )
        polish_lines.extend(["", "Before finishing, compare each dashboard page with the matching Power BI page and list anything you could not match and why."])
        return "\n".join(polish_lines), imgs

    def polish_item_via_genie_cli(
        self,
        *,
        run_id: str,
        item_id: str,
        custom_instructions: str = "",
        actor: str = "operator@useready.com",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Runs a targeted `genie exec -i <source> -i <target>` polish pass to fix visual, color, sort & formula gaps."""
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)
        report = self.get_item_validation_report(run_id, item_id)
        target_ref = report.get("target_dashboard_id") or report.get("target_dashboard_name") or item.display_name
        prompt, imgs = self._build_polish_request(run, item, report, custom_instructions)
        polish_job_id = f"polish_{item_id}"
        try:
            job = self.cli_runner.start_batch(run_id, polish_job_id, prompt, image_paths=imgs)
        except RuntimeError as exc:
            raise GovernanceError("GENIE_CLI_UNAVAILABLE", str(exc), 400) from exc
        self.repo.append_audit(
            actor,
            "GENIE_CLI_POLISH_STARTED",
            "item",
            item_id,
            correlation_id,
            {"run_id": run_id, "dashboard_id": target_ref, "attached_images": len(imgs)},
        )
        return job

    def get_item_polish_status(self, run_id: str, item_id: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "item_id": item_id,
            "job": self.cli_runner.get_batch_job(f"polish_{item_id}"),
        }

    def submit_item_visual_qa(
        self,
        *,
        run_id: str,
        item_id: str,
        target_image_bytes: bytes,
        endpoint: str = "",
        actor: str = "operator@useready.com",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Saves a pasted/uploaded target Databricks screenshot and optionally runs Layer 2 Vision AI QA."""
        import base64

        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)

        qa_dir = Path(item.artifact_path).parent if item.artifact_path else Path(self.settings.staging_root) / "runs" / run_id
        qa_dir.mkdir(parents=True, exist_ok=True)
        slug = slugify(item.display_name)
        target_shot = qa_dir / f"{slug}_target_screen.png"
        target_shot.write_bytes(target_image_bytes)

        base_report = self.get_item_validation_report(run_id, item_id)
        vision_qa_file = qa_dir / f"{slug}_vision_qa.json"

        chosen_ep = endpoint.strip() or proj.agent_model_endpoint.strip()
        dbx = self._databricks_client(proj)
        if dbx and chosen_ep:
            # Prefer a locally staged source PNG screenshot (exported from Fabric or rendered from PDF)
            local_srcs = self._collect_item_image_paths(run, item_id, include_target=False, max_source_images=1)
            src_png_path = Path(local_srcs[0]) if local_srcs else None
            tgt_b64 = "data:image/png;base64," + base64.b64encode(target_image_bytes).decode("ascii")
            src_b64 = (
                "data:image/png;base64," + base64.b64encode(src_png_path.read_bytes()).decode("ascii")
                if src_png_path
                else ""
            )
            try:
                qa_res = run_multimodal_screen_qa(
                    invoke_vision_fn=lambda sp, ut, imgs: dbx.invoke_vision_model(chosen_ep, sp, ut, imgs),
                    source_image_data_url=src_b64,
                    target_image_data_url=tgt_b64,
                    structural_report=base_report,
                )
                qa_res["endpoint"] = chosen_ep
                vision_qa_file.write_text(json.dumps(qa_res, indent=2), encoding="utf-8")
            except Exception as exc:
                vision_qa_file.write_text(
                    json.dumps({"visual_match_score": base_report["overall_accuracy_score"], "summary": f"Vision AI unavailable: {exc}", "polish_actions": []}),
                    encoding="utf-8",
                )

        self.repo.append_audit(actor, "VISUAL_QA_SCREENSHOT_UPLOADED", "item", item_id, correlation_id, {"run_id": run_id, "bytes": len(target_image_bytes)})
        return self.get_item_validation_report(run_id, item_id)

    def get_target_screenshot_path(self, run_id: str, item_id: str) -> Path:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)
        qa_dir = Path(item.artifact_path).parent if item.artifact_path else Path(self.settings.staging_root) / "runs" / run_id
        p = qa_dir / f"{slugify(item.display_name)}_target_screen.png"
        if not p.exists():
            raise GovernanceError("SCREENSHOT_NOT_FOUND", "No target screenshot uploaded yet.", 404)
        return p

    def build_batch_zip(self, run_id: str, batch_id: str) -> Path:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        batch = next((b for b in run.batches if b.batch_id == batch_id), None)
        if not batch:
            raise GovernanceError("BATCH_NOT_FOUND", f"Batch '{batch_id}' not found.", 404)
        items = [i for i in run.items if i.batch_id == batch_id and i.artifact_path and Path(i.artifact_path).exists()]
        zip_path = Path(self.settings.staging_root) / "runs" / run_id / f"wave{batch.wave}_batch_{batch.batch_no:03d}.zip"
        added: set[str] = set()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            batch_dirs: set[Path] = set()
            for it in items:
                p = Path(it.artifact_path)  # type: ignore[arg-type]
                batch_dirs.add(p.parent)
                if p.name not in added:
                    zf.write(p, arcname=p.name)
                    added.add(p.name)
                # Include paired rendered PDF & visual/color spec JSON alongside .pbit
                for sibling in [p.with_suffix(".pdf"), p.parent / f"{p.stem}_visual_spec.json"]:
                    if sibling.exists() and sibling.name not in added:
                        zf.write(sibling, arcname=sibling.name)
                        added.add(sibling.name)
                for shot in sorted((p.parent / "screenshots").glob(f"{p.stem}_page*.png")):
                    arcname = f"screenshots/{shot.name}"
                    if arcname not in added:
                        zf.write(shot, arcname=arcname)
                        added.add(arcname)
            for bdir in batch_dirs:
                handoff = bdir / "handoff.json"
                if handoff.exists() and handoff.name not in added:
                    zf.write(handoff, arcname=handoff.name)
                    added.add(handoff.name)
        return zip_path

    def attach_pdf_to_item(
        self,
        run_id: str,
        item_id: str,
        pdf_bytes: bytes,
        actor: str,
        correlation_id: str,
    ) -> MigrationRunRecord:
        """Attaches a manually exported Power BI PDF visual reference to a staged report item."""
        if not pdf_bytes or len(pdf_bytes) < 16:
            raise GovernanceError("INVALID_PDF", "Uploaded PDF file is empty or invalid.", 400)
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item or not item.artifact_path:
            raise GovernanceError("ITEM_NOT_FOUND", f"Staged report item '{item_id}' not found.", 404)
        batch = next((b for b in run.batches if b.batch_id == item.batch_id), None)
        if not batch:
            raise GovernanceError("BATCH_NOT_FOUND", "Parent batch not found for item.", 404)

        pbit_path = Path(item.artifact_path)
        pdf_path = pbit_path.with_suffix(".pdf")
        pdf_path.write_bytes(pdf_bytes)

        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)
        pdf_uploaded = False
        if dbx and batch.volume_path.startswith("/Volumes/"):
            try:
                pdf_uploaded, _ = dbx.upload_file_to_volume(pdf_path, f"{batch.volume_path}/{pdf_path.name}")
            except Exception:
                pdf_uploaded = False

        # Update batch artifact metadata and regenerate /importBI prompt referencing the new PDF
        updated_artifacts: list[dict[str, Any]] = []
        pdf_filenames: list[str] = []
        screenshot_paths: list[str] = []
        visual_briefs: list[str] = []
        report_names: list[str] = []

        rendered_paths: list[str] = []
        rendered_status = ""
        try:
            rendered = render_pdf_bytes_to_pngs(pdf_bytes)
        except Exception as exc:
            rendered, rendered_status = [], f"Rendering the PDF to images failed: {str(exc)[:120]}"
        for page_no, png in enumerate(rendered, start=1):
            shots_dir = pbit_path.parent / "screenshots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            name = f"{pbit_path.stem}_page{page_no:02d}.png"
            (shots_dir / name).write_bytes(png)
            volume_path = f"{batch.volume_path}/screenshots/{name}"
            if dbx and batch.volume_path.startswith("/Volumes/"):
                try:
                    uploaded, _ = dbx.upload_file_to_volume(shots_dir / name, volume_path)
                except Exception:
                    uploaded = False
                if not uploaded:
                    continue
            rendered_paths.append(volume_path)
        rendered_descriptions: list[str] = []
        if rendered:
            rendered_status = f"Rendered {len(rendered_paths)} page image(s) from the attached PDF"
            rendered_descriptions, _ = self._describe_pages(dbx, pbit_path.parent, pbit_path.stem, rendered)

        for art in batch.artifact_files:
            entry = dict(art)
            if entry.get("item_id") == item_id:
                if rendered_paths:
                    entry["screenshot_paths"] = rendered_paths
                    entry["screenshot_status"] = rendered_status
                if rendered_descriptions:
                    entry["page_descriptions"] = rendered_descriptions
                    entry["page_descriptions_path"] = ""
                entry["pdf_filename"] = pdf_path.name
                entry["pdf_byte_size"] = len(pdf_bytes)
                entry["pdf_uploaded_to_uc"] = pdf_uploaded
                entry["pdf_status"] = f"Attached manually ({len(pdf_bytes) / 1024:.1f} KB)"
            updated_artifacts.append(entry)
            if entry.get("pdf_filename"):
                pdf_filenames.append(str(entry["pdf_filename"]))
            screenshot_paths.extend(entry.get("screenshot_paths") or [])
            it_obj = next((x for x in run.items if x.item_id == entry.get("item_id")), None)
            if it_obj and it_obj.artifact_path and Path(it_obj.artifact_path).exists():
                report_names.append(it_obj.display_name)
                vspec = extract_visual_spec_from_pbit(it_obj.artifact_path, report_name=it_obj.display_name)
                if entry.get("page_descriptions_path"):
                    pages_brief = page_descriptions_reference(it_obj.display_name, str(entry["page_descriptions_path"]))
                else:
                    pages_brief, entry["page_descriptions_path"] = self._stage_page_descriptions(
                        dbx,
                        Path(it_obj.artifact_path).parent,
                        batch.volume_path,
                        Path(it_obj.artifact_path).stem,
                        it_obj.display_name,
                        entry.get("page_descriptions") or [],
                        [pg["page_name"] for pg in vspec.get("pages") or []],
                    )
                visual_briefs.append(
                    "\n".join(
                        part
                        for part in (
                            format_visual_spec_for_prompt(vspec, pdf_filename=entry.get("pdf_filename") or None),
                            pages_brief,
                        )
                        if part
                    )
                )

        if batch.wave == 2:
            genie = TwoWaveGenieEngine(self.settings.staging_root, proj.staging_volume_path, dashboard_folder=self.settings.dashboard_folder)
            validated_mvs = [
                i.target_object_id
                for i in run.items
                if i.asset_type == "semantic_model" and i.target_object_id
            ]
            if validated_mvs:
                batch.generated_prompt = genie.generate_wave2_prompt(
                    source_workspace=self._live_source_workspace(proj),
                    volume_path=batch.volume_path,
                    target_catalog=proj.target_catalog,
                    target_schema=proj.target_schema,
                    validated_metric_views=validated_mvs,
                    report_names=report_names or [item.display_name],
                    visual_briefs=visual_briefs,
                    pdf_filenames=pdf_filenames,
                    screenshot_paths=screenshot_paths,
                )
            else:
                batch.generated_prompt = genie.generate_single_pass_prompt(
                    source_workspace=self._live_source_workspace(proj),
                    volume_path=batch.volume_path,
                    target_catalog=proj.target_catalog,
                    target_schema=proj.target_schema,
                    dim_date_table=proj.dim_date_table,
                    mappings=[m for m in self.repo.get_mappings(proj.project_id) if m.approval_status == "approved"],
                    report_names=report_names or [item.display_name],
                    visual_briefs=visual_briefs,
                    pdf_filenames=pdf_filenames,
                    screenshot_paths=screenshot_paths,
                )

        batch.artifact_files = updated_artifacts
        self.repo.save_batch(batch)
        self.repo.append_audit(
            actor,
            "REPORT_PDF_ATTACHED",
            "item",
            item_id,
            correlation_id,
            {"run_id": run_id, "pdf_filename": pdf_path.name, "bytes": len(pdf_bytes), "uploaded_to_uc": pdf_uploaded},
        )
        refreshed = self.repo.get_run(run_id)
        assert refreshed is not None
        return refreshed

    def deploy_item_to_databricks(self, run_id: str, item_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        """Directly deploys a staged .pbit report to Databricks AI/BI Dashboards via Lakeview REST API."""
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)
        if not dbx:
            raise GovernanceError("TARGET_ACCOUNT_REQUIRED", "No target Databricks account configured.", 400)
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Migration item '{item_id}' not found.", 404)

        avail_rec = self._persisted_availability_map(proj.project_id).get(item.source_id) or {}
        data_schema, uc_tables, cols_map, perm_warn = self._resolve_report_data_schema(
            dbx,
            proj.target_catalog,
            proj.target_schema,
            item.display_name,
            preferred_schema=avail_rec.get("matched_schema"),
        )
        local_dir = Path(item.artifact_path).parent if item.artifact_path else Path(self.settings.staging_root) / "runs" / run_id
        local_dir.mkdir(parents=True, exist_ok=True)
        active_mv, mv_deployed, mv_summary, _ = self._compile_and_deploy_metric_view(
            dbx=dbx,
            proj=proj,
            run_id=run_id,
            batch_id=item.batch_id or "",
            view_base_name=item.display_name,
            source_model_id=item.source_id,
            data_schema=data_schema,
            pbit_path=item.artifact_path or "",
            uc_tables=uc_tables,
            cols_map=cols_map,
            local_dir=local_dir,
            record_item=True,
        )

        serialized = build_lvdash_from_pbit(
            pbit_path=item.artifact_path or "",
            display_name=item.display_name,
            target_catalog=proj.target_catalog,
            target_schema=data_schema,
            available_uc_tables=uc_tables,
            table_columns_map=cols_map,
            schema_permission_warning=perm_warn,
            metric_view=active_mv,
        )

        # Capture pre-deploy snapshot if a live dashboard already exists for this item/name
        existing_id = ""
        previous_json = ""
        if _is_lakeview_id(item.target_object_id):
            assert item.target_object_id is not None
            existing_obj = dbx.get_lakeview_dashboard(item.target_object_id)
            if existing_obj and existing_obj.get("serialized_dashboard"):
                existing_id = item.target_object_id
                previous_json = str(existing_obj["serialized_dashboard"])
        if not existing_id:
            for d in dbx.list_lakeview_dashboards():
                if name_key(str(d.get("display_name") or "")) == name_key(item.display_name) and d.get("dashboard_id"):
                    cand = dbx.get_lakeview_dashboard(str(d["dashboard_id"]))
                    if cand and cand.get("serialized_dashboard"):
                        existing_id = str(d["dashboard_id"])
                        previous_json = str(cand["serialized_dashboard"])
                    break

        smoke_status, smoke_summary = self._smoke_test_dashboard_datasets(dbx, proj.target_warehouse_path, serialized)
        now_deploy = datetime.now(timezone.utc)
        self._save_validation_results(
            [
                ValidationResultRecord(
                    evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                    run_id=run_id,
                    item_id=item_id,
                    asset_name=item.display_name,
                    check_code="V6",
                    check_name="Compiled Dataset SQL Smoke Test (LIMIT 0)",
                    status=smoke_status,
                    summary=smoke_summary,
                    executed_at=now_deploy,
                )
            ]
        )
        if smoke_status == CheckStatus.FAIL:
            self._recompute_run_and_item_states(run_id)
            raise GovernanceError("DASHBOARD_SQL_SMOKE_TEST_FAILED", smoke_summary, 422)

        try:
            if existing_id and previous_json:
                ok, msg = dbx.restore_lakeview_dashboard(existing_id, serialized, proj.target_warehouse_path)
                if not ok:
                    raise RuntimeError(msg)
                deployed = {
                    "dashboard_id": existing_id,
                    "display_name": item.display_name,
                    "url": f"https://{dbx.host}/dashboardsv3/{existing_id}",
                    "action": "updated",
                }
                self.repo.save_rollback_snapshot(
                    run_id=run_id,
                    item_id=item_id,
                    asset_type="dashboard",
                    display_name=item.display_name,
                    target_object_id=existing_id,
                    action_taken="updated",
                    previous_payload=previous_json,
                )
            else:
                target_folder = getattr(proj, "target_folder", "") or "/Shared/bi-migration-factory"
                deployed = dbx.deploy_lakeview_dashboard(
                    display_name=item.display_name,
                    serialized_dashboard=serialized,
                    warehouse_http_path=proj.target_warehouse_path,
                    parent_path=target_folder,
                )
                deployed["action"] = "created"
                self.repo.save_rollback_snapshot(
                    run_id=run_id,
                    item_id=item_id,
                    asset_type="dashboard",
                    display_name=item.display_name,
                    target_object_id=deployed["dashboard_id"],
                    action_taken="created",
                    previous_payload="",
                )
        except Exception as exc:
            raise GovernanceError("DATABRICKS_DEPLOY_FAILED", str(exc), 502) from exc

        p_ok, p_msg = dbx.set_dashboard_permissions(
            deployed["dashboard_id"], getattr(proj, "dashboard_permissions", None) or None
        )
        self._save_validation_results(
            [
                ValidationResultRecord(
                    evidence_id=f"ev_{uuid.uuid4().hex[:10]}",
                    run_id=run_id,
                    item_id=item_id,
                    asset_name=item.display_name,
                    check_code="V5",
                    check_name="Workspace Folder & Permissions",
                    status=CheckStatus.PASS if p_ok else CheckStatus.REVIEW,
                    summary=p_msg,
                    executed_at=datetime.now(timezone.utc),
                )
            ]
        )
        deployed["permissions_summary"] = p_msg

        item.target_object_id = deployed["dashboard_id"]
        item.state = "promoted"
        item.updated_at = datetime.now(timezone.utc)
        self.repo.save_item(item)
        if active_mv and mv_deployed:
            deployed["metric_view"] = active_mv.plain_fqn
            deployed["metric_view_url"] = dbx.metric_view_explorer_url(
                active_mv.catalog, active_mv.schema, active_mv.view_name
            )
            deployed["metric_view_summary"] = mv_summary
        self.repo.append_audit(actor, "DASHBOARD_DEPLOYED_TO_DATABRICKS", "item", item_id, correlation_id, deployed)
        return deployed

    def list_rollback_snapshots(self, run_id: str) -> list[dict[str, Any]]:
        return self.repo.list_rollback_snapshots(run_id, include_payload=False)

    def _apply_snapshot_rollback(
        self,
        dbx: LiveDatabricksClient | None,
        proj: MigrationProject,
        snap: dict[str, Any],
    ) -> dict[str, Any]:
        target_id = snap["target_object_id"]
        action = snap["action_taken"]
        asset_type = snap["asset_type"]
        prev = snap.get("previous_payload") or ""
        ok, detail = True, "Marked rolled back locally (no live Databricks client)."

        if dbx and target_id:
            if asset_type == "dashboard":
                if action == "updated" and prev:
                    ok, detail = dbx.restore_lakeview_dashboard(target_id, prev, proj.target_warehouse_path)
                else:
                    ok, detail = dbx.trash_lakeview_dashboard(target_id)
            elif asset_type == "metric_view":
                if action == "updated" and prev:
                    ok, detail = dbx.restore_view_ddl(prev)
                else:
                    ok, detail = dbx.drop_view(target_id)

        if ok:
            self.repo.mark_snapshot_rolled_back(snap["snapshot_id"])
        return {
            "snapshot_id": snap["snapshot_id"],
            "display_name": snap["display_name"],
            "target_object_id": target_id,
            "action_taken": action,
            "ok": ok,
            "detail": detail,
        }

    def rollback_item(self, run_id: str, item_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        item = next((i for i in run.items if i.item_id == item_id), None)
        if not item:
            raise GovernanceError("ITEM_NOT_FOUND", f"Item '{item_id}' not found.", 404)

        dbx = self._databricks_client(proj)
        snaps = [
            s
            for s in self.repo.list_rollback_snapshots(run_id, include_payload=True)
            if s["item_id"] == item_id and not s["rolled_back"]
        ]
        results: list[dict[str, Any]] = []
        if snaps:
            results.append(self._apply_snapshot_rollback(dbx, proj, snaps[0]))
        elif dbx and item.asset_type == "report" and _is_lakeview_id(item.target_object_id):
            assert item.target_object_id is not None
            ok, detail = dbx.trash_lakeview_dashboard(item.target_object_id)
            results.append({"display_name": item.display_name, "target_object_id": item.target_object_id, "ok": ok, "detail": detail})
        else:
            results.append({"display_name": item.display_name, "ok": True, "detail": "No live Databricks object to delete; state reverted."})

        if all(r["ok"] for r in results):
            if snaps and snaps[0]["action_taken"] == "created":
                item.target_object_id = None
            elif not snaps:
                item.target_object_id = None
            item.state = "rolled_back"
            item.updated_at = datetime.now(timezone.utc)
            self.repo.save_item(item)

        self.repo.append_audit(actor, "ITEM_ROLLED_BACK", "item", item_id, correlation_id, {"results": results})
        return {"run_id": run_id, "item_id": item_id, "results": results}

    def rollback_run(
        self,
        run_id: str,
        target_stage: str,
        actor: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """
        Reverts a run:
          - 'full_rollback': trashes/restores all live Databricks objects from this run and marks run rolled_back
          - 'wave2': rolls back Wave 2 dashboard deploys & re-opens Wave 2 batch for re-import
          - 'wave1': rolls back Wave 2 & Wave 1, removes Wave 2 batches, and re-opens Wave 1 batch
        """
        if target_stage not in ("full_rollback", "wave2", "wave1"):
            raise GovernanceError("INVALID_ROLLBACK_STAGE", "target_stage must be 'full_rollback', 'wave2', or 'wave1'.", 400)

        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        proj = self.repo.get_project(run.project_id)
        assert proj is not None
        dbx = self._databricks_client(proj)

        all_snaps = [s for s in self.repo.list_rollback_snapshots(run_id, include_payload=True) if not s["rolled_back"]]
        target_snaps = [s for s in all_snaps if target_stage != "wave2" or s["asset_type"] == "dashboard"]

        rollback_results: list[dict[str, Any]] = []
        rolled_item_ids: set[str] = set()
        for snap in target_snaps:
            res = self._apply_snapshot_rollback(dbx, proj, snap)
            rollback_results.append(res)
            rolled_item_ids.add(snap["item_id"])

        # Also catch any reconciled Wave 2 dashboards that didn't go through direct deploy
        now = datetime.now(timezone.utc)
        for item in run.items:
            if item.item_id in rolled_item_ids:
                item.state = "rolled_back" if target_stage == "full_rollback" else "handed_off"
                if target_stage == "full_rollback":
                    item.target_object_id = None
                item.updated_at = now
                self.repo.save_item(item)
            elif target_stage in ("full_rollback", "wave2") and item.asset_type == "report" and _is_lakeview_id(item.target_object_id):
                if dbx and item.target_object_id:
                    ok, detail = dbx.trash_lakeview_dashboard(item.target_object_id)
                    rollback_results.append({"display_name": item.display_name, "target_object_id": item.target_object_id, "ok": ok, "detail": detail})
                item.target_object_id = None
                item.state = "rolled_back" if target_stage == "full_rollback" else "handed_off"
                item.updated_at = now
                self.repo.save_item(item)

        if target_stage == "wave1":
            self.repo.delete_batches_for_wave(run_id, min_wave=2)
            for b in run.batches:
                if b.wave == 1:
                    self.repo.update_batch_state(b.batch_id, "awaiting_operator")
            for item in run.items:
                if item.asset_type == "semantic_model":
                    item.state = "handed_off"
                    item.updated_at = now
                    self.repo.save_item(item)
            self.repo.update_run(run_id, RunState.WAVE1_AWAITING_OPERATOR, current_wave=1)
        elif target_stage == "wave2":
            for b in run.batches:
                if b.wave == 2:
                    self.repo.update_batch_state(b.batch_id, "awaiting_operator")
            self.repo.update_run(run_id, RunState.WAVE2_AWAITING_OPERATOR, current_wave=2)
        else:
            for b in run.batches:
                self.repo.update_batch_state(b.batch_id, "rolled_back")
            self.repo.update_run(run_id, RunState.ROLLED_BACK, current_wave=run.current_wave)

        updated = self.repo.get_run(run_id)
        assert updated is not None
        self.repo.append_audit(
            actor,
            "RUN_ROLLED_BACK",
            "run",
            run_id,
            correlation_id,
            {"target_stage": target_stage, "rolled_back_objects": len(rollback_results)},
        )
        return {
            "run": updated.model_dump(mode="json"),
            "target_stage": target_stage,
            "rollback_results": rollback_results,
        }

    def promote_run(
        self,
        run_id: str,
        actor: str,
        correlation_id: str,
        force_override: bool = False,
        override_reason: str = "",
    ) -> dict[str, Any]:
        run = self.repo.get_run(run_id)
        if not run:
            raise GovernanceError("RUN_NOT_FOUND", f"Run '{run_id}' not found.", 404)
        manifest = self.repo.get_manifest(run.manifest_id)
        proj = self.repo.get_project(run.project_id)
        assert manifest is not None and proj is not None

        included_ids = {i.item_id for i in run.items if i.state != "retired"}
        failed_checks = [
            r
            for r in self.repo.list_validation_results(run_id)
            if r.item_id in included_ids and r.status == CheckStatus.FAIL
        ]
        if failed_checks:
            if not force_override:
                codes = ", ".join(sorted({r.check_code for r in failed_checks}))
                raise GovernanceError(
                    "PROMOTION_BLOCKED_BY_FAILED_CHECKS",
                    f"Promotion blocked by {len(failed_checks)} failed validation check(s) ({codes}). "
                    "Resolve failed checks or pass force_override=True with an audited override_reason.",
                    409,
                )
            if not str(override_reason or "").strip():
                raise GovernanceError(
                    "OVERRIDE_REASON_REQUIRED",
                    "override_reason is required when force_override=True.",
                    400,
                )
            self.repo.append_audit(
                actor,
                "PROMOTION_FORCE_OVERRIDE",
                "run",
                run_id,
                correlation_id,
                {
                    "override_reason": override_reason.strip(),
                    "failed_check_ids": [r.evidence_id for r in failed_checks],
                    "failed_check_codes": sorted({r.check_code for r in failed_checks}),
                },
            )

        dbx = self._databricks_client(proj)

        branch = f"release/migration-{run_id}"
        out_dir = Path(self.settings.release_git_dir) / branch
        (out_dir / "metric_views").mkdir(parents=True, exist_ok=True)
        (out_dir / "dashboards").mkdir(parents=True, exist_ok=True)

        exported_files: list[str] = []
        live_links: list[dict[str, str]] = []
        uc_tables: list[str] = []
        primary_cols: list[tuple[str, str]] = []
        if dbx:
            try:
                uc_tables = [str(t.get("name")) for t in dbx.list_tables(proj.target_catalog, proj.target_schema) if t.get("name")]
                if uc_tables:
                    primary_cols = dbx.list_table_columns(proj.target_catalog, proj.target_schema, uc_tables[0])
            except Exception:
                pass

        # Export Metric View DDL (real SHOW CREATE TABLE / DESCRIBE from Databricks, else local compiled SQL)
        for item in [i for i in run.items if i.asset_type == "semantic_model"]:
            fqn = item.target_object_id or f"{proj.target_catalog}.{proj.target_schema}.mv_{slugify(item.display_name)}"
            short = fqn.split(".")[-1]
            ddl = dbx.show_create_object(fqn) if dbx else None
            if not ddl and item.artifact_path and Path(item.artifact_path).exists() and str(item.artifact_path).endswith(".sql"):
                ddl = Path(item.artifact_path).read_text(encoding="utf-8")
            mv_path = out_dir / "metric_views" / f"{short}.sql"
            mv_path.write_text(
                ddl or f"-- Pending Wave 1 Genie /importBI creation for {fqn}\n-- Manifest SHA-256: {manifest.sha256}\n",
                encoding="utf-8",
            )
            exported_files.append(str(mv_path))

        # Export Dashboards (real serialized_dashboard from Databricks Lakeview API when present, else parsed from .pbit)
        promotable_states = ("validated", "validation_review", "promoted", "handed_off") + (("validation_failed",) if force_override else ())
        for item in [i for i in run.items if i.asset_type == "report" and i.state in promotable_states]:
            d_slug = slugify(item.display_name)
            d_path = out_dir / "dashboards" / f"{d_slug}.lvdash.json"
            live_json: str | None = None
            dash_url = ""
            if dbx and _is_lakeview_id(item.target_object_id):
                assert item.target_object_id is not None
                live_obj = dbx.get_lakeview_dashboard(item.target_object_id)
                if live_obj and live_obj.get("serialized_dashboard"):
                    live_json = str(live_obj["serialized_dashboard"])
                    dash_url = f"https://{dbx.host}/dashboardsv3/{item.target_object_id}"
                    live_links.append({"name": item.display_name, "dashboard_id": item.target_object_id, "url": dash_url})
            if not live_json:
                data_schema, item_uc_tables, item_cols_map, perm_warn = self._resolve_report_data_schema(
                    dbx, proj.target_catalog, proj.target_schema, item.display_name
                )
                live_json = build_lvdash_from_pbit(
                    pbit_path=item.artifact_path or "",
                    display_name=item.display_name,
                    target_catalog=proj.target_catalog,
                    target_schema=data_schema,
                    available_uc_tables=item_uc_tables,
                    table_columns_map=item_cols_map,
                    schema_permission_warning=perm_warn,
                )
            d_path.write_text(live_json, encoding="utf-8")
            exported_files.append(str(d_path))

        bundle_path = out_dir / "databricks.yml"
        bundle_path.write_text(
            build_release_bundle_yaml(
                run_id,
                dashboards=[(p.name.removesuffix(".lvdash.json"), p.name.removesuffix(".lvdash.json")) for p in sorted((out_dir / "dashboards").glob("*.lvdash.json"))],
                metric_views=[p.stem for p in sorted((out_dir / "metric_views").glob("*.sql"))],
            ),
            encoding="utf-8",
        )
        exported_files.append(str(bundle_path))

        now = datetime.now(timezone.utc)
        for item in run.items:
            if item.state in ("validated", "validation_review") or (force_override and item.state == "validation_failed"):
                item.state = "promoted"
                item.updated_at = now
                self.repo.save_item(item)
        final_run_state = RunState.COMPLETED_WITH_EXCEPTIONS if failed_checks else RunState.COMPLETED
        self.repo.update_run(run_id, final_run_state, current_wave=2)
        result = {
            "branch": branch,
            "release_dir": str(out_dir),
            "manifest_sha256": manifest.sha256,
            "exported_files": exported_files,
            "live_dashboards": live_links,
            "databricks_dashboards_url": f"https://{dbx.host}/sql/dashboardsv3" if dbx else "",
            "dabs_command": "databricks bundle deploy --target prod --var warehouse_id=<warehouse-id>",
        }
        self.repo.append_audit(actor, "RUN_PROMOTED_TO_GIT_DABS", "run", run_id, correlation_id, result)
        return result

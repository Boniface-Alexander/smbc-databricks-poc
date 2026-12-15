from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from migration_factory.models import (
    ApprovalRecord,
    AuditEventRecord,
    BatchRecord,
    ExecutionMode,
    ManifestRecord,
    ManifestState,
    MigrationItemRecord,
    MigrationProject,
    MigrationRunRecord,
    PlatformAccount,
    ReadinessState,
    RollbackSnapshotRecord,
    RunState,
    SelectionMode,
    SourceMode,
    TableMappingRule,
    ValidationResultRecord,
    CheckStatus,
)


class ConflictError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "OPTIMISTIC_LOCK_CONFLICT"
        self.status_code = 409


class FactoryRepository:
    """
    Transactional repository implementing optimistic concurrency, outbox dispatch,
    append-only audit log, and validation evidence storage.
    Uses SQLite in standalone dev mode; mirrors the exact Lakebase Postgres schema.
    """

    def __init__(self, sqlite_path: str) -> None:
        self.sqlite_path = sqlite_path
        Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.sqlite_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS saved_account (
                  account_id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  plugin_id TEXT NOT NULL,
                  auth_mode TEXT NOT NULL,
                  config_json TEXT NOT NULL,
                  secrets_ciphertext TEXT NOT NULL DEFAULT '',
                  last_test_status TEXT NOT NULL DEFAULT 'untested',
                  last_test_message TEXT NOT NULL DEFAULT '',
                  owner TEXT NOT NULL DEFAULT 'operator@useready.com',
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_project (
                  project_id TEXT PRIMARY KEY,
                  name TEXT NOT NULL,
                  execution_mode TEXT NOT NULL DEFAULT 'genie_two_wave',
                  source_mode TEXT NOT NULL,
                  selection_mode TEXT NOT NULL,
                  source_account_id TEXT NOT NULL DEFAULT '',
                  source_workspace_id TEXT NOT NULL DEFAULT '__all__',
                  source_workspace_name TEXT NOT NULL DEFAULT 'All Discovered Workspaces',
                  target_account_id TEXT NOT NULL DEFAULT '',
                  target_catalog TEXT NOT NULL,
                  target_schema TEXT NOT NULL,
                  target_warehouse_path TEXT NOT NULL DEFAULT '/sql/1.0/warehouses/smbc_serverless_s',
                  staging_volume_path TEXT NOT NULL DEFAULT '/Volumes/semabridge_dev/migration_factory/staging',
                  dim_date_table TEXT NOT NULL,
                  created_by TEXT NOT NULL,
                  version INT NOT NULL DEFAULT 1,
                  created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_mapping (
                  project_id TEXT NOT NULL,
                  source_model_id TEXT NOT NULL,
                  pbi_table TEXT NOT NULL,
                  payload_json TEXT NOT NULL,
                  PRIMARY KEY (project_id, source_model_id, pbi_table)
                );
                CREATE TABLE IF NOT EXISTS report_override (
                  project_id TEXT NOT NULL,
                  report_id TEXT NOT NULL,
                  retired INT NOT NULL DEFAULT 0,
                  gold_view_resolved INT NOT NULL DEFAULT 0,
                  PRIMARY KEY (project_id, report_id)
                );
                CREATE TABLE IF NOT EXISTS project_availability (
                  project_id TEXT PRIMARY KEY,
                  payload_json TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS report_usage (
                  project_id TEXT PRIMARY KEY,
                  payload_json TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gold_build_plan (
                  plan_id TEXT PRIMARY KEY,
                  project_id TEXT NOT NULL,
                  state TEXT NOT NULL,
                  payload_json TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manifest (
                  manifest_id TEXT PRIMARY KEY,
                  project_id TEXT NOT NULL,
                  selection_mode TEXT NOT NULL,
                  target_catalog TEXT NOT NULL,
                  target_schema TEXT NOT NULL,
                  model_ids_json TEXT NOT NULL,
                  report_ids_json TEXT NOT NULL,
                  retired_ids_json TEXT NOT NULL,
                  canonical_json TEXT NOT NULL,
                  sha256 TEXT NOT NULL,
                  state TEXT NOT NULL,
                  version INT NOT NULL DEFAULT 1,
                  created_by TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approval (
                  approval_id TEXT PRIMARY KEY,
                  manifest_id TEXT NOT NULL,
                  manifest_sha256 TEXT NOT NULL,
                  target_catalog TEXT NOT NULL,
                  target_schema TEXT NOT NULL,
                  decision TEXT NOT NULL,
                  approver TEXT NOT NULL,
                  reason TEXT,
                  decided_at TEXT NOT NULL,
                  expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_run (
                  run_id TEXT PRIMARY KEY,
                  project_id TEXT NOT NULL,
                  manifest_id TEXT NOT NULL UNIQUE,
                  state TEXT NOT NULL,
                  current_wave INT NOT NULL DEFAULT 1,
                  version INT NOT NULL DEFAULT 1,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS migration_batch (
                  batch_id TEXT PRIMARY KEY,
                  run_id TEXT NOT NULL,
                  wave INT NOT NULL,
                  batch_no INT NOT NULL,
                  volume_path TEXT NOT NULL,
                  generated_prompt TEXT NOT NULL,
                  state TEXT NOT NULL,
                  item_ids_json TEXT NOT NULL,
                  artifact_files_json TEXT NOT NULL,
                  version INT NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS migration_item (
                  item_id TEXT PRIMARY KEY,
                  run_id TEXT NOT NULL,
                  batch_id TEXT,
                  asset_type TEXT NOT NULL,
                  source_id TEXT NOT NULL,
                  display_name TEXT NOT NULL,
                  readiness_state TEXT NOT NULL,
                  artifact_sha256 TEXT,
                  artifact_path TEXT,
                  target_object_id TEXT,
                  state TEXT NOT NULL,
                  reason_code TEXT,
                  attempt INT NOT NULL DEFAULT 1,
                  version INT NOT NULL DEFAULT 1,
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS validation_evidence (
                  evidence_id TEXT PRIMARY KEY,
                  run_id TEXT NOT NULL,
                  item_id TEXT NOT NULL,
                  asset_name TEXT NOT NULL,
                  check_code TEXT NOT NULL,
                  check_name TEXT NOT NULL,
                  status TEXT NOT NULL,
                  pbi_refresh_ts TEXT,
                  delta_snapshot_ts TEXT,
                  pbi_query TEXT,
                  dbx_query TEXT,
                  summary TEXT NOT NULL,
                  diffs_json TEXT NOT NULL,
                  executed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_event (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT,
                  event_id TEXT NOT NULL,
                  occurred_at TEXT NOT NULL,
                  actor TEXT NOT NULL,
                  action TEXT NOT NULL,
                  resource_type TEXT NOT NULL,
                  resource_id TEXT NOT NULL,
                  correlation_id TEXT NOT NULL,
                  payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox_event (
                  event_id TEXT PRIMARY KEY,
                  topic TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL UNIQUE,
                  payload_json TEXT NOT NULL,
                  status TEXT NOT NULL DEFAULT 'pending',
                  created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency_cache (
                  idempotency_key TEXT PRIMARY KEY,
                  response_json TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rollback_snapshot (
                  snapshot_id TEXT PRIMARY KEY,
                  run_id TEXT NOT NULL,
                  item_id TEXT NOT NULL,
                  asset_type TEXT NOT NULL,
                  display_name TEXT NOT NULL,
                  target_object_id TEXT NOT NULL,
                  action_taken TEXT NOT NULL,
                  previous_payload TEXT NOT NULL DEFAULT '',
                  rolled_back INT NOT NULL DEFAULT 0,
                  created_at TEXT NOT NULL,
                  rolled_back_at TEXT
                );
                """
            )
            # Safe additive column migration for existing local SQLite databases
            existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(migration_project)").fetchall()}
            add_cols = {
                "execution_mode": "TEXT NOT NULL DEFAULT 'genie_two_wave'",
                "source_account_id": "TEXT NOT NULL DEFAULT ''",
                "source_workspace_id": "TEXT NOT NULL DEFAULT '__all__'",
                "source_workspace_name": "TEXT NOT NULL DEFAULT 'All Discovered Workspaces'",
                "target_account_id": "TEXT NOT NULL DEFAULT ''",
                "target_warehouse_path": "TEXT NOT NULL DEFAULT '/sql/1.0/warehouses/smbc_serverless_s'",
                "staging_volume_path": "TEXT NOT NULL DEFAULT '/Volumes/semabridge_dev/migration_factory/staging'",
                "silver_locations": "TEXT NOT NULL DEFAULT ''",
                "bronze_locations": "TEXT NOT NULL DEFAULT ''",
                "agent_model_endpoint": "TEXT NOT NULL DEFAULT ''",
            }
            for col_name, col_def in add_cols.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE migration_project ADD COLUMN {col_name} {col_def}")

    # --- Saved Accounts (Fernet-Encrypted Vault) ---
    def save_account_row(
        self,
        account_id: str,
        name: str,
        plugin_id: str,
        auth_mode: str,
        config: dict[str, Any],
        secrets_ciphertext: str,
        owner: str,
        last_test_status: str = "untested",
        last_test_message: str = "",
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO saved_account
                (account_id, name, plugin_id, auth_mode, config_json, secrets_ciphertext, last_test_status, last_test_message, owner, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                  name = excluded.name,
                  plugin_id = excluded.plugin_id,
                  auth_mode = excluded.auth_mode,
                  config_json = excluded.config_json,
                  secrets_ciphertext = CASE WHEN excluded.secrets_ciphertext != '' THEN excluded.secrets_ciphertext ELSE saved_account.secrets_ciphertext END,
                  updated_at = excluded.updated_at
                """,
                (
                    account_id,
                    name,
                    plugin_id,
                    auth_mode,
                    json.dumps(config),
                    secrets_ciphertext,
                    last_test_status,
                    last_test_message,
                    owner,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def get_account_row(self, account_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM saved_account WHERE account_id = ?", (account_id,)).fetchone()
        return dict(r) if r else None

    def list_account_rows(self, plugin_id: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if plugin_id:
                rows = conn.execute(
                    "SELECT * FROM saved_account WHERE plugin_id = ? ORDER BY updated_at DESC",
                    (plugin_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM saved_account ORDER BY plugin_id ASC, updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def update_account_test(self, account_id: str, status: str, message: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE saved_account SET last_test_status = ?, last_test_message = ?, updated_at = ? WHERE account_id = ?",
                (status, message, datetime.now(timezone.utc).isoformat(), account_id),
            )

    def delete_account_row(self, account_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM saved_account WHERE account_id = ?", (account_id,))

    # --- Projects ---
    def create_project(self, proj: MigrationProject) -> MigrationProject:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO migration_project
                (project_id, name, execution_mode, source_mode, selection_mode, source_account_id, source_workspace_id, source_workspace_name,
                 target_account_id, target_catalog, target_schema, target_warehouse_path, staging_volume_path, dim_date_table,
                 silver_locations, bronze_locations, agent_model_endpoint, created_by, version, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proj.project_id,
                    proj.name,
                    proj.execution_mode.value,
                    proj.source_mode.value,
                    proj.selection_mode.value,
                    proj.source_account_id,
                    proj.source_workspace_id,
                    proj.source_workspace_name,
                    proj.target_account_id,
                    proj.target_catalog,
                    proj.target_schema,
                    proj.target_warehouse_path,
                    proj.staging_volume_path,
                    proj.dim_date_table,
                    ",".join(proj.silver_locations),
                    ",".join(proj.bronze_locations),
                    proj.agent_model_endpoint,
                    proj.created_by,
                    proj.version,
                    proj.created_at.isoformat(),
                ),
            )
        return proj

    def update_project_config(
        self,
        project_id: str,
        *,
        execution_mode: ExecutionMode | None = None,
        source_mode: SourceMode | None = None,
        selection_mode: SelectionMode | None = None,
        source_account_id: str | None = None,
        source_workspace_id: str | None = None,
        source_workspace_name: str | None = None,
        target_account_id: str | None = None,
        target_catalog: str | None = None,
        target_schema: str | None = None,
        target_warehouse_path: str | None = None,
        staging_volume_path: str | None = None,
        dim_date_table: str | None = None,
        silver_locations: list[str] | None = None,
        bronze_locations: list[str] | None = None,
        agent_model_endpoint: str | None = None,
    ) -> MigrationProject | None:
        cur = self.get_project(project_id)
        if not cur:
            return None
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE migration_project
                SET execution_mode = ?, source_mode = ?, selection_mode = ?, source_account_id = ?, source_workspace_id = ?,
                    source_workspace_name = ?, target_account_id = ?, target_catalog = ?, target_schema = ?,
                    target_warehouse_path = ?, staging_volume_path = ?, dim_date_table = ?,
                    silver_locations = ?, bronze_locations = ?, agent_model_endpoint = ?, version = version + 1
                WHERE project_id = ?
                """,
                (
                    (execution_mode or cur.execution_mode).value,
                    (source_mode or cur.source_mode).value,
                    (selection_mode or cur.selection_mode).value,
                    cur.source_account_id if source_account_id is None else source_account_id,
                    cur.source_workspace_id if source_workspace_id is None else source_workspace_id,
                    cur.source_workspace_name if source_workspace_name is None else source_workspace_name,
                    cur.target_account_id if target_account_id is None else target_account_id,
                    cur.target_catalog if target_catalog is None else target_catalog,
                    cur.target_schema if target_schema is None else target_schema,
                    cur.target_warehouse_path if target_warehouse_path is None else target_warehouse_path,
                    cur.staging_volume_path if staging_volume_path is None else staging_volume_path,
                    cur.dim_date_table if dim_date_table is None else dim_date_table,
                    ",".join(cur.silver_locations if silver_locations is None else silver_locations),
                    ",".join(cur.bronze_locations if bronze_locations is None else bronze_locations),
                    cur.agent_model_endpoint if agent_model_endpoint is None else agent_model_endpoint,
                    project_id,
                ),
            )
        return self.get_project(project_id)

    def _row_to_project(self, r: sqlite3.Row) -> MigrationProject:
        return MigrationProject(
            project_id=r["project_id"],
            name=r["name"],
            execution_mode=ExecutionMode(r["execution_mode"]) if "execution_mode" in r.keys() else ExecutionMode.GENIE_TWO_WAVE,
            source_mode=SourceMode(r["source_mode"]),
            selection_mode=SelectionMode(r["selection_mode"]),
            source_account_id=r["source_account_id"],
            source_workspace_id=r["source_workspace_id"],
            source_workspace_name=r["source_workspace_name"],
            target_account_id=r["target_account_id"],
            target_catalog=r["target_catalog"],
            target_schema=r["target_schema"],
            target_warehouse_path=r["target_warehouse_path"],
            staging_volume_path=r["staging_volume_path"],
            dim_date_table=r["dim_date_table"],
            silver_locations=[loc for loc in r["silver_locations"].split(",") if loc],
            bronze_locations=[loc for loc in r["bronze_locations"].split(",") if loc],
            agent_model_endpoint=r["agent_model_endpoint"],
            created_by=r["created_by"],
            version=r["version"],
            created_at=datetime.fromisoformat(r["created_at"]),
        )

    def list_projects(self) -> list[MigrationProject]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM migration_project ORDER BY created_at DESC").fetchall()
        return [self._row_to_project(r) for r in rows]

    def get_project(self, project_id: str) -> MigrationProject | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM migration_project WHERE project_id = ?", (project_id,)).fetchone()
        return self._row_to_project(r) if r else None

    def delete_project(self, project_id: str) -> list[str]:
        """Deletes project and all dependent manifests, runs, batches, items, and validation rows. Returns deleted run_ids."""
        with self._conn() as conn:
            run_ids = [r["run_id"] for r in conn.execute("SELECT run_id FROM migration_run WHERE project_id = ?", (project_id,)).fetchall()]
            manifest_ids = [r["manifest_id"] for r in conn.execute("SELECT manifest_id FROM manifest WHERE project_id = ?", (project_id,)).fetchall()]
            for rid in run_ids:
                conn.execute("DELETE FROM rollback_snapshot WHERE run_id = ?", (rid,))
                conn.execute("DELETE FROM validation_evidence WHERE run_id = ?", (rid,))
                conn.execute("DELETE FROM migration_item WHERE run_id = ?", (rid,))
                conn.execute("DELETE FROM migration_batch WHERE run_id = ?", (rid,))
            for mid in manifest_ids:
                conn.execute("DELETE FROM approval WHERE manifest_id = ?", (mid,))
            conn.execute("DELETE FROM migration_run WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM manifest WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM project_mapping WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM report_override WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM project_availability WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM gold_build_plan WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM report_usage WHERE project_id = ?", (project_id,))
            conn.execute("DELETE FROM migration_project WHERE project_id = ?", (project_id,))
        return run_ids

    # --- Mappings & Overrides ---
    def save_mappings(self, project_id: str, rules: list[TableMappingRule]) -> None:
        with self._conn() as conn:
            for rule in rules:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO project_mapping (project_id, source_model_id, pbi_table, payload_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (project_id, rule.source_model_id, rule.pbi_table, rule.model_dump_json()),
                )

    def get_mappings(self, project_id: str) -> list[TableMappingRule]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM project_mapping WHERE project_id = ? ORDER BY source_model_id, pbi_table",
                (project_id,),
            ).fetchall()
        return [TableMappingRule.model_validate_json(r["payload_json"]) for r in rows]

    def save_availability(self, project_id: str, payload: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO project_availability (project_id, payload_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (project_id, json.dumps(payload), now),
            )

    def get_availability(self, project_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT payload_json FROM project_availability WHERE project_id = ?",
                (project_id,),
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["payload_json"])
        except Exception:
            return None

    def save_usage(self, project_id: str, payload: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO report_usage (project_id, payload_json, updated_at) VALUES (?, ?, ?)",
                (project_id, json.dumps(payload), datetime.now(timezone.utc).isoformat()),
            )

    def get_usage(self, project_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT payload_json FROM report_usage WHERE project_id = ?", (project_id,)).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def save_gold_build(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO gold_build_plan (plan_id, project_id, state, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (plan["plan_id"], plan["project_id"], plan["state"], json.dumps(plan), datetime.now(timezone.utc).isoformat()),
            )
        return plan

    def get_gold_build(self, plan_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT payload_json FROM gold_build_plan WHERE plan_id = ?", (plan_id,)).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def list_gold_builds(self, project_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM gold_build_plan WHERE project_id = ? ORDER BY updated_at DESC", (project_id,)
            ).fetchall()
        return [json.loads(r["payload_json"]) for r in rows]

    def delete_mapping(self, project_id: str, source_model_id: str, pbi_table: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM project_mapping WHERE project_id = ? AND source_model_id = ? AND pbi_table = ?",
                (project_id, source_model_id, pbi_table),
            )

    def set_report_override(self, project_id: str, report_id: str, retired: bool | None = None, gold_view_resolved: bool | None = None) -> None:
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT retired, gold_view_resolved FROM report_override WHERE project_id = ? AND report_id = ?",
                (project_id, report_id),
            ).fetchone()
            cur_ret = bool(existing["retired"]) if existing else False
            cur_gold = bool(existing["gold_view_resolved"]) if existing else False
            new_ret = cur_ret if retired is None else retired
            new_gold = cur_gold if gold_view_resolved is None else gold_view_resolved
            conn.execute(
                """
                INSERT OR REPLACE INTO report_override (project_id, report_id, retired, gold_view_resolved)
                VALUES (?, ?, ?, ?)
                """,
                (project_id, report_id, int(new_ret), int(new_gold)),
            )

    def get_report_overrides(self, project_id: str) -> dict[str, dict[str, bool]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT report_id, retired, gold_view_resolved FROM report_override WHERE project_id = ?",
                (project_id,),
            ).fetchall()
        return {
            r["report_id"]: {"retired": bool(r["retired"]), "gold_view_resolved": bool(r["gold_view_resolved"])}
            for r in rows
        }

    # --- Manifests & Approvals ---
    def save_manifest(self, m: ManifestRecord) -> ManifestRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO manifest
                (manifest_id, project_id, selection_mode, target_catalog, target_schema, model_ids_json, report_ids_json,
                 retired_ids_json, canonical_json, sha256, state, version, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    m.manifest_id,
                    m.project_id,
                    m.selection_mode.value,
                    m.target_catalog,
                    m.target_schema,
                    json.dumps(m.model_ids),
                    json.dumps(m.report_ids),
                    json.dumps(m.retired_report_ids),
                    m.canonical_json,
                    m.sha256,
                    m.state.value,
                    m.version,
                    m.created_by,
                    m.created_at.isoformat(),
                ),
            )
        return m

    def get_manifest(self, manifest_id: str) -> ManifestRecord | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM manifest WHERE manifest_id = ?", (manifest_id,)).fetchone()
        return self._row_to_manifest(r) if r else None

    def list_manifests(self, project_id: str | None = None) -> list[ManifestRecord]:
        with self._conn() as conn:
            if project_id:
                rows = conn.execute("SELECT * FROM manifest WHERE project_id = ? ORDER BY created_at DESC", (project_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM manifest ORDER BY created_at DESC").fetchall()
        return [self._row_to_manifest(r) for r in rows]

    def update_manifest_state(self, manifest_id: str, new_state: ManifestState, expected_version: int) -> ManifestRecord:
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE manifest SET state = ?, version = version + 1 WHERE manifest_id = ? AND version = ?",
                (new_state.value, manifest_id, expected_version),
            )
            if cur.rowcount == 0:
                raise ConflictError(f"Manifest '{manifest_id}' version conflict (expected {expected_version}).")
        updated = self.get_manifest(manifest_id)
        assert updated is not None
        return updated

    def save_approval(self, a: ApprovalRecord) -> ApprovalRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO approval
                (approval_id, manifest_id, manifest_sha256, target_catalog, target_schema, decision, approver, reason, decided_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    a.approval_id,
                    a.manifest_id,
                    a.manifest_sha256,
                    a.target_catalog,
                    a.target_schema,
                    a.decision,
                    a.approver,
                    a.reason,
                    a.decided_at.isoformat(),
                    a.expires_at.isoformat(),
                ),
            )
        return a

    def get_latest_approval(self, manifest_id: str) -> ApprovalRecord | None:
        with self._conn() as conn:
            r = conn.execute(
                "SELECT * FROM approval WHERE manifest_id = ? ORDER BY decided_at DESC LIMIT 1",
                (manifest_id,),
            ).fetchone()
        if not r:
            return None
        return ApprovalRecord(
            approval_id=r["approval_id"],
            manifest_id=r["manifest_id"],
            manifest_sha256=r["manifest_sha256"],
            target_catalog=r["target_catalog"],
            target_schema=r["target_schema"],
            decision=r["decision"],
            approver=r["approver"],
            reason=r["reason"],
            decided_at=datetime.fromisoformat(r["decided_at"]),
            expires_at=datetime.fromisoformat(r["expires_at"]),
        )

    # --- Runs, Batches & Items ---
    def save_run(self, run: MigrationRunRecord, outbox_topic: str | None = None, idempotency_key: str | None = None) -> MigrationRunRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO migration_run (run_id, project_id, manifest_id, state, current_wave, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.run_id,
                    run.project_id,
                    run.manifest_id,
                    run.state.value,
                    run.current_wave,
                    run.version,
                    run.created_at.isoformat(),
                    run.updated_at.isoformat(),
                ),
            )
            if outbox_topic and idempotency_key:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO outbox_event (event_id, topic, idempotency_key, payload_json, status, created_at)
                    VALUES (?, ?, ?, ?, 'dispatched', ?)
                    """,
                    (
                        f"obx_{uuid.uuid4().hex[:10]}",
                        outbox_topic,
                        idempotency_key,
                        json.dumps({"run_id": run.run_id, "manifest_id": run.manifest_id}),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
        return run

    def update_run(self, run_id: str, state: RunState, current_wave: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE migration_run SET state = ?, current_wave = ?, version = version + 1, updated_at = ? WHERE run_id = ?",
                (state.value, current_wave, datetime.now(timezone.utc).isoformat(), run_id),
            )

    def save_batch(self, b: BatchRecord) -> BatchRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO migration_batch
                (batch_id, run_id, wave, batch_no, volume_path, generated_prompt, state, item_ids_json, artifact_files_json, version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b.batch_id,
                    b.run_id,
                    b.wave,
                    b.batch_no,
                    b.volume_path,
                    b.generated_prompt,
                    b.state,
                    json.dumps(b.item_ids),
                    json.dumps(b.artifact_files),
                    b.version,
                ),
            )
        return b

    def update_batch_state(self, batch_id: str, state: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE migration_batch SET state = ?, version = version + 1 WHERE batch_id = ?", (state, batch_id))

    def save_item(self, item: MigrationItemRecord) -> MigrationItemRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO migration_item
                (item_id, run_id, batch_id, asset_type, source_id, display_name, readiness_state,
                 artifact_sha256, artifact_path, target_object_id, state, reason_code, attempt, version, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.item_id,
                    item.run_id,
                    item.batch_id,
                    item.asset_type,
                    item.source_id,
                    item.display_name,
                    item.readiness_state.value,
                    item.artifact_sha256,
                    item.artifact_path,
                    item.target_object_id,
                    item.state,
                    item.reason_code,
                    item.attempt,
                    item.version,
                    item.updated_at.isoformat(),
                ),
            )
        return item

    def get_run(self, run_id: str) -> MigrationRunRecord | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM migration_run WHERE run_id = ?", (run_id,)).fetchone()
            if not r:
                return None
            batches = conn.execute(
                "SELECT * FROM migration_batch WHERE run_id = ? ORDER BY wave ASC, batch_no ASC",
                (run_id,),
            ).fetchall()
            items = conn.execute(
                "SELECT * FROM migration_item WHERE run_id = ? ORDER BY asset_type DESC, display_name ASC",
                (run_id,),
            ).fetchall()
        return MigrationRunRecord(
            run_id=r["run_id"],
            project_id=r["project_id"],
            manifest_id=r["manifest_id"],
            state=RunState(r["state"]),
            current_wave=r["current_wave"],
            version=r["version"],
            created_at=datetime.fromisoformat(r["created_at"]),
            updated_at=datetime.fromisoformat(r["updated_at"]),
            batches=[
                BatchRecord(
                    batch_id=b["batch_id"],
                    run_id=b["run_id"],
                    wave=b["wave"],
                    batch_no=b["batch_no"],
                    volume_path=b["volume_path"],
                    generated_prompt=b["generated_prompt"],
                    state=b["state"],
                    item_ids=json.loads(b["item_ids_json"]),
                    artifact_files=json.loads(b["artifact_files_json"]),
                    version=b["version"],
                )
                for b in batches
            ],
            items=[
                MigrationItemRecord(
                    item_id=i["item_id"],
                    run_id=i["run_id"],
                    batch_id=i["batch_id"],
                    asset_type=i["asset_type"],
                    source_id=i["source_id"],
                    display_name=i["display_name"],
                    readiness_state=ReadinessState(i["readiness_state"]),
                    artifact_sha256=i["artifact_sha256"],
                    artifact_path=i["artifact_path"],
                    target_object_id=i["target_object_id"],
                    state=i["state"],
                    reason_code=i["reason_code"],
                    attempt=i["attempt"],
                    version=i["version"],
                    updated_at=datetime.fromisoformat(i["updated_at"]),
                )
                for i in items
            ],
        )

    def list_runs(self, project_id: str | None = None) -> list[MigrationRunRecord]:
        with self._conn() as conn:
            if project_id:
                rows = conn.execute("SELECT run_id FROM migration_run WHERE project_id = ? ORDER BY created_at DESC", (project_id,)).fetchall()
            else:
                rows = conn.execute("SELECT run_id FROM migration_run ORDER BY created_at DESC").fetchall()
        return [run for r in rows if (run := self.get_run(r["run_id"])) is not None]

    # --- Validation Evidence ---
    def save_validation_results(self, results: list[ValidationResultRecord]) -> None:
        with self._conn() as conn:
            for v in results:
                conn.execute(
                    """
                    INSERT INTO validation_evidence
                    (evidence_id, run_id, item_id, asset_name, check_code, check_name, status,
                     pbi_refresh_ts, delta_snapshot_ts, pbi_query, dbx_query, summary, diffs_json, executed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        v.evidence_id,
                        v.run_id,
                        v.item_id,
                        v.asset_name,
                        v.check_code,
                        v.check_name,
                        v.status.value,
                        v.pbi_refresh_ts.isoformat() if v.pbi_refresh_ts else None,
                        v.delta_snapshot_ts.isoformat() if v.delta_snapshot_ts else None,
                        v.pbi_query,
                        v.dbx_query,
                        v.summary,
                        json.dumps(v.diffs),
                        v.executed_at.isoformat(),
                    ),
                )

    def list_validation_results(self, run_id: str) -> list[ValidationResultRecord]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM validation_evidence WHERE run_id = ? ORDER BY asset_name, check_code",
                (run_id,),
            ).fetchall()
        return [
            ValidationResultRecord(
                evidence_id=r["evidence_id"],
                run_id=r["run_id"],
                item_id=r["item_id"],
                asset_name=r["asset_name"],
                check_code=r["check_code"],
                check_name=r["check_name"],
                status=CheckStatus(r["status"]),
                pbi_refresh_ts=datetime.fromisoformat(r["pbi_refresh_ts"]) if r["pbi_refresh_ts"] else None,
                delta_snapshot_ts=datetime.fromisoformat(r["delta_snapshot_ts"]) if r["delta_snapshot_ts"] else None,
                pbi_query=r["pbi_query"],
                dbx_query=r["dbx_query"],
                summary=r["summary"],
                diffs=json.loads(r["diffs_json"]),
                executed_at=datetime.fromisoformat(r["executed_at"]),
            )
            for r in rows
        ]

    def accept_validation_exception(self, evidence_id: str, actor: str, reason: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE validation_evidence SET status = 'pass', summary = summary || ' [Accepted by ' || ? || ': ' || ? || ']' WHERE evidence_id = ?",
                (actor, reason, evidence_id),
            )

    # --- Rollback Snapshots ---
    def save_rollback_snapshot(
        self,
        *,
        run_id: str,
        item_id: str,
        asset_type: str,
        display_name: str,
        target_object_id: str,
        action_taken: str,
        previous_payload: str = "",
    ) -> RollbackSnapshotRecord:
        sid = f"snp_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc)
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO rollback_snapshot
                (snapshot_id, run_id, item_id, asset_type, display_name, target_object_id, action_taken, previous_payload, rolled_back, created_at, rolled_back_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, NULL)
                """,
                (sid, run_id, item_id, asset_type, display_name, target_object_id, action_taken, previous_payload, now.isoformat()),
            )
        return RollbackSnapshotRecord(
            snapshot_id=sid,
            run_id=run_id,
            item_id=item_id,
            asset_type=asset_type,
            display_name=display_name,
            target_object_id=target_object_id,
            action_taken=action_taken,
            has_previous_payload=bool(previous_payload),
            rolled_back=False,
            created_at=now,
        )

    def list_rollback_snapshots(self, run_id: str, include_payload: bool = False) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM rollback_snapshot WHERE run_id = ? ORDER BY created_at DESC",
                (run_id,),
            ).fetchall()
        out = []
        for r in rows:
            rec = RollbackSnapshotRecord(
                snapshot_id=r["snapshot_id"],
                run_id=r["run_id"],
                item_id=r["item_id"],
                asset_type=r["asset_type"],
                display_name=r["display_name"],
                target_object_id=r["target_object_id"],
                action_taken=r["action_taken"],
                has_previous_payload=bool(r["previous_payload"]),
                rolled_back=bool(r["rolled_back"]),
                created_at=datetime.fromisoformat(r["created_at"]),
                rolled_back_at=datetime.fromisoformat(r["rolled_back_at"]) if r["rolled_back_at"] else None,
            ).model_dump(mode="json")
            if include_payload:
                rec["previous_payload"] = r["previous_payload"]
            out.append(rec)
        return out

    def mark_snapshot_rolled_back(self, snapshot_id: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE rollback_snapshot SET rolled_back = 1, rolled_back_at = ? WHERE snapshot_id = ?",
                (datetime.now(timezone.utc).isoformat(), snapshot_id),
            )

    def delete_batches_for_wave(self, run_id: str, min_wave: int) -> None:
        with self._conn() as conn:
            b_ids = [
                r["batch_id"]
                for r in conn.execute("SELECT batch_id FROM migration_batch WHERE run_id = ? AND wave >= ?", (run_id, min_wave)).fetchall()
            ]
            for bid in b_ids:
                conn.execute("DELETE FROM migration_item WHERE run_id = ? AND batch_id = ?", (run_id, bid))
            conn.execute("DELETE FROM migration_batch WHERE run_id = ? AND wave >= ?", (run_id, min_wave))

    # --- Audit ---
    def append_audit(
        self,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str,
        correlation_id: str,
        payload: dict[str, Any] | None = None,
    ) -> AuditEventRecord:
        evt = AuditEventRecord(
            event_id=f"aud_{uuid.uuid4().hex[:10]}",
            occurred_at=datetime.now(timezone.utc),
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            correlation_id=correlation_id,
            payload=payload or {},
        )
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO audit_event (event_id, occurred_at, actor, action, resource_type, resource_id, correlation_id, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evt.event_id,
                    evt.occurred_at.isoformat(),
                    evt.actor,
                    evt.action,
                    evt.resource_type,
                    evt.resource_id,
                    evt.correlation_id,
                    json.dumps(evt.payload),
                ),
            )
        return evt

    def list_audit(self, limit: int = 100) -> list[AuditEventRecord]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM audit_event ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [
            AuditEventRecord(
                event_id=r["event_id"],
                occurred_at=datetime.fromisoformat(r["occurred_at"]),
                actor=r["actor"],
                action=r["action"],
                resource_type=r["resource_type"],
                resource_id=r["resource_id"],
                correlation_id=r["correlation_id"],
                payload=json.loads(r["payload_json"]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_manifest(r: sqlite3.Row) -> ManifestRecord:
        return ManifestRecord(
            manifest_id=r["manifest_id"],
            project_id=r["project_id"],
            selection_mode=SelectionMode(r["selection_mode"]),
            target_catalog=r["target_catalog"],
            target_schema=r["target_schema"],
            model_ids=json.loads(r["model_ids_json"]),
            report_ids=json.loads(r["report_ids_json"]),
            retired_report_ids=json.loads(r["retired_ids_json"]),
            canonical_json=r["canonical_json"],
            sha256=r["sha256"],
            state=ManifestState(r["state"]),
            version=r["version"],
            created_by=r["created_by"],
            created_at=datetime.fromisoformat(r["created_at"]),
        )


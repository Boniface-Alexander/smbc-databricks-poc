from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from pydantic import BaseModel, Field


class SourceMode(StrEnum):
    FABRIC_GIT = "fabric_git"
    XMLA_LIVECONNECT = "xmla_liveconnect"
    FABRIC_API = "fabric_api"
    DEMO = "demo"


class ExecutionMode(StrEnum):
    GENIE_TWO_WAVE = "genie_two_wave"
    DIRECT_AUTOMATED = "direct_automated"


class SelectionMode(StrEnum):
    SINGLE = "single"
    MULTIPLE = "multiple"
    WORKSPACE = "workspace"
    USAGE = "usage"
    HYBRID = "hybrid"


class ReadinessState(StrEnum):
    READY = "ready"
    NEEDS_GOLD_VIEW = "needs_gold_view"
    NEEDS_REVIEW = "needs_review"
    RETIRE_CANDIDATE = "retire_candidate"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class LayoutFormat(StrEnum):
    PBIR_LEGACY = "PBIR_LEGACY"
    PBIR_ENHANCED = "PBIR_ENHANCED"
    UNSUPPORTED = "UNSUPPORTED"


class ManifestState(StrEnum):
    DRAFT = "draft"
    FROZEN = "frozen"
    APPROVED = "approved"
    CONSUMED = "consumed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    REVOKED = "revoked"


class RunState(StrEnum):
    QUEUED = "queued"
    PREFLIGHT_SANITIZING = "preflight_sanitizing"
    WAVE1_AWAITING_OPERATOR = "wave1_awaiting_operator"
    WAVE1_VALIDATING = "wave1_validating"
    WAVE2_STAGING = "wave2_staging"
    WAVE2_AWAITING_OPERATOR = "wave2_awaiting_operator"
    WAVE2_RECONCILING = "wave2_reconciling"
    WAVE2_VALIDATING = "wave2_validating"
    COMPLETED = "completed"
    COMPLETED_WITH_EXCEPTIONS = "completed_with_exceptions"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class CheckStatus(StrEnum):
    PASS = "pass"
    REVIEW = "review"
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


class Role(StrEnum):
    PLATFORM_ADMIN = "platform_admin"
    OPERATOR = "operator"
    APPROVER = "approver"
    BI_OWNER = "bi_owner"
    AUDITOR = "auditor"


class UserContext(BaseModel):
    user_id: str
    display_name: str
    roles: list[Role]


class WorkspaceInfo(BaseModel):
    workspace_id: str
    name: str
    capacity_type: str = "Fabric F64"
    git_connected: bool = True
    xmla_read_only: bool = True
    report_count: int = 0
    model_count: int = 0


class SemanticModelInfo(BaseModel):
    model_id: str
    workspace_id: str
    name: str
    storage_mode: str = "Import"
    last_refresh_utc: datetime | None = None
    tables: list[str] = Field(default_factory=list)
    measure_count: int = 0
    rls_roles: list[str] = Field(default_factory=list)
    has_m_transforms: bool = False
    local_date_table_count: int = 0


class UsageMetrics(BaseModel):
    views_28d: int = 0
    unique_viewers_28d: int = 0
    days_since_last_view: int | None = None
    trend_ratio: float = 0.5
    criticality: float | None = None
    score: float = 0.0
    confidence: str = "High"
    review_tier: int = 3


class SanitizationFinding(BaseModel):
    code: str
    severity: str  # info | warning | blocker
    message: str
    table_name: str | None = None
    gold_view_sql_stub: str | None = None


class ReportInfo(BaseModel):
    report_id: str
    workspace_id: str
    workspace_name: str
    name: str
    model_id: str
    model_name: str
    owner: str
    layout_format: LayoutFormat = LayoutFormat.PBIR_LEGACY
    visual_count: int = 0
    page_count: int = 1
    custom_visuals: list[str] = Field(default_factory=list)
    readiness: ReadinessState = ReadinessState.READY
    retired: bool = False
    usage: UsageMetrics = Field(default_factory=UsageMetrics)
    findings: list[SanitizationFinding] = Field(default_factory=list)


class TableMappingRule(BaseModel):
    source_model_id: str
    pbi_table: str
    uc_catalog: str
    uc_schema: str
    uc_table: str
    column_renames: dict[str, str] = Field(default_factory=dict)
    uc_verified: bool = True
    has_uc_comments: bool = True
    has_pk_fk: bool = True
    model_scoped: bool = False
    match_method: str = "manual"
    confidence: float = 1.0
    approval_status: str = "approved"
    decided_by: str = ""
    decided_at: str = ""


class PlatformAccount(BaseModel):
    account_id: str
    name: str
    plugin_id: str  # fabric | fabric_git | databricks
    auth_mode: str  # service_principal | oauth | pat | oauth_m2m | local_path | demo
    config: dict[str, Any] = Field(default_factory=dict)
    masked_secrets: dict[str, str] = Field(default_factory=dict)
    last_test_status: str = "untested"  # untested | connected | failed
    last_test_message: str = ""
    owner: str = "operator@useready.com"
    updated_at: datetime


class MigrationProject(BaseModel):
    project_id: str
    name: str
    execution_mode: ExecutionMode = ExecutionMode.GENIE_TWO_WAVE
    source_mode: SourceMode
    selection_mode: SelectionMode
    source_account_id: str = ""
    source_workspace_id: str = "__all__"
    source_workspace_name: str = "All Discovered Workspaces"
    target_account_id: str = ""
    target_catalog: str
    target_schema: str
    target_folder: str = "/Shared/bi-migration-factory"
    dashboard_permissions: list[dict[str, str]] = Field(default_factory=list)
    target_warehouse_path: str = "/sql/1.0/warehouses/smbc_serverless_s"
    staging_volume_path: str = "/Volumes/semabridge_dev/migration_factory/staging"
    dim_date_table: str = "prod_gold.common.dim_date"
    silver_locations: list[str] = Field(default_factory=list)
    bronze_locations: list[str] = Field(default_factory=list)
    agent_model_endpoint: str = ""
    created_by: str
    version: int = 1
    created_at: datetime


class ManifestRecord(BaseModel):
    manifest_id: str
    project_id: str
    selection_mode: SelectionMode
    target_catalog: str
    target_schema: str
    model_ids: list[str]
    report_ids: list[str]
    retired_report_ids: list[str] = Field(default_factory=list)
    canonical_json: str
    sha256: str
    state: ManifestState
    version: int = 1
    created_by: str
    created_at: datetime


class ApprovalRecord(BaseModel):
    approval_id: str
    manifest_id: str
    manifest_sha256: str
    target_catalog: str
    target_schema: str
    decision: str
    approver: str
    reason: str | None = None
    decided_at: datetime
    expires_at: datetime


class BatchRecord(BaseModel):
    batch_id: str
    run_id: str
    wave: int  # 1 = Metric Views (.tmdl), 2 = Dashboards (.pbit)
    batch_no: int
    volume_path: str
    generated_prompt: str
    state: str
    item_ids: list[str] = Field(default_factory=list)
    artifact_files: list[dict[str, Any]] = Field(default_factory=list)
    version: int = 1


class MigrationItemRecord(BaseModel):
    item_id: str
    run_id: str
    batch_id: str | None = None
    asset_type: str  # semantic_model | report
    source_id: str
    display_name: str
    readiness_state: ReadinessState
    artifact_sha256: str | None = None
    artifact_path: str | None = None
    target_object_id: str | None = None
    state: str
    reason_code: str | None = None
    attempt: int = 1
    version: int = 1
    updated_at: datetime


class MigrationRunRecord(BaseModel):
    run_id: str
    project_id: str
    manifest_id: str
    state: RunState
    current_wave: int = 1
    version: int = 1
    created_at: datetime
    updated_at: datetime
    batches: list[BatchRecord] = Field(default_factory=list)
    items: list[MigrationItemRecord] = Field(default_factory=list)


class ValidationResultRecord(BaseModel):
    evidence_id: str
    run_id: str
    item_id: str
    asset_name: str
    check_code: str
    check_name: str
    status: CheckStatus
    pbi_refresh_ts: datetime | None = None
    delta_snapshot_ts: datetime | None = None
    pbi_query: str | None = None
    dbx_query: str | None = None
    summary: str
    diffs: list[dict[str, Any]] = Field(default_factory=list)
    executed_at: datetime


class AuditEventRecord(BaseModel):
    event_id: str
    occurred_at: datetime
    actor: str
    action: str
    resource_type: str
    resource_id: str
    correlation_id: str
    payload: dict[str, Any] = Field(default_factory=dict)


class RollbackSnapshotRecord(BaseModel):
    snapshot_id: str
    run_id: str
    item_id: str
    asset_type: str  # dashboard | metric_view
    display_name: str
    target_object_id: str
    action_taken: str  # created | updated
    has_previous_payload: bool = False
    rolled_back: bool = False
    created_at: datetime
    rolled_back_at: datetime | None = None


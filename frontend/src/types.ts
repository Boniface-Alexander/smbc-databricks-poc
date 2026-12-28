export interface PlatformAccount {
  account_id: string;
  name: string;
  plugin_id: 'fabric' | 'fabric_git' | 'databricks';
  auth_mode: string;
  config: Record<string, string>;
  masked_secrets: Record<string, string>;
  last_test_status: 'untested' | 'connected' | 'failed';
  last_test_message: string;
  owner: string;
  updated_at: string;
}

export interface DiscoveredOption {
  value: string;
  label: string;
}

export interface MigrationProject {
  project_id: string;
  name: string;
  execution_mode: 'genie_two_wave' | 'direct_automated';
  source_mode: 'fabric_git' | 'xmla_liveconnect' | 'fabric_api' | 'demo';
  selection_mode: 'single' | 'multiple' | 'workspace' | 'usage' | 'hybrid';
  source_account_id: string;
  source_workspace_id: string;
  source_workspace_name: string;
  target_account_id: string;
  target_catalog: string;
  target_schema: string;
  target_warehouse_path: string;
  staging_volume_path: string;
  dim_date_table: string;
  silver_locations: string[];
  bronze_locations: string[];
  agent_model_endpoint: string;
  created_by: string;
  version: number;
  created_at: string;
}

export type Verdict = 'green' | 'amber' | 'red' | 'unknown';

export interface EtlChecklistRow {
  pbi_table: string;
  columns: string[];
  reports: string[];
}

export interface AmberGroup {
  pbi_table: string;
  base_layer: string | null;
  base_table: string | null;
  reports: string[];
}

export interface PortfolioReport {
  report_id: string;
  report_name: string;
  verdict: Verdict;
  path: number | null;
  wave: number | null;
  missing_tables: number;
  missing_columns: number;
  flag_count: number;
  migration_status: string;
}

export interface GoldBuildSummary {
  plan_id: string;
  pbi_table: string;
  target_fqn: string;
  state: string;
  reports: string[];
  validation_message: string;
}

export interface Portfolio {
  project_id: string;
  scanned_at: string | null;
  medallion_configured: boolean;
  summary: { total: number; green: number; amber: number; red: number; unknown: number; migrated: number; verified: number };
  waves: { wave: number | null; label: string; reports: PortfolioReport[] }[];
  etl_checklist: EtlChecklistRow[];
  amber_groups: AmberGroup[];
  gold_builds: GoldBuildSummary[];
}

export interface GoldBuildPlan extends GoldBuildSummary {
  base_table: string;
  base_layer: string;
  ddl_sql: string;
  columns: { pbi_column: string; alias: string; expression: string; origin: string; note: string }[];
  unresolved: { name: string; reason: string }[];
  compiles: boolean | null;
  created_by: string;
  approved_by: string | null;
  error: string | null;
}

export interface UsageMetrics {
  views_28d: number;
  unique_viewers_28d: number;
  days_since_last_view: number | null;
  trend_ratio: number;
  criticality: number | null;
  score: number;
  confidence: string;
  review_tier: number;
}

export interface SanitizationFinding {
  code: string;
  severity: 'info' | 'warning' | 'blocker';
  message: string;
  table_name?: string | null;
  gold_view_sql_stub?: string | null;
}

export interface ReportInfo {
  report_id: string;
  workspace_id: string;
  workspace_name: string;
  name: string;
  model_id: string;
  model_name: string;
  owner: string;
  layout_format: 'PBIR_LEGACY' | 'PBIR_ENHANCED' | 'UNSUPPORTED';
  visual_count: number;
  page_count: number;
  custom_visuals: string[];
  readiness: 'ready' | 'needs_gold_view' | 'needs_review' | 'retire_candidate' | 'unsupported' | 'unknown';
  retired: boolean;
  usage: UsageMetrics;
  findings: SanitizationFinding[];
}

export interface SemanticModelInfo {
  model_id: string;
  workspace_id: string;
  name: string;
  storage_mode: string;
  last_refresh_utc: string | null;
  tables: string[];
  measure_count: number;
  rls_roles: string[];
  has_m_transforms: boolean;
  local_date_table_count: number;
}

export interface PreflightResponse {
  project: MigrationProject;
  summary: {
    total_reports: number;
    ready: number;
    needs_gold_view: number;
    needs_review: number;
    retired_or_unused: number;
    shared_models: number;
  };
  reports: ReportInfo[];
  models: SemanticModelInfo[];
  gold_view_stubs: {
    report_id: string;
    report_name: string;
    table_name: string;
    sql_stub: string;
  }[];
}

export interface ColumnAvailability {
  pbi_column: string;
  dbx_column: string | null;
  data_type: string;
  available: boolean;
  is_calculated?: boolean;
  pbi_data_type?: string;
  type_check?: 'compatible' | 'incompatible' | 'unknown';
  type_reason?: string;
  nullable?: boolean | null;
  comment?: string | null;
  tags?: Record<string, string | null>;
}

export interface TableAvailability {
  pbi_table: string;
  dbx_schema?: string | null;
  dbx_table: string | null;
  status: 'available' | 'partial' | 'missing';
  total_columns: number;
  available_columns: number;
  missing_columns: number;
  columns: ColumnAvailability[];
  row_status?: 'has_rows' | 'empty' | 'unknown';
  last_altered?: string | null;
  age_days?: number | null;
  stale?: boolean;
  table_comment?: string | null;
  table_tags?: Record<string, string | null>;
  table_type?: string | null;
}

export interface ReportAvailability {
  report_id: string;
  report_name: string;
  model_id: string;
  model_name: string;
  matched_schema?: string | null;
  status: 'ready' | 'missing_columns' | 'missing_tables' | 'error';
  can_proceed: boolean;
  total_tables: number;
  available_tables: number;
  missing_tables: number;
  total_columns: number;
  available_columns: number;
  missing_columns: number;
  error: string | null;
  tables: TableAvailability[];
  check_scope?: 'report' | 'model';
  unused_tables?: string[];
  page_count?: number | null;
  migration_flags?: MigrationFlag[];
  type_mismatches?: { table: string; column: string; pbi_type: string; databricks_type: string; reason: string }[];
  data_quality?: {
    tables_checked: number;
    populated: number;
    empty: number;
    unknown: number;
    stale?: number;
    max_age_days?: number;
    type_mismatches: number;
  };
  verdict?: Verdict;
  path?: number | null;
  wave?: number | null;
}

export interface MigrationFlag {
  code: string;
  severity: string;
  message: string;
}

export interface SemanticModelReadiness {
  model_id: string;
  model_name: string;
  report_count: number;
  reports: { report_id: string; report_name: string; status: ReportAvailability['status'] }[];
  status: ReportAvailability['status'];
  missing_tables: string[];
  missing_columns: string[];
}

export interface RemediationImpact {
  gap: string;
  kind: 'table' | 'column';
  unlocks: number;
  affects: number;
  reports: string[];
  models: string[];
}

export interface DataAvailabilityResponse {
  semantic_models?: SemanticModelReadiness[];
  remediation_impact?: RemediationImpact[];
  project_id: string;
  scope?: 'schema' | 'catalog';
  target_catalog: string;
  target_schema: string;
  schemas_scanned?: string[];
  available_uc_tables?: Record<string, string[]>;
  checked_at: string;
  schema_table_count: number;
  dbx_error: string | null;
  sensitivity_label_scan?: 'checked' | 'unavailable';
  summary: {
    total_checked: number;
    ready: number;
    missing_columns: number;
    missing_tables: number;
    errors: number;
    green?: number;
    amber?: number;
    red?: number;
    unknown?: number;
  };
  reports: ReportAvailability[];
}

export interface AvailabilityProgress {
  project_id: string;
  status: 'idle' | 'scanning' | 'ready' | 'failed';
  percent: number;
  stage: string;
  completed_reports: number;
  total_reports: number;
  result?: DataAvailabilityResponse | null;
  error?: string | null;
}

export interface TableMappingRule {
  source_model_id: string;
  pbi_table: string;
  uc_catalog: string;
  uc_schema: string;
  uc_table: string;
  column_renames: Record<string, string>;
  uc_verified: boolean;
  has_uc_comments: boolean;
  has_pk_fk: boolean;
  model_scoped?: boolean;
  match_method?: string;
  confidence?: number;
  approval_status?: 'pending' | 'approved' | 'rejected';
  decided_by?: string;
  decided_at?: string;
}

export interface MappingTypeCheck {
  status: 'compatible' | 'incompatible' | 'missing_table' | 'unchecked';
  checked_columns: number;
  issues: string[];
}

export interface ManifestRecord {
  manifest_id: string;
  project_id: string;
  selection_mode: string;
  target_catalog: string;
  target_schema: string;
  model_ids: string[];
  report_ids: string[];
  retired_report_ids: string[];
  canonical_json: string;
  sha256: string;
  state: string;
  version: number;
  created_by: string;
  created_at: string;
  approval?: {
    approval_id: string;
    approver: string;
    decision: string;
    reason: string | null;
    decided_at: string;
    expires_at: string;
  } | null;
}

export interface BatchRecord {
  batch_id: string;
  run_id: string;
  wave: number;
  batch_no: number;
  volume_path: string;
  generated_prompt: string;
  state: string;
  item_ids: string[];
  artifact_files: {
    item_id: string;
    filename: string;
    sha256: string;
    byte_size: number;
    format: string;
    uploaded_to_uc?: boolean;
    upload_error?: string;
    stripped_auto_dates?: number;
    pdf_filename?: string;
    pdf_byte_size?: number;
    pdf_uploaded_to_uc?: boolean;
    pdf_status?: string;
    screenshot_paths?: string[];
    screenshot_status?: string;
    visual_spec_filename?: string;
    color_palette?: string[];
    visual_type_counts?: Record<string, number>;
  }[];
}

export interface MigrationItemRecord {
  item_id: string;
  run_id: string;
  batch_id: string | null;
  asset_type: 'semantic_model' | 'report';
  source_id: string;
  display_name: string;
  readiness_state: string;
  artifact_sha256: string | null;
  artifact_path: string | null;
  target_object_id: string | null;
  state: string;
  reason_code: string | null;
  updated_at: string;
}

export interface MigrationRunRecord {
  execution_mode?: ExecutionModeLabel;
  run_id: string;
  project_id: string;
  manifest_id: string;
  state: string;
  current_wave: number;
  created_at: string;
  updated_at: string;
  batches: BatchRecord[];
  items: MigrationItemRecord[];
}

export interface ValidationResultRecord {
  evidence_id: string;
  run_id: string;
  item_id: string;
  asset_name: string;
  check_code: string;
  check_name: string;
  status: 'pass' | 'review' | 'fail' | 'not_applicable';
  pbi_refresh_ts: string | null;
  delta_snapshot_ts: string | null;
  pbi_query: string | null;
  dbx_query: string | null;
  summary: string;
  diffs: {
    measure: string;
    grain: string;
    pbi: number | null;
    dbx: number;
    status: string;
    detail: string;
  }[];
  executed_at: string;
}

export interface AuditEventRecord {
  event_id: string;
  occurred_at: string;
  actor: string;
  action: string;
  resource_type: string;
  resource_id: string;
  correlation_id: string;
  payload: Record<string, unknown>;
}

export interface GenieCliInfo {
  installed: boolean;
  hosted_databricks_app?: boolean;
  binary_path: string;
  databricks_cli_installed: boolean;
  install_command: string;
  login_command: string;
}

export interface GenieCliJob {
  run_id: string;
  batch_id: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  logs: string[];
  exit_code: number | null;
  started_at: string;
  finished_at: string | null;
}

export interface ProjectReadiness {
  project_id: string;
  fabric: {
    dedicated_capacity: boolean;
    auto_pdf_supported: boolean;
    workspace_type: string;
    message: string;
  };
  databricks: {
    schema_ok: boolean;
    schema_message: string;
    table_count: number;
    volume_ok: boolean;
    volume_message: string;
    workspace_url: string;
    volume_explorer_url: string;
    dashboards_url: string;
  };
  genie_cli: GenieCliInfo;
  medallion?: { layer: string; location: string; ok: boolean; message: string }[];
  genie_powerbi_connector?: {
    applicable: boolean;
    verified: boolean;
    message: string;
  };
}

export interface ExecutionModeLabel {
  code: 'workspace_importbi' | 'genie_exec' | 'direct_lakeview_api';
  label: string;
}

export interface RunProgress {
  execution_mode?: ExecutionModeLabel;
  run_id: string;
  status: 'staging' | 'ready' | 'failed';
  percent: number;
  stage: string;
  total_reports: number;
  completed_reports: number;
  failed_reports: number;
  batches_ready: number;
  total_batches: number;
  has_shared_model: boolean;
  error: string;
  cli_jobs: Record<string, GenieCliJob>;
  genie_cli: GenieCliInfo;
  databricks_urls: {
    workspace_url?: string;
    volume_explorer_url?: string;
    dashboards_url?: string;
  };
  run: MigrationRunRecord;
}

export interface ValidationReportResponse {
  run_id: string;
  item_id: string;
  report_name: string;
  target_dashboard_id: string;
  target_dashboard_name: string;
  target_dashboard_url?: string;
  has_live_dashboard: boolean;
  overall_accuracy_score: number;
  scores: {
    pages: number;
    visuals: number;
    filters: number;
    colors: number;
    data_parity: number;
  };
  pages: {
    source_count: number;
    target_count: number;
    matched: string[];
    missing: string[];
    target_names: string[];
  };
  visuals: {
    source_count: number;
    target_count: number;
    matched: { page: string; source_title: string; source_type: string; target_title: string; target_type: string }[];
    substituted: { page: string; source_title: string; source_type: string; target_title: string; target_type: string; reason: string }[];
    missing: { page: string; source_title: string; source_type: string; reason: string }[];
  };
  filters: {
    source_slicers: { page: string; label: string }[];
    target_filter_count: number;
    target_filters: { page: string; title: string }[];
  };
  colors: {
    source_palette: string[];
    target_palette: string[];
    matched: string[];
  };
  parity: {
    total_checks: number;
    passed: number;
    review: number;
    failed: number;
    checks: {
      evidence_id: string;
      check_code: string;
      check_name: string;
      status: string;
      summary: string;
      diffs: { measure: string; grain: string; pbi: number | null; dbx: number | null; status: string; detail?: string }[];
    }[];
  };
  dataset_count: number;
  gap_notes: string[];
  genie_polish_prompt: string;
  execution_mode?: ExecutionModeLabel;
  has_source_pdf: boolean;
  source_pdf_url: string | null;
  has_source_screenshot: boolean;
  has_target_screenshot: boolean;
  target_screenshot_url: string | null;
  vision_qa: {
    visual_match_score?: number;
    summary?: string;
    layout_findings?: string[];
    formatting_gaps?: string[];
    color_findings?: string[];
    missing_visuals?: string[];
    polish_actions?: string[];
    endpoint?: string;
  } | null;
  genie_cli?: GenieCliInfo;
  polish_job?: (GenieCliJob & { attached_images?: string[] }) | null;
}


export interface LiveSyncItem {
  item_id: string;
  report_name: string;
  synced: boolean;
  dashboard_id: string;
  dashboard_name: string;
  synced_at: string;
  url: string;
}

export interface LiveSyncStatus {
  run_id: string;
  since: string;
  checked_at: string;
  total: number;
  synced: number;
  percent: number;
  items: LiveSyncItem[];
}

export interface SecurityCheck {
  code: string;
  title: string;
  status: 'pass' | 'review' | 'fail';
  detail: string;
}

export interface SecurityChecksResponse {
  run_id: string;
  item_id: string;
  report_name: string;
  schemas: string[];
  checks: SecurityCheck[];
}

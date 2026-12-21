import type {
  AuditEventRecord,
  AvailabilityProgress,
  DataAvailabilityResponse,
  DiscoveredOption,
  GenieCliInfo,
  GenieCliJob,
  GoldBuildPlan,
  LiveSyncStatus,
  ManifestRecord,
  MappingTypeCheck,
  MigrationProject,
  MigrationRunRecord,
  PlatformAccount,
  Portfolio,
  PreflightResponse,
  ProjectReadiness,
  RunProgress,
  SecurityChecksResponse,
  TableMappingRule,
  ValidationReportResponse,
  ValidationResultRecord,
} from './types';

import type { TenantOverview } from './components/EnterpriseOverview';

const BASE = '/api/v1/migration-factory';

export class ApiError extends Error {
  code: string;
  status: number;

  constructor(message: string, code: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
  });
  const data = await resp.json();
  if (!resp.ok) {
    throw new ApiError(data?.error?.message || `Request failed (${resp.status})`, data?.error?.code || '', resp.status);
  }
  return data as T;
}

export const api = {
  health: () =>
    request<{
      status: string;
      version: string;
      env: string;
      allow_self_approval: boolean;
      genie_cli?: GenieCliInfo;
      quotas: Record<string, { used: number; limit: number }>;
    }>('/health'),

  // Encrypted Account Vault & Live Resource Discovery
  listAccounts: (pluginId?: string) =>
    request<{ accounts: PlatformAccount[] }>(pluginId ? `/settings/accounts?plugin_id=${pluginId}` : '/settings/accounts'),

  saveAccount: (payload: {
    account_id?: string;
    name: string;
    plugin_id: string;
    auth_mode: string;
    config: Record<string, string>;
    secrets: Record<string, string>;
  }) => request<PlatformAccount>('/settings/accounts', { method: 'POST', body: JSON.stringify(payload) }),

  testAccount: (accountId: string) =>
    request<{ status: string; message: string; account: PlatformAccount }>(`/settings/accounts/${accountId}/test`, {
      method: 'POST',
    }),

  deleteAccount: (accountId: string) =>
    request<{ status: string }>(`/settings/accounts/${accountId}`, { method: 'DELETE' }),

  importEnvAccounts: () =>
    request<{ imported_count: number; accounts: PlatformAccount[] }>('/settings/accounts/import-env', {
      method: 'POST',
    }),

  startFabricDeviceOAuth: (tenantId = 'organizations') =>
    request<{ flow_id: string; user_code: string; verification_uri: string; message: string }>(
      '/settings/oauth/fabric/device-start',
      { method: 'POST', body: JSON.stringify({ tenant_id: tenantId }) }
    ),

  pollFabricDeviceOAuth: (flowId: string) =>
    request<{ status: string; username?: string; account?: PlatformAccount; error?: string }>(
      `/settings/oauth/fabric/device-poll/${flowId}`
    ),

  discoverResources: (
    pluginId: string,
    payload: { resource_kind: string; account_id?: string; config?: Record<string, string> }
  ) =>
    request<{ plugin_id: string; resource_kind: string; account_id: string; options: DiscoveredOption[]; message: string }>(
      `/endpoints/${pluginId}/discover`,
      { method: 'POST', body: JSON.stringify(payload) }
    ),

  listProjects: () => request<{ projects: MigrationProject[] }>('/projects'),

  createProject: (payload: {
    name: string;
    execution_mode: 'genie_two_wave' | 'direct_automated';
    source_mode: string;
    selection_mode: string;
    source_account_id?: string;
    source_workspace_id?: string;
    source_workspace_name?: string;
    target_account_id?: string;
    target_catalog: string;
    target_schema: string;
    target_warehouse_path?: string;
    staging_volume_path?: string;
    dim_date_table: string;
  }) => request<MigrationProject>('/projects', { method: 'POST', body: JSON.stringify(payload) }),

  getPortfolio: (projectId: string) => request<Portfolio>(`/projects/${projectId}/portfolio`),

  syncUsage: (projectId: string) =>
    request<{ synced_at: string; reports_with_views: number; view_events: number }>(`/projects/${projectId}/usage/sync`, { method: 'POST' }),

  listModelEndpoints: (projectId: string) =>
    request<{ endpoints: DiscoveredOption[] }>(`/projects/${projectId}/model-endpoints`),

  listGoldBuilds: (projectId: string) => request<{ plans: GoldBuildPlan[] }>(`/projects/${projectId}/gold-builds`),

  proposeGoldBuilds: (projectId: string) =>
    request<{ plans: GoldBuildPlan[] }>(`/projects/${projectId}/gold-builds`, { method: 'POST', body: JSON.stringify({}) }),

  approveGoldBuild: (planId: string, approver: string) =>
    request<GoldBuildPlan>(`/gold-builds/${planId}/approve`, { method: 'POST', headers: { 'X-Actor-Email': approver } }),

  applyGoldBuild: (planId: string) =>
    request<{ plan: GoldBuildPlan; verdicts: Record<string, string> }>(`/gold-builds/${planId}/apply`, { method: 'POST' }),

  rollbackGoldBuild: (planId: string) =>
    request<{ plan: GoldBuildPlan; verdicts: Record<string, string> }>(`/gold-builds/${planId}/rollback`, { method: 'POST' }),

  updateProject: (projectId: string, payload: Record<string, string>) =>
    request<MigrationProject>(`/projects/${projectId}`, { method: 'PATCH', body: JSON.stringify(payload) }),

  deleteProject: (projectId: string) =>
    request<{ status: string; project_id: string }>(`/projects/${projectId}`, { method: 'DELETE' }),

  getPreflight: (projectId: string) => request<PreflightResponse>(`/projects/${projectId}/preflight`),

  getProjectReadiness: (projectId: string) => request<ProjectReadiness>(`/projects/${projectId}/readiness`),

  getSavedAvailability: (projectId: string) =>
    request<{ availability: DataAvailabilityResponse | null }>(`/projects/${projectId}/availability`),

  getAvailabilityProgress: (projectId: string) =>
    request<AvailabilityProgress>(`/projects/${projectId}/availability/progress`),

  checkDataAvailability: (
    projectId: string,
    reportIds?: string[],
    scope: 'schema' | 'catalog' = 'schema',
    asyncMode: boolean = false
  ) =>
    request<DataAvailabilityResponse | AvailabilityProgress>(`/projects/${projectId}/availability`, {
      method: 'POST',
      body: JSON.stringify({ ...(reportIds ? { report_ids: reportIds } : {}), scope, async: asyncMode }),
    }),

  overrideReport: (projectId: string, reportId: string, body: { retired?: boolean; gold_view_resolved?: boolean }) =>
    request<PreflightResponse>(`/projects/${projectId}/reports/${reportId}/override`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getMappings: (projectId: string) =>
    request<{ mappings: TableMappingRule[]; type_checks?: Record<string, MappingTypeCheck> }>(`/projects/${projectId}/mappings`),

  decideMapping: (projectId: string, sourceModelId: string, pbiTable: string, decision: 'approved' | 'rejected') =>
    request<{ mappings: TableMappingRule[]; type_checks: Record<string, MappingTypeCheck> }>(`/projects/${projectId}/mappings/decision`, {
      method: 'POST',
      body: JSON.stringify({ source_model_id: sourceModelId, pbi_table: pbiTable, decision }),
    }),

  saveMappings: (projectId: string, mappings: TableMappingRule[]) =>
    request<{ mappings: TableMappingRule[] }>(`/projects/${projectId}/mappings`, {
      method: 'PUT',
      body: JSON.stringify({ mappings }),
    }),

  listManifests: (projectId?: string) =>
    request<{ manifests: ManifestRecord[] }>(projectId ? `/manifests?project_id=${projectId}` : '/manifests'),

  freezeManifest: (projectId: string, reportIds: string[]) =>
    request<ManifestRecord>('/manifests', {
      method: 'POST',
      body: JSON.stringify({ project_id: projectId, report_ids: reportIds }),
    }),

  approveManifest: (
    manifestId: string,
    payload: { manifest_sha256: string; target_catalog: string; target_schema: string; approver: string; reason: string }
  ) =>
    request<{ manifest: ManifestRecord }>(`/manifests/${manifestId}/approve`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listRuns: (projectId?: string) =>
    request<{ runs: MigrationRunRecord[] }>(projectId ? `/runs?project_id=${projectId}` : '/runs'),

  startRun: (manifestId: string, opts?: { async?: boolean; batch_size?: number }) =>
    request<MigrationRunRecord>('/runs', {
      method: 'POST',
      headers: { 'Idempotency-Key': `run_${manifestId}_${Date.now()}` },
      body: JSON.stringify({ manifest_id: manifestId, async: opts?.async ?? true, batch_size: opts?.batch_size }),
    }),

  getRunProgress: (runId: string) => request<RunProgress>(`/runs/${runId}/progress`),

  reconcileAllBatches: (runId: string, notes?: string) =>
    request<MigrationRunRecord>(`/runs/${runId}/reconcile-all`, {
      method: 'POST',
      body: JSON.stringify({ notes: notes || 'Verified live Databricks objects' }),
    }),

  runBatchGenieCli: (runId: string, batchId: string) =>
    request<GenieCliJob>(`/runs/${runId}/batches/${batchId}/run-genie-cli`, {
      method: 'POST',
    }),

  runAllGenieCli: (runId: string) =>
    request<{ jobs: GenieCliJob[] }>(`/runs/${runId}/run-all-genie-cli`, {
      method: 'POST',
    }),

  runLiveParity: (runId: string) =>
    request<{ results: ValidationResultRecord[] }>(`/runs/${runId}/parity-check`, {
      method: 'POST',
    }),

  completeBatch: (runId: string, batchId: string, notes?: string) =>
    request<MigrationRunRecord>(`/runs/${runId}/batches/${batchId}/complete`, {
      method: 'POST',
      body: JSON.stringify({ notes: notes || 'Verified in Genie Code status card' }),
    }),

  getValidation: (runId: string) => request<{ results: ValidationResultRecord[] }>(`/runs/${runId}/validation`),

  getValidationReport: (runId: string, itemId: string) =>
    request<ValidationReportResponse>(`/runs/${runId}/items/${itemId}/validation-report`),

  polishItemViaGenieCli: (runId: string, itemId: string, customInstructions = '') =>
    request<{ job: GenieCliJob & { attached_images?: string[] } }>(`/runs/${runId}/items/${itemId}/polish-genie-cli`, {
      method: 'POST',
      body: JSON.stringify({ custom_instructions: customInstructions }),
    }),

  getItemPolishStatus: (runId: string, itemId: string) =>
    request<{ run_id: string; item_id: string; job: (GenieCliJob & { attached_images?: string[] }) | null }>(
      `/runs/${runId}/items/${itemId}/polish-status`,
    ),

  submitVisualQa: async (runId: string, itemId: string, file: File, endpoint?: string): Promise<ValidationReportResponse> => {
    const fd = new FormData();
    fd.append('file', file);
    if (endpoint) fd.append('endpoint', endpoint);
    const resp = await fetch(`${BASE}/runs/${runId}/items/${itemId}/visual-qa`, {
      method: 'POST',
      body: fd,
    });
    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        msg = body.message || body.detail || msg;
      } catch {
        // ignore
      }
      throw new Error(msg);
    }
    return resp.json() as Promise<ValidationReportResponse>;
  },

  acceptException: (evidenceId: string, reason: string) =>
    request<{ evidence_id: string; status: string }>(`/validation/${evidenceId}/exception`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  promoteRun: (runId: string) =>
    request<{
      branch: string;
      release_dir: string;
      exported_files: string[];
      live_dashboards?: { name: string; dashboard_id: string; url: string }[];
      databricks_dashboards_url?: string;
      dabs_command: string;
    }>(`/runs/${runId}/promote`, {
      method: 'POST',
    }),

  deployItemToDatabricks: (runId: string, itemId: string) =>
    request<{ dashboard_id: string; display_name: string; url: string; action?: string }>(
      `/runs/${runId}/items/${itemId}/deploy-databricks`,
      { method: 'POST' }
    ),

  liveSyncStatus: (runId: string, since: string) =>
    request<LiveSyncStatus>(`/runs/${runId}/live-sync-status${since ? `?since=${encodeURIComponent(since)}` : ''}`),

  getSecurityChecks: (runId: string, itemId: string) =>
    request<SecurityChecksResponse>(`/runs/${runId}/items/${itemId}/security-checks`),

  signoffSecurity: (runId: string, itemId: string, note: string) =>
    request<{ signoff: { actor: string; at: string; note: string } | null }>(`/runs/${runId}/items/${itemId}/security-signoff`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),

  evidencePackUrl: (runId: string, itemId: string) => `${BASE}/runs/${runId}/items/${itemId}/evidence-pack`,

  tenantOverview: (refresh: boolean) =>
    request<{ account_id: string; account_name: string; status: 'running' | 'done'; result: TenantOverview | null }>(
      `/enterprise/overview${refresh ? '?refresh=1' : ''}`
    ),

  sourceDrift: (runId: string) =>
    request<{ run_id: string; checked_at: string; items: Record<string, { status: 'current' | 'stale' | 'unknown'; detail: string }> }>(
      `/runs/${runId}/source-drift`
    ),

  projectHistory: (projectId: string, runId?: string) =>
    request<{
      source: 'delta' | 'unavailable';
      target: string;
      error: string | null;
      scans: { run_kind: string; scope: string; scanned_at: string; summary: Record<string, number> }[];
      readiness: { report_id: string; report_name: string; readiness_state: string; missing_tables: number; missing_columns: number; scanned_at: string }[];
      validation: { evidence_id: string; item_id: string; asset_name: string; check_code: string; status: string; summary: string; executed_at: string }[];
    }>(`/projects/${projectId}/history${runId ? `?run_id=${runId}` : ''}`),

  applyFidelityFixes: (runId: string, itemId: string) =>
    request<{ dashboard_id: string; changes: string[]; not_applied: string[]; updated: boolean }>(
      `/runs/${runId}/items/${itemId}/apply-fidelity-fixes`,
      { method: 'POST' }
    ),

  rollbackItem: (runId: string, itemId: string) =>
    request<{ run_id: string; item_id: string; results: { display_name: string; ok: boolean; detail: string }[] }>(
      `/runs/${runId}/items/${itemId}/rollback`,
      { method: 'POST' }
    ),

  rollbackRun: (runId: string, targetStage: 'full_rollback' | 'wave2' | 'wave1') =>
    request<{ run: MigrationRunRecord; target_stage: string; rollback_results: { display_name: string; ok: boolean; detail: string }[] }>(
      `/runs/${runId}/rollback`,
      { method: 'POST', body: JSON.stringify({ target_stage: targetStage }) }
    ),

  listSnapshots: (runId: string) =>
    request<{
      snapshots: {
        snapshot_id: string;
        item_id: string;
        asset_type: string;
        display_name: string;
        target_object_id: string;
        action_taken: string;
        has_previous_payload: boolean;
        rolled_back: boolean;
        created_at: string;
        rolled_back_at: string | null;
      }[];
    }>(`/runs/${runId}/snapshots`),

  artifactDownloadUrl: (runId: string, itemId: string) => `${BASE}/runs/${runId}/items/${itemId}/artifact`,

  itemPdfDownloadUrl: (runId: string, itemId: string) => `${BASE}/runs/${runId}/items/${itemId}/pdf`,

  attachItemPdf: async (runId: string, itemId: string, file: File): Promise<MigrationRunRecord> => {
    const form = new FormData();
    form.append('file', file);
    const resp = await fetch(`${BASE}/runs/${runId}/items/${itemId}/attach-pdf`, {
      method: 'POST',
      body: form,
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data?.error?.message || `PDF upload failed (${resp.status})`);
    }
    return data as MigrationRunRecord;
  },

  batchZipDownloadUrl: (runId: string, batchId: string) => `${BASE}/runs/${runId}/batches/${batchId}/download-zip`,

  listAudit: () => request<{ events: AuditEventRecord[] }>('/audit'),
};


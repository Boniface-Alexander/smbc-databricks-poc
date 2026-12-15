import React, { useEffect, useState } from 'react';
import {
  ArrowRight,
  Check,
  CheckCircle2,
  Copy,
  Database,
  Download,
  ExternalLink,
  FileCode2,
  GitBranch,
  KeyRound,
  Layers,
  Play,
  Rocket,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api';
import { FabricDeviceLoginButton } from './FabricDeviceLoginButton';
import { SmartResourceField } from './SmartResourceField';
import type {
  ManifestRecord,
  MigrationProject,
  MigrationRunRecord,
  PlatformAccount,
  PreflightResponse,
  TableMappingRule,
  ValidationResultRecord,
} from '../types';

interface WizardProps {
  activeProject: MigrationProject | null;
  accounts: PlatformAccount[];
  onRefreshAccounts: () => Promise<void>;
  onProjectCreated: (proj: MigrationProject) => void;
  onProjectUpdated: (proj: MigrationProject) => void;
  onRunUpdated: (run: MigrationRunRecord) => void;
  onOpenSettings: () => void;
  step: number;
  setStep: (s: number) => void;
}

const STEP_LABELS = [
  'Endpoints & Project',
  'Accounts & Workspaces',
  'Clean-Data & Mapping',
  'Review Plan & Approval',
  'Stage & /importBI',
  'BI-Truth & Promote',
];

export const WizardView: React.FC<WizardProps> = ({
  activeProject,
  accounts,
  onRefreshAccounts,
  onProjectCreated,
  onProjectUpdated,
  onRunUpdated,
  onOpenSettings,
  step,
  setStep,
}) => {
  // Step 1
  const [projName, setProjName] = useState('');
  const [executionMode, setExecutionMode] = useState<'genie_two_wave' | 'direct_automated'>('genie_two_wave');
  const [sourceMode, setSourceMode] = useState<'fabric_api' | 'fabric_git' | 'xmla_liveconnect'>('fabric_api');
  const [selectionMode, setSelectionMode] = useState<'workspace' | 'usage' | 'multiple' | 'single'>('workspace');

  // Step 2: Live Source & Target Accounts + Workspace / Catalog / Schema / Warehouse / Volume
  const [sourceAccountId, setSourceAccountId] = useState('');
  const [sourceWorkspaceId, setSourceWorkspaceId] = useState('');
  const [sourceWorkspaceName, setSourceWorkspaceName] = useState('');
  const [targetAccountId, setTargetAccountId] = useState('');
  const [targetCatalog, setTargetCatalog] = useState('');
  const [targetSchema, setTargetSchema] = useState('');
  const [targetWarehousePath, setTargetWarehousePath] = useState('');
  const [stagingVolumePath, setStagingVolumePath] = useState('');
  const [dimDateTable, setDimDateTable] = useState('prod_gold.common.dim_date');

  // Steps 3-6
  const [step3Tab, setStep3Tab] = useState<'preflight' | 'mappings'>('preflight');
  const [preflight, setPreflight] = useState<PreflightResponse | null>(null);
  const [selectedReportIds, setSelectedReportIds] = useState<string[]>([]);
  const [activeStub, setActiveStub] = useState<{ report_id: string; table_name: string; sql_stub: string } | null>(null);
  const [mappings, setMappings] = useState<TableMappingRule[]>([]);
  const [manifest, setManifest] = useState<ManifestRecord | null>(null);
  const [approverEmail, setApproverEmail] = useState('');
  const [approvalReason, setApprovalReason] = useState('Approved for Two-Wave Genie /importBI migration');
  const [run, setRun] = useState<MigrationRunRecord | null>(null);
  const [validation, setValidation] = useState<ValidationResultRecord[]>([]);
  const [promotion, setPromotion] = useState<{
    branch: string;
    release_dir: string;
    exported_files: string[];
    live_dashboards?: { name: string; dashboard_id: string; url: string }[];
    databricks_dashboards_url?: string;
    dabs_command: string;
  } | null>(null);
  const [deployedUrls, setDeployedUrls] = useState<Record<string, { dashboard_id: string; url: string }>>({});
  const [deployingItemId, setDeployingItemId] = useState<string | null>(null);
  const [rollingBackItemId, setRollingBackItemId] = useState<string | null>(null);
  const [uploadingPdfItemId, setUploadingPdfItemId] = useState<string | null>(null);
  const [snapshots, setSnapshots] = useState<
    {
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
    }[]
  >([]);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const sourcePluginId = sourceMode === 'fabric_git' ? 'fabric_git' : 'fabric';
  const sourceAccounts = accounts.filter((a) => a.plugin_id === sourcePluginId);
  const targetAccounts = accounts.filter((a) => a.plugin_id === 'databricks');
  const selectedTargetAccount = targetAccounts.find((a) => a.account_id === targetAccountId);

  useEffect(() => {
    if (!activeProject) return;
    setProjName(activeProject.name);
    setExecutionMode(activeProject.execution_mode || 'genie_two_wave');
    if (activeProject.source_mode !== 'demo') setSourceMode(activeProject.source_mode);
    if (['usage', 'workspace', 'multiple', 'single'].includes(activeProject.selection_mode)) {
      setSelectionMode(activeProject.selection_mode as 'usage' | 'workspace' | 'multiple' | 'single');
    }
    setSourceAccountId(activeProject.source_account_id || sourceAccounts[0]?.account_id || '');
    setSourceWorkspaceId(activeProject.source_workspace_id || '');
    setSourceWorkspaceName(activeProject.source_workspace_name || '');
    setTargetAccountId(activeProject.target_account_id || targetAccounts[0]?.account_id || '');
    setTargetCatalog(activeProject.target_catalog || '');
    setTargetSchema(activeProject.target_schema || '');
    setTargetWarehousePath(activeProject.target_warehouse_path || '');
    setStagingVolumePath(activeProject.staging_volume_path || '');
    setDimDateTable(activeProject.dim_date_table || 'prod_gold.common.dim_date');
    loadProjectState(activeProject.project_id, Boolean(activeProject.source_account_id && activeProject.source_workspace_id));
  }, [activeProject?.project_id]);

  useEffect(() => {
    if (!sourceAccounts.some((a) => a.account_id === sourceAccountId) && sourceAccounts.length > 0) {
      setSourceAccountId(sourceAccounts[0].account_id);
    }
  }, [sourcePluginId, accounts.length]);

  useEffect(() => {
    if (!targetAccounts.some((a) => a.account_id === targetAccountId) && targetAccounts.length > 0) {
      const first = targetAccounts[0];
      setTargetAccountId(first.account_id);
      if (!targetCatalog && first.config.catalog) setTargetCatalog(first.config.catalog);
      if (!targetSchema && first.config.schema) setTargetSchema(first.config.schema);
      if (!targetWarehousePath && first.config.http_path) setTargetWarehousePath(first.config.http_path);
      if (!stagingVolumePath && first.config.staging_volume) setStagingVolumePath(first.config.staging_volume);
    }
  }, [accounts.length]);

  async function loadProjectState(projectId: string, runPreflight: boolean) {
    try {
      const [mp, mfs, rns] = await Promise.all([
        api.getMappings(projectId),
        api.listManifests(projectId),
        api.listRuns(projectId),
      ]);
      setMappings(mp.mappings);
      setManifest(mfs.manifests[0] || null);
      if (rns.runs.length > 0) {
        setRun(rns.runs[0]);
        const [val, snps] = await Promise.all([
          api.getValidation(rns.runs[0].run_id),
          api.listSnapshots(rns.runs[0].run_id),
        ]);
        setValidation(val.results);
        setSnapshots(snps.snapshots);
      } else {
        setRun(null);
        setValidation([]);
        setSnapshots([]);
      }
      if (runPreflight) {
        const pf = await api.getPreflight(projectId);
        setPreflight(pf);
        setSelectedReportIds(pf.reports.filter((r) => !r.retired && r.readiness !== 'unsupported').map((r) => r.report_id));
      }
    } catch {
      // Errors surfaced when user explicitly inspects workspace
    }
  }

  async function handleStep1Continue() {
    if (!projName.trim()) {
      setError('Enter a Project Name to begin.');
      return;
    }
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      let proj = activeProject;
      if (!proj || projName.trim() !== proj.name) {
        proj = await api.createProject({
          name: projName.trim(),
          execution_mode: executionMode,
          source_mode: sourceMode,
          selection_mode: selectionMode,
          source_account_id: sourceAccountId || sourceAccounts[0]?.account_id || '',
          source_workspace_id: sourceWorkspaceId,
          source_workspace_name: sourceWorkspaceName,
          target_account_id: targetAccountId || targetAccounts[0]?.account_id || '',
          target_catalog: targetCatalog,
          target_schema: targetSchema,
          target_warehouse_path: targetWarehousePath,
          staging_volume_path: stagingVolumePath,
          dim_date_table: dimDateTable,
        });
        onProjectCreated(proj);
      } else if (proj.execution_mode !== executionMode || proj.source_mode !== sourceMode) {
        const updated = await api.updateProject(proj.project_id, {
          execution_mode: executionMode,
          source_mode: sourceMode,
        });
        onProjectUpdated(updated);
      }
      setStep(2);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to create project');
    } finally {
      setBusy(false);
    }
  }

  async function handleStep2SaveAndInspect() {
    if (!activeProject) {
      setError('Create or select a project in Step 1 first.');
      return;
    }
    if (!sourceAccountId) {
      setError('Select a connected Fabric / Fabric Git account (or sign in with Microsoft).');
      return;
    }
    if (!sourceWorkspaceId) {
      setError('Select a Source Fabric Workspace.');
      return;
    }
    if (!targetAccountId || !targetCatalog.trim() || !targetSchema.trim()) {
      setError('Select a Target Databricks Account, Unity Catalog, and Migration Schema.');
      return;
    }
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const updated = await api.updateProject(activeProject.project_id, {
        execution_mode: executionMode,
        source_mode: sourceMode,
        selection_mode: selectionMode,
        source_account_id: sourceAccountId,
        source_workspace_id: sourceWorkspaceId,
        source_workspace_name: sourceWorkspaceName || sourceWorkspaceId,
        target_account_id: targetAccountId,
        target_catalog: targetCatalog.trim(),
        target_schema: targetSchema.trim(),
        target_warehouse_path: targetWarehousePath.trim(),
        staging_volume_path: stagingVolumePath.trim() || `/Volumes/${targetCatalog.trim()}/${targetSchema.trim()}/staging`,
        dim_date_table: dimDateTable.trim(),
      });
      onProjectUpdated(updated);
      const pf = await api.getPreflight(updated.project_id);
      const mp = await api.getMappings(updated.project_id);
      setPreflight(pf);
      setMappings(mp.mappings);
      setSelectedReportIds(pf.reports.filter((r) => !r.retired && r.readiness !== 'unsupported').map((r) => r.report_id));
      setNotice(`Discovered ${pf.summary.total_reports} live report(s) and ${pf.models.length} semantic model(s) from "${updated.source_workspace_name}".`);
      setStep(3);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Workspace inspection failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleOverride(reportId: string, body: { retired?: boolean; gold_view_resolved?: boolean }) {
    if (!activeProject) return;
    setError(null);
    setBusy(true);
    try {
      const pf = await api.overrideReport(activeProject.project_id, reportId, body);
      setPreflight(pf);
      setSelectedReportIds(pf.reports.filter((r) => !r.retired && r.readiness !== 'unsupported').map((r) => r.report_id));
      setActiveStub(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Override failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveMappings() {
    if (!activeProject) return;
    setError(null);
    setBusy(true);
    try {
      const res = await api.saveMappings(activeProject.project_id, mappings);
      setMappings(res.mappings);
      setNotice('Saved Unity Catalog table mappings.');
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to save mappings');
    } finally {
      setBusy(false);
    }
  }

  async function handleFreezeManifest() {
    if (!activeProject) return;
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const mf = await api.freezeManifest(activeProject.project_id, selectedReportIds);
      setManifest(mf);
      setNotice(`Manifest ${mf.manifest_id} frozen (SHA-256 ${mf.sha256.slice(0, 16)}…).`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to freeze manifest');
    } finally {
      setBusy(false);
    }
  }

  async function handleApproveManifest() {
    if (!manifest) return;
    if (!approverEmail.trim()) {
      setError('Enter the Approver email address.');
      return;
    }
    setError(null);
    setBusy(true);
    try {
      const res = await api.approveManifest(manifest.manifest_id, {
        manifest_sha256: manifest.sha256,
        target_catalog: manifest.target_catalog,
        target_schema: manifest.target_schema,
        approver: approverEmail.trim(),
        reason: approvalReason,
      });
      setManifest(res.manifest);
      setNotice(`Manifest approved by ${approverEmail.trim()}.`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Approval rejected');
    } finally {
      setBusy(false);
    }
  }

  async function handleStartRun() {
    if (!manifest) return;
    setError(null);
    setBusy(true);
    try {
      const started = await api.startRun(manifest.manifest_id);
      setRun(started);
      onRunUpdated(started);
      if (executionMode === 'direct_automated') {
        const [val, snps] = await Promise.all([api.getValidation(started.run_id), api.listSnapshots(started.run_id)]);
        setValidation(val.results);
        setSnapshots(snps.snapshots);
        setNotice(`Direct Automated Run ${started.run_id} completed — live dashboards deployed to Databricks with pre-deploy snapshots.`);
        setStep(6);
      } else {
        setNotice(`Run ${started.run_id} staged — Wave 1 (.tmdl) files prepared for Genie /importBI.`);
        setStep(5);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to extract & stage Wave 1');
    } finally {
      setBusy(false);
    }
  }

  async function handleCompleteBatch(batchId: string, wave: number) {
    if (!run) return;
    setError(null);
    setBusy(true);
    try {
      const updated = await api.completeBatch(run.run_id, batchId);
      setRun(updated);
      onRunUpdated(updated);
      const val = await api.getValidation(updated.run_id);
      setValidation(val.results);
      if (wave === 1) {
        setNotice('Wave 1 reconciled against Unity Catalog — clean .pbit files staged for Wave 2.');
      } else {
        setNotice('Wave 2 reconciled against Lakeview Dashboards API.');
        setStep(6);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Batch transition failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleAcceptException(evidenceId: string) {
    if (!run) return;
    setBusy(true);
    try {
      await api.acceptException(evidenceId, 'Reviewed side-by-side by BI Owner and accepted.');
      const val = await api.getValidation(run.run_id);
      setValidation(val.results);
    } finally {
      setBusy(false);
    }
  }

  async function handlePromote() {
    if (!run) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.promoteRun(run.run_id);
      setPromotion(res);
      setNotice(`Exported ${res.exported_files.length} files to ${res.release_dir}`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Promotion failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleDeployItem(itemId: string) {
    if (!run) return;
    setDeployingItemId(itemId);
    setError(null);
    setNotice(null);
    try {
      const res = await api.deployItemToDatabricks(run.run_id, itemId);
      setDeployedUrls((prev) => ({ ...prev, [itemId]: { dashboard_id: res.dashboard_id, url: res.url } }));
      const [snps, rns] = await Promise.all([api.listSnapshots(run.run_id), api.listRuns(activeProject?.project_id)]);
      setSnapshots(snps.snapshots);
      const refreshed = rns.runs.find((r) => r.run_id === run.run_id);
      if (refreshed) setRun(refreshed);
      setNotice(
        `Deployed "${res.display_name}" (${res.action || 'created'}) to Databricks (${res.dashboard_id}). Pre-deploy snapshot saved for 1-click rollback.`
      );
      onRunUpdated(refreshed || run);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Databricks Lakeview deploy failed');
    } finally {
      setDeployingItemId(null);
    }
  }

  async function handleRollbackItem(itemId: string) {
    if (!run) return;
    setRollingBackItemId(itemId);
    setError(null);
    setNotice(null);
    try {
      const res = await api.rollbackItem(run.run_id, itemId);
      setDeployedUrls((prev) => {
        const next = { ...prev };
        delete next[itemId];
        return next;
      });
      const [snps, rns] = await Promise.all([api.listSnapshots(run.run_id), api.listRuns(activeProject?.project_id)]);
      setSnapshots(snps.snapshots);
      const refreshed = rns.runs.find((r) => r.run_id === run.run_id);
      if (refreshed) setRun(refreshed);
      const msg = res.results.map((r) => r.detail).join(' · ');
      setNotice(`Rollback complete: ${msg}`);
      onRunUpdated(refreshed || run);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Item rollback failed');
    } finally {
      setRollingBackItemId(null);
    }
  }

  async function handleRollbackRun(targetStage: 'full_rollback' | 'wave2' | 'wave1') {
    if (!run) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.rollbackRun(run.run_id, targetStage);
      setRun(res.run);
      setDeployedUrls({});
      const snps = await api.listSnapshots(run.run_id);
      setSnapshots(snps.snapshots);
      onRunUpdated(res.run);
      if (targetStage === 'wave1' || targetStage === 'wave2') {
        setNotice(`Reverted run ${run.run_id} back to ${targetStage.toUpperCase()} (${res.rollback_results.length} Databricks object(s) rolled back).`);
        setStep(5);
      } else {
        setNotice(`Full rollback complete for run ${run.run_id} (${res.rollback_results.length} Databricks object(s) trashed/restored).`);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Run rollback failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleAttachPdf(itemId: string, file: File) {
    if (!run) return;
    setUploadingPdfItemId(itemId);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.attachItemPdf(run.run_id, itemId, file);
      setRun(updated);
      onRunUpdated(updated);
      setNotice(`Attached visual PDF "${file.name}" — updated /importBI command and batch ZIP automatically.`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'PDF attachment failed');
    } finally {
      setUploadingPdfItemId(null);
    }
  }

  function copyText(text: string, id: string) {
    navigator.clipboard?.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1800);
  }

  return (
    <div>
      {/* Header + 6-Step Circular Stepper (Exact SemaBridge Style) */}
      <div className="sb-page-header">
        <div>
          <h1 className="sb-page-title">
            {step === 1 ? 'Create BI Migration Project' : `${step}. ${STEP_LABELS[step - 1]}`}
          </h1>
          <p className="sb-page-subtitle">
            Connect live Fabric &amp; Databricks accounts · Clean-Data Pre-Flight · Two-Wave Genie /importBI
          </p>
        </div>

        <div className="sb-stepper" aria-label="Migration Steps">
          {[1, 2, 3, 4, 5, 6].map((n, idx) => (
            <div className="sb-step-wrap" key={n}>
              <button
                type="button"
                title={STEP_LABELS[idx]}
                onClick={() => setStep(n)}
                className={`sb-step-circle ${step === n ? 'active' : step > n ? 'done' : ''}`}
              >
                {step > n ? <Check size={13} /> : n}
              </button>
              {n < 6 && <div className={`sb-step-line ${step > n ? 'done' : ''}`} />}
            </div>
          ))}
        </div>
      </div>

      {/* Onboarding hint if no accounts are connected yet */}
      {accounts.length === 0 && (
        <div className="sb-alert info">
          <span>
            <strong>Connect your platforms first:</strong> Add your Microsoft Fabric and Databricks accounts in{' '}
            <strong>Accounts &amp; Settings</strong> (or sign in with Microsoft in Step 2) to discover live workspaces and Unity Catalog schemas.
          </span>
          <button className="sb-btn-primary" style={{ height: 32, fontSize: 12 }} onClick={onOpenSettings}>
            Configure Accounts →
          </button>
        </div>
      )}

      {error && (
        <div className="sb-alert error">
          <span>{error}</span>
          <button className="sb-btn-secondary" onClick={() => setError(null)}>
            Dismiss
          </button>
        </div>
      )}
      {notice && (
        <div className="sb-alert success">
          <span>{notice}</span>
          <button className="sb-btn-secondary" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      {/* STEP 1: Project & Endpoints (Clean SemaBridge Card) */}
      {step === 1 && (
        <div className="sb-card">
          <div style={{ marginBottom: 18 }}>
            <label className="sb-label">Project Name</label>
            <input
              className="sb-input"
              value={projName}
              onChange={(e) => setProjName(e.target.value)}
              placeholder="e.g. Finance Reports -> Databricks"
            />
          </div>

          <div className="sb-grid-2" style={{ marginBottom: 18 }}>
            <button
              type="button"
              className={`sb-mode-card ${executionMode === 'genie_two_wave' ? 'selected' : ''}`}
              onClick={() => setExecutionMode('genie_two_wave')}
            >
              <div className="sb-mode-card-title">Genie Code /importBI (Two-Wave + PDF Visual Ref)</div>
              <div className="sb-mode-card-desc">
                Wave 1 stages .tmdl Metric Views &amp; Wave 2 stages sanitized .pbit + rendered PDF + Power BI color spec to UC Volume with tailored /importBI prompts.
              </div>
            </button>

            <button
              type="button"
              className={`sb-mode-card ${executionMode === 'direct_automated' ? 'selected' : ''}`}
              onClick={() => setExecutionMode('direct_automated')}
            >
              <div className="sb-mode-card-title">Direct Automated Migration (Single-Pass Lakeview API)</div>
              <div className="sb-mode-card-desc">
                Fastest &amp; 100% unattended — compiles Power BI charts &amp; theme colors to .lvdash.json and deploys live AI/BI Dashboards directly with rollback snapshots.
              </div>
            </button>
          </div>

          <div className="sb-grid-2">
            <div>
              <label className="sb-label">Source Endpoint</label>
              <select
                className="sb-select"
                value={sourceMode}
                onChange={(e) => setSourceMode(e.target.value as 'fabric_api' | 'fabric_git' | 'xmla_liveconnect')}
              >
                <option value="fabric_api">Microsoft Fabric / Power BI Service (Live REST API)</option>
                <option value="fabric_git">Microsoft Fabric Git Mirror (Read-Only PBIP Folder)</option>
                <option value="xmla_liveconnect">Power BI XMLA Read-Only + Export LiveConnect</option>
              </select>
            </div>

            <div>
              <label className="sb-label">Target Endpoint</label>
              <select className="sb-select" defaultValue="dbx_aibi">
                <option value="dbx_aibi">Databricks AI/BI Dashboards &amp; Unity Catalog Metric Views</option>
              </select>
            </div>
          </div>

          <div className="sb-footer-actions">
            <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
              Next: connect accounts and pick your live Source Fabric Workspace &amp; Target Databricks Catalog/Schema.
            </span>
            <button className="sb-btn-primary" onClick={handleStep1Continue} disabled={busy}>
              Continue to Configuration <ArrowRight size={15} />
            </button>
          </div>
        </div>
      )}

      {/* STEP 2: Live Source & Target Accounts + Workspace Selection */}
      {step === 2 && (
        <>
          <div className="sb-card">
            <div className="sb-card-header">
              <div>
                <div className="sb-section-tag">Source Connection</div>
                <h2 className="sb-card-title">
                  {sourceMode === 'fabric_git' ? 'Microsoft Fabric Git Mirror' : 'Microsoft Fabric / Power BI Service'}
                </h2>
              </div>

              <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8, flexWrap: 'wrap' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <KeyRound size={14} style={{ color: 'var(--sb-text-muted)' }} />
                  <select
                    className="sb-select"
                    style={{ height: 34, minWidth: 240 }}
                    value={sourceAccountId}
                    onChange={(e) => setSourceAccountId(e.target.value)}
                  >
                    <option value="">
                      {sourceAccounts.length === 0 ? `No saved ${sourcePluginId.toUpperCase()} account` : '— Select saved account —'}
                    </option>
                    {sourceAccounts.map((a) => (
                      <option key={a.account_id} value={a.account_id}>
                        {a.name} ({a.auth_mode})
                      </option>
                    ))}
                  </select>
                </div>

                {sourcePluginId === 'fabric' && (
                  <FabricDeviceLoginButton
                    onAuthenticated={async (acc) => {
                      await onRefreshAccounts();
                      setSourceAccountId(acc.account_id);
                      setNotice(`Signed in to Microsoft Fabric as ${acc.config?.user || acc.name}.`);
                    }}
                  />
                )}

                <button type="button" className="sb-btn-secondary" onClick={onOpenSettings}>
                  + Manage Accounts
                </button>
              </div>
            </div>

            <div className="sb-grid-2">
              <SmartResourceField
                label="Source Fabric Workspace"
                pluginId={sourcePluginId}
                accountId={sourceAccountId}
                resourceKind="workspaces"
                value={sourceWorkspaceId}
                onChange={(val, lbl) => {
                  setSourceWorkspaceId(val);
                  setSourceWorkspaceName(lbl ? lbl.split(' (')[0] : val);
                }}
                placeholder="workspace-guid"
              />

              <div>
                <label className="sb-label">Selection Scope</label>
                <select
                  className="sb-select"
                  value={selectionMode}
                  onChange={(e) => setSelectionMode(e.target.value as 'workspace' | 'usage' | 'multiple' | 'single')}
                >
                  <option value="workspace">Entire Selected Workspace</option>
                  <option value="multiple">Multiple Selected Reports</option>
                  <option value="single">Single Report Pilot</option>
                  <option value="usage">Usage-Prioritized Cohort</option>
                </select>
              </div>
            </div>
          </div>

          <div className="sb-card">
            <div className="sb-card-header">
              <div>
                <div className="sb-section-tag">Target Connection</div>
                <h2 className="sb-card-title">Databricks Migration Workspace &amp; Unity Catalog</h2>
                {selectedTargetAccount?.config?.host && (
                  <p className="sb-page-subtitle sb-mono">{selectedTargetAccount.config.host}</p>
                )}
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <KeyRound size={14} style={{ color: 'var(--sb-text-muted)' }} />
                <select
                  className="sb-select"
                  style={{ height: 34, minWidth: 240 }}
                  value={targetAccountId}
                  onChange={(e) => {
                    const id = e.target.value;
                    setTargetAccountId(id);
                    const found = targetAccounts.find((a) => a.account_id === id);
                    if (found) {
                      if (found.config.catalog) setTargetCatalog(found.config.catalog);
                      if (found.config.schema) setTargetSchema(found.config.schema);
                      if (found.config.http_path) setTargetWarehousePath(found.config.http_path);
                      if (found.config.staging_volume) setStagingVolumePath(found.config.staging_volume);
                    }
                  }}
                >
                  <option value="">
                    {targetAccounts.length === 0 ? 'No saved Databricks account' : '— Select saved Databricks account —'}
                  </option>
                  {targetAccounts.map((a) => (
                    <option key={a.account_id} value={a.account_id}>
                      {a.name} ({a.auth_mode})
                    </option>
                  ))}
                </select>
                <button type="button" className="sb-btn-secondary" onClick={onOpenSettings}>
                  + Manage Accounts
                </button>
              </div>
            </div>

            <div className="sb-grid-2" style={{ marginBottom: 16 }}>
              <SmartResourceField
                label="Target Unity Catalog"
                pluginId="databricks"
                accountId={targetAccountId}
                resourceKind="catalogs"
                value={targetCatalog}
                onChange={(val) => setTargetCatalog(val)}
                placeholder="main"
              />
              <SmartResourceField
                label="Target Migration Schema"
                pluginId="databricks"
                accountId={targetAccountId}
                resourceKind="schemas"
                parentConfig={{ catalog: targetCatalog }}
                value={targetSchema}
                onChange={(val) => setTargetSchema(val)}
                placeholder="bi_migrated"
              />
            </div>

            <div className={executionMode === 'genie_two_wave' ? 'sb-grid-3' : 'sb-grid-2'}>
              <SmartResourceField
                label="SQL Warehouse"
                pluginId="databricks"
                accountId={targetAccountId}
                resourceKind="sql_warehouses"
                value={targetWarehousePath}
                onChange={(val) => setTargetWarehousePath(val)}
                placeholder="/sql/1.0/warehouses/..."
              />
              {executionMode === 'genie_two_wave' && (
                <SmartResourceField
                  label="UC Staging Volume (Required for /importBI)"
                  pluginId="databricks"
                  accountId={targetAccountId}
                  resourceKind="volumes"
                  parentConfig={{ catalog: targetCatalog, schema: targetSchema }}
                  value={stagingVolumePath}
                  onChange={(val) => setStagingVolumePath(val)}
                  placeholder="/Volumes/catalog/schema/staging"
                />
              )}
              <div>
                <label className="sb-label">Shared UC Date Table</label>
                <input
                  className="sb-input sb-mono"
                  value={dimDateTable}
                  onChange={(e) => setDimDateTable(e.target.value)}
                />
              </div>
            </div>

            {executionMode === 'direct_automated' && (
              <div className="sb-alert info" style={{ marginTop: 14, marginBottom: 0 }}>
                <span>
                  <strong>Direct Automated Mode:</strong> No UC Staging Volume or manual Genie Code prompt is needed — approved reports deploy directly via the Databricks Lakeview API with automatic pre-deploy rollback snapshots.
                </span>
              </div>
            )}

            <div className="sb-footer-actions">
              <button className="sb-btn-secondary" onClick={() => setStep(1)}>
                Back
              </button>
              <button className="sb-btn-primary" onClick={handleStep2SaveAndInspect} disabled={busy}>
                <Sparkles size={14} />
                {busy ? 'Discovering Workspace Assets...' : 'Inspect Workspace & Continue'}
                <ArrowRight size={15} />
              </button>
            </div>
          </div>
        </>
      )}

      {/* STEP 3: Live Workspace Assets, Clean-Data Pre-Flight & UC Table Mapping */}
      {step === 3 && (
        <>
          {!preflight ? (
            <div className="sb-card">
              <div className="sb-empty">
                <Database size={24} style={{ color: 'var(--sb-primary)' }} />
                <div className="sb-empty-title">No workspace inspected yet</div>
                <p style={{ fontSize: 12.5 }}>Complete Step 2 to connect your Fabric workspace and discover live reports.</p>
                <button className="sb-btn-primary" onClick={() => setStep(2)}>
                  Go to Step 2 — Accounts &amp; Workspaces
                </button>
              </div>
            </div>
          ) : (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 12 }}>
                <div style={{ fontSize: 12.5, color: 'var(--sb-text-secondary)' }}>
                  Workspace: <strong style={{ color: 'var(--sb-text-primary)' }}>{activeProject?.source_workspace_name}</strong> · Target:{' '}
                  <strong className="sb-mono" style={{ color: 'var(--sb-text-primary)' }}>{targetCatalog}.{targetSchema}</strong>
                </div>
                <div className="sb-seg-tabs">
                  <button className={`sb-seg-tab ${step3Tab === 'preflight' ? 'active' : ''}`} onClick={() => setStep3Tab('preflight')}>
                    Reports &amp; Readiness ({preflight.summary.total_reports})
                  </button>
                  <button className={`sb-seg-tab ${step3Tab === 'mappings' ? 'active' : ''}`} onClick={() => setStep3Tab('mappings')}>
                    UC Table Mapping ({mappings.length})
                  </button>
                </div>
              </div>

              {step3Tab === 'preflight' && (
                <>
                  <div className="sb-grid-kpi">
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Reports Found</div>
                      <div className="sb-kpi-value">{preflight.summary.total_reports}</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Ready</div>
                      <div className="sb-kpi-value" style={{ color: 'var(--sb-success-text)' }}>{preflight.summary.ready}</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Needs Gold View</div>
                      <div className="sb-kpi-value" style={{ color: 'var(--sb-danger-text)' }}>{preflight.summary.needs_gold_view}</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Needs Review</div>
                      <div className="sb-kpi-value" style={{ color: 'var(--sb-warn-text)' }}>{preflight.summary.needs_review}</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Wave 1 Models</div>
                      <div className="sb-kpi-value">{preflight.summary.shared_models}</div>
                    </div>
                  </div>

                  {activeStub && (
                    <div className="sb-card" style={{ borderColor: 'var(--sb-primary-border)' }}>
                      <div className="sb-card-header">
                        <h3 className="sb-card-title">
                          <FileCode2 size={15} style={{ marginRight: 6, verticalAlign: 'middle' }} />
                          Databricks Gold View Stub ({activeStub.table_name})
                        </h3>
                        <div style={{ display: 'flex', gap: 8 }}>
                          <button className="sb-btn-secondary" onClick={() => copyText(activeStub.sql_stub, 'stub')}>
                            <Copy size={13} /> {copiedId === 'stub' ? 'Copied' : 'Copy SQL'}
                          </button>
                          <button
                            className="sb-btn-primary"
                            onClick={() => handleOverride(activeStub.report_id, { gold_view_resolved: true })}
                          >
                            <CheckCircle2 size={14} /> Mark Gold View Created
                          </button>
                        </div>
                      </div>
                      <div className="sb-code-box">{activeStub.sql_stub}</div>
                    </div>
                  )}

                  <div className="sb-card">
                    <div className="sb-card-header">
                      <h3 className="sb-card-title">Discovered Reports ({selectedReportIds.length} selected)</h3>
                    </div>

                    {preflight.reports.length === 0 ? (
                      <div className="sb-empty">
                        No Power BI reports were found in workspace <strong>{activeProject?.source_workspace_name}</strong>.
                      </div>
                    ) : (
                      <div className="sb-table-wrap">
                        <table className="sb-table">
                          <thead>
                            <tr>
                              <th style={{ width: 44 }}>Pick</th>
                              <th>Report &amp; Semantic Model</th>
                              <th>Layout</th>
                              <th>Readiness &amp; Pre-Flight Notes</th>
                              <th style={{ width: 140 }}>Actions</th>
                            </tr>
                          </thead>
                          <tbody>
                            {preflight.reports.map((r) => {
                              const checked = selectedReportIds.includes(r.report_id);
                              const stubFinding = r.findings.find((f) => f.gold_view_sql_stub);
                              return (
                                <tr key={r.report_id} style={{ opacity: r.retired ? 0.55 : 1 }}>
                                  <td>
                                    <input
                                      type="checkbox"
                                      disabled={r.retired}
                                      checked={checked && !r.retired}
                                      onChange={(e) => {
                                        if (e.target.checked) setSelectedReportIds((prev) => [...prev, r.report_id]);
                                        else setSelectedReportIds((prev) => prev.filter((id) => id !== r.report_id));
                                      }}
                                    />
                                  </td>
                                  <td>
                                    <div style={{ fontWeight: 600 }}>{r.name}</div>
                                    <div className="sb-mono" style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                                      Model: {r.model_name}
                                    </div>
                                  </td>
                                  <td>
                                    <span className={`sb-badge ${r.layout_format === 'PBIR_LEGACY' ? 'pass' : 'review'}`}>
                                      {r.layout_format}
                                    </span>
                                  </td>
                                  <td>
                                    <span className={`sb-badge ${r.retired ? 'retired' : r.readiness}`}>
                                      {r.retired ? 'excluded' : r.readiness}
                                    </span>
                                    {r.findings.slice(0, 2).map((f, i) => (
                                      <div key={i} style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                                        {f.message}
                                      </div>
                                    ))}
                                  </td>
                                  <td>
                                    <div style={{ display: 'flex', gap: 6 }}>
                                      {stubFinding && (
                                        <button
                                          className="sb-btn-secondary"
                                          onClick={() =>
                                            setActiveStub({
                                              report_id: r.report_id,
                                              table_name: stubFinding.table_name || 'table',
                                              sql_stub: stubFinding.gold_view_sql_stub || '',
                                            })
                                          }
                                        >
                                          SQL
                                        </button>
                                      )}
                                      <button
                                        className="sb-btn-secondary"
                                        onClick={() => handleOverride(r.report_id, { retired: !r.retired })}
                                      >
                                        <Trash2 size={12} /> {r.retired ? 'Restore' : 'Exclude'}
                                      </button>
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}

                    <div className="sb-footer-actions">
                      <button className="sb-btn-secondary" onClick={() => setStep(2)}>
                        Back to Workspaces
                      </button>
                      <button className="sb-btn-primary" onClick={() => setStep(4)} disabled={selectedReportIds.length === 0}>
                        Continue to Review Plan &amp; Approval <ArrowRight size={15} />
                      </button>
                    </div>
                  </div>
                </>
              )}

              {step3Tab === 'mappings' && (
                <div className="sb-card">
                  <div className="sb-card-header">
                    <div>
                      <h3 className="sb-card-title">Power BI → Unity Catalog Table Mapping</h3>
                      <p className="sb-page-subtitle">Optional explicit mapping dictionary injected into Wave 1 &amp; Wave 2 /importBI prompts.</p>
                    </div>
                    <button
                      className="sb-btn-secondary"
                      onClick={() =>
                        setMappings((prev) => [
                          ...prev,
                          {
                            source_model_id: preflight.models[0]?.model_id || 'model',
                            pbi_table: '',
                            uc_catalog: targetCatalog,
                            uc_schema: targetSchema,
                            uc_table: '',
                            column_renames: {},
                            uc_verified: false,
                            has_uc_comments: false,
                            has_pk_fk: false,
                          },
                        ])
                      }
                    >
                      + Add Table Mapping
                    </button>
                  </div>

                  {mappings.length === 0 ? (
                    <div className="sb-empty">
                      No custom table mappings added yet. Click <strong>+ Add Table Mapping</strong> if Power BI table names differ from Unity Catalog names.
                    </div>
                  ) : (
                    <div className="sb-table-wrap">
                      <table className="sb-table">
                        <thead>
                          <tr>
                            <th>Power BI Table</th>
                            <th>UC Catalog</th>
                            <th>UC Schema</th>
                            <th>UC Table</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {mappings.map((m, idx) => (
                            <tr key={idx}>
                              <td>
                                <input
                                  className="sb-input sb-mono"
                                  style={{ height: 32 }}
                                  value={m.pbi_table}
                                  placeholder="PowerBI_Table"
                                  onChange={(e) => {
                                    const next = [...mappings];
                                    next[idx] = { ...m, pbi_table: e.target.value };
                                    setMappings(next);
                                  }}
                                />
                              </td>
                              <td>
                                <input
                                  className="sb-input sb-mono"
                                  style={{ height: 32 }}
                                  value={m.uc_catalog}
                                  onChange={(e) => {
                                    const next = [...mappings];
                                    next[idx] = { ...m, uc_catalog: e.target.value };
                                    setMappings(next);
                                  }}
                                />
                              </td>
                              <td>
                                <input
                                  className="sb-input sb-mono"
                                  style={{ height: 32 }}
                                  value={m.uc_schema}
                                  onChange={(e) => {
                                    const next = [...mappings];
                                    next[idx] = { ...m, uc_schema: e.target.value };
                                    setMappings(next);
                                  }}
                                />
                              </td>
                              <td>
                                <input
                                  className="sb-input sb-mono"
                                  style={{ height: 32 }}
                                  value={m.uc_table}
                                  placeholder="uc_gold_table"
                                  onChange={(e) => {
                                    const next = [...mappings];
                                    next[idx] = { ...m, uc_table: e.target.value };
                                    setMappings(next);
                                  }}
                                />
                              </td>
                              <td>
                                <span className={`sb-badge ${m.uc_verified ? 'pass' : 'info'}`}>
                                  {m.uc_verified ? 'Matched in UC' : 'Custom'}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  <div className="sb-footer-actions">
                    <button className="sb-btn-secondary" onClick={() => setStep3Tab('preflight')}>
                      Back to Reports
                    </button>
                    <button
                      className="sb-btn-primary"
                      onClick={async () => {
                        await handleSaveMappings();
                        setStep(4);
                      }}
                      disabled={busy}
                    >
                      Save Mappings &amp; Continue <ArrowRight size={15} />
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </>
      )}

      {/* STEP 4: Review Migration Plan & Governance Approval */}
      {step === 4 && (
        <div className="sb-card">
          <div className="sb-card-header">
            <div>
              <div className="sb-section-tag">Governance Gate</div>
              <h3 className="sb-card-title">Review Migration Plan &amp; Approval</h3>
              <p className="sb-page-subtitle" style={{ marginTop: 4 }}>
                Locking the plan creates a tamper-proof SHA-256 snapshot of your selected reports and target schema so approval matches exactly what runs.
              </p>
            </div>
            <button className="sb-btn-primary" onClick={handleFreezeManifest} disabled={busy || selectedReportIds.length === 0}>
              <ShieldCheck size={15} /> Lock Migration Plan ({selectedReportIds.length} Reports)
            </button>
          </div>

          {manifest ? (
            <>
              <div className="sb-grid-3" style={{ marginBottom: 16 }}>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Manifest</div>
                  <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span className="sb-mono" style={{ fontWeight: 700 }}>{manifest.manifest_id}</span>
                    <span className={`sb-badge ${manifest.state}`}>{manifest.state}</span>
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Two-Wave Scope</div>
                  <div style={{ marginTop: 6, fontSize: 13.5, fontWeight: 600 }}>
                    {manifest.model_ids.length} Wave 1 Models · {manifest.report_ids.length} Wave 2 Reports
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Canonical SHA-256</div>
                  <div className="sb-mono" style={{ marginTop: 6, fontSize: 11.5 }}>{manifest.sha256.slice(0, 28)}…</div>
                </div>
              </div>

              <div className="sb-code-box" style={{ marginBottom: 16 }}>
                {JSON.stringify(JSON.parse(manifest.canonical_json), null, 2)}
              </div>

              {manifest.state === 'frozen' && (
                <div className="sb-grid-2" style={{ marginBottom: 16 }}>
                  <div>
                    <label className="sb-label">Approver Email</label>
                    <input
                      className="sb-input"
                      value={approverEmail}
                      onChange={(e) => setApproverEmail(e.target.value)}
                      placeholder="approver@company.com"
                    />
                  </div>
                  <div>
                    <label className="sb-label">Approval Rationale</label>
                    <input className="sb-input" value={approvalReason} onChange={(e) => setApprovalReason(e.target.value)} />
                  </div>
                </div>
              )}

              <div className="sb-footer-actions">
                <button className="sb-btn-secondary" onClick={() => setStep(3)}>
                  Back
                </button>
                <div style={{ display: 'flex', gap: 10 }}>
                  {manifest.state === 'frozen' && (
                    <button className="sb-btn-primary" onClick={handleApproveManifest} disabled={busy}>
                      <ShieldCheck size={15} /> Approve Bound to SHA-256
                    </button>
                  )}
                  {manifest.state === 'approved' && (
                    <button className="sb-btn-primary" onClick={handleStartRun} disabled={busy}>
                      {executionMode === 'direct_automated' ? <Rocket size={15} /> : <Play size={15} />}
                      {busy
                        ? executionMode === 'direct_automated'
                          ? 'Deploying All Dashboards to Databricks...'
                          : 'Extracting & Staging Wave 1...'
                        : executionMode === 'direct_automated'
                          ? 'Execute Automated Direct Deploy to Databricks'
                          : 'Stage Wave 1 (.tmdl) for Genie /importBI'}
                      <ArrowRight size={15} />
                    </button>
                  )}
                  {manifest.state === 'consumed' && run && (
                    <button className="sb-btn-primary" onClick={() => setStep(5)}>
                      Open Active Run ({run.run_id}) <ArrowRight size={15} />
                    </button>
                  )}
                </div>
              </div>
            </>
          ) : (
            <div className="sb-empty">
              Click <strong>Lock Migration Plan</strong> above to snapshot the selected reports and target schema with a SHA-256 checksum for approval.
            </div>
          )}
        </div>
      )}

      {/* STEP 5: Two-Wave Genie /importBI Hand-off */}
      {step === 5 && (
        <>
          {!run ? (
            <div className="sb-card">
              <div className="sb-empty">Approve a manifest in Step 4 and click Stage Wave 1 to generate `/importBI` batches.</div>
            </div>
          ) : (
            run.batches.map((b) => (
              <div className="sb-card" key={b.batch_id}>
                <div className="sb-card-header">
                  <div>
                    <div className="sb-section-tag">Wave {b.wave} Batch</div>
                    <h3 className="sb-card-title">
                      {b.wave === 1 ? 'Semantic Models (.tmdl → UC Metric Views)' : 'Sanitized Reports (.pbit + PDF Visual Ref + Color Spec → AI/BI Dashboards)'}
                    </h3>
                    <div className="sb-mono" style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                      {b.volume_path}
                    </div>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <a
                      href={api.batchZipDownloadUrl(run.run_id, b.batch_id)}
                      className="sb-btn-secondary"
                      style={{ textDecoration: 'none' }}
                    >
                      <Download size={13} /> Download All (.zip)
                    </a>
                    <span className={`sb-badge ${b.state}`}>{b.state}</span>
                  </div>
                </div>

                {(() => {
                  const firstErr = (b.artifact_files as { upload_error?: string }[]).find((a) => a.upload_error)?.upload_error;
                  if (!firstErr) return null;
                  return (
                    <div className="sb-alert info" style={{ marginBottom: 14 }}>
                      <span>
                        <strong>UC Volume auto-upload skipped:</strong> {firstErr}. Use a standard Databricks PAT with <code>files</code> scope for auto-upload, or click <strong>Download All (.zip)</strong> and upload directly in Databricks Catalog Explorer / Genie Code.
                      </span>
                    </div>
                  );
                })()}

                <div style={{ marginBottom: 16 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <label className="sb-label" style={{ margin: 0 }}>
                      Genie Code /importBI Command
                    </label>
                    <button className="sb-btn-secondary" onClick={() => copyText(b.generated_prompt, b.batch_id)}>
                      <Copy size={13} /> {copiedId === b.batch_id ? 'Copied' : 'Copy Command'}
                    </button>
                  </div>
                  <div className="sb-code-box">{b.generated_prompt}</div>
                </div>

                <div className="sb-table-wrap">
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Staged Artifact</th>
                        <th>Format</th>
                        {b.wave === 2 && <th>PDF Visual Ref &amp; Theme Colors</th>}
                        <th>Size</th>
                        <th>UC Volume Upload</th>
                        <th>Download</th>
                      </tr>
                    </thead>
                    <tbody>
                      {b.artifact_files.map((f) => (
                        <tr key={f.item_id}>
                          <td className="sb-mono" style={{ fontWeight: 600 }}>{f.filename}</td>
                          <td><span className="sb-badge info">{f.format}</span></td>
                          {b.wave === 2 && (
                            <td>
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                  {f.pdf_filename ? (
                                    <>
                                      <a
                                        href={api.itemPdfDownloadUrl(run.run_id, f.item_id)}
                                        className="sb-badge pass"
                                        style={{ textDecoration: 'none' }}
                                        title={f.pdf_status || 'Download PDF visual reference'}
                                      >
                                        PDF Ready ({((f.pdf_byte_size || 0) / 1024).toFixed(0)} KB)
                                      </a>
                                      <label
                                        className="sb-btn-secondary"
                                        style={{ height: 24, padding: '0 8px', fontSize: 11, cursor: 'pointer' }}
                                      >
                                        <Upload size={11} /> Replace
                                        <input
                                          type="file"
                                          accept="application/pdf"
                                          style={{ display: 'none' }}
                                          onChange={(e) => {
                                            const file = e.target.files?.[0];
                                            if (file) handleAttachPdf(f.item_id, file);
                                            e.target.value = '';
                                          }}
                                        />
                                      </label>
                                    </>
                                  ) : (
                                    <label
                                      className="sb-btn-secondary"
                                      style={{ height: 26, padding: '0 10px', fontSize: 11.5, cursor: 'pointer' }}
                                      title={f.pdf_status || 'Attach a PDF exported from Power BI Service for exact chart & color matching'}
                                    >
                                      <Upload size={11} /> {uploadingPdfItemId === f.item_id ? 'Uploading…' : 'Attach PDF'}
                                      <input
                                        type="file"
                                        accept="application/pdf"
                                        style={{ display: 'none' }}
                                        onChange={(e) => {
                                          const file = e.target.files?.[0];
                                          if (file) handleAttachPdf(f.item_id, file);
                                          e.target.value = '';
                                        }}
                                      />
                                    </label>
                                  )}
                                </div>
                                {f.color_palette && f.color_palette.length > 0 && (
                                  <div style={{ display: 'flex', alignItems: 'center', gap: 4 }} title={`Extracted Power BI palette: ${f.color_palette.join(', ')}`}>
                                    {f.color_palette.slice(0, 7).map((hex) => (
                                      <span
                                        key={hex}
                                        style={{
                                          width: 12,
                                          height: 12,
                                          borderRadius: '50%',
                                          backgroundColor: hex,
                                          border: '1px solid rgba(15,23,42,0.18)',
                                          display: 'inline-block',
                                        }}
                                        title={hex}
                                      />
                                    ))}
                                    <span style={{ fontSize: 10.5, color: 'var(--sb-text-secondary)', marginLeft: 4 }}>
                                      {Object.values(f.visual_type_counts || {}).reduce((a, c) => a + c, 0)} charts
                                    </span>
                                  </div>
                                )}
                                {!f.pdf_filename && f.pdf_status && (
                                  <div style={{ fontSize: 10.5, color: 'var(--sb-text-secondary)', maxWidth: 260 }}>
                                    {f.pdf_status}
                                  </div>
                                )}
                              </div>
                            </td>
                          )}
                          <td>{(f.byte_size / 1024).toFixed(1)} KB</td>
                          <td>
                            <span className={`sb-badge ${f.uploaded_to_uc ? 'pass' : 'review'}`}>
                              {f.uploaded_to_uc ? 'Uploaded to UC ✓' : 'Local Staged'}
                            </span>
                          </td>
                          <td>
                            <a href={api.artifactDownloadUrl(run.run_id, f.item_id)} className="sb-btn-secondary" style={{ textDecoration: 'none' }}>
                              <Download size={13} /> Download
                            </a>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {b.state === 'awaiting_operator' && (
                  <div className="sb-footer-actions">
                    <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                      Run the command above in Databricks Genie Code, then reconcile live Databricks objects.
                    </span>
                    <button className="sb-btn-primary" onClick={() => handleCompleteBatch(b.batch_id, b.wave)} disabled={busy}>
                      <Layers size={14} />
                      {b.wave === 1 ? 'Reconcile Wave 1 & Stage Clean .pbit Wave 2' : 'Reconcile Wave 2 & Verify'}
                      <ArrowRight size={15} />
                    </button>
                  </div>
                )}
              </div>
            ))
          )}
        </>
      )}

      {/* STEP 6: BI-Truth Validation & Promotion */}
      {step === 6 && run && (
        <div className="sb-card">
          <div className="sb-card-header">
            <div>
              <div className="sb-section-tag">Reconciliation, Release &amp; Rollback</div>
              <h3 className="sb-card-title">Live Databricks Deployment, Rollback &amp; Git / DABs Promotion</h3>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                className="sb-btn-secondary"
                disabled={busy}
                onClick={() => handleRollbackRun('wave2')}
                title="Rollback Wave 2 dashboards & reopen Wave 2 batch"
              >
                <RotateCcw size={13} /> Revert to Wave 2
              </button>
              <button
                className="sb-btn-secondary"
                disabled={busy}
                onClick={() => handleRollbackRun('wave1')}
                title="Rollback Wave 2 + Wave 1 & reopen Wave 1 batch"
              >
                <RotateCcw size={13} /> Revert to Wave 1
              </button>
              <button
                className="sb-btn-secondary"
                style={{ color: 'var(--sb-danger-text)', borderColor: 'var(--sb-danger-border)' }}
                disabled={busy}
                onClick={() => handleRollbackRun('full_rollback')}
                title="Trash/restore all live Databricks objects deployed in this run"
              >
                <RotateCcw size={13} /> Full Rollback Run
              </button>
              <button className="sb-btn-primary" onClick={handlePromote} disabled={busy}>
                <GitBranch size={15} /> Export Release Bundle
              </button>
            </div>
          </div>

          {promotion && (
            <div className="sb-alert success" style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 6 }}>
              <div>
                <strong>Exported Local Release Folder:</strong> <span className="sb-mono">{promotion.release_dir}</span> ({promotion.exported_files.length} files)
              </div>
              <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                <span className="sb-mono" style={{ fontSize: 12 }}>{promotion.dabs_command}</span>
                {promotion.databricks_dashboards_url && (
                  <a
                    href={promotion.databricks_dashboards_url}
                    target="_blank"
                    rel="noreferrer"
                    className="sb-btn-secondary"
                    style={{ textDecoration: 'none', height: 28 }}
                  >
                    <ExternalLink size={12} /> Open Databricks Dashboards
                  </a>
                )}
              </div>
            </div>
          )}

          {/* Direct Deploy / Open Live Dashboards Table */}
          <div style={{ marginBottom: 18 }}>
            <div className="sb-label" style={{ marginBottom: 8 }}>
              Migrated Reports — Direct Databricks Lakeview Deploy &amp; Live Links
            </div>
            <div className="sb-table-wrap">
              <table className="sb-table">
                <thead>
                  <tr>
                    <th>Report Name</th>
                    <th>State</th>
                    <th>Databricks Dashboard</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {run.items
                    .filter((i) => i.asset_type === 'report')
                    .map((item) => {
                      const dep = deployedUrls[item.item_id];
                      const dbxHost = selectedTargetAccount?.config?.host?.replace(/^https?:\/\//, '').replace(/\/$/, '');
                      const isRealLakeviewId = (id?: string | null) => Boolean(id && /^[0-9a-f]{32}$/i.test(id));
                      const liveId = dep?.dashboard_id || (isRealLakeviewId(item.target_object_id) ? item.target_object_id! : '');
                      const liveUrl = dep?.url || (liveId && dbxHost ? `https://${dbxHost}/dashboardsv3/${liveId}` : '');
                      return (
                        <tr key={item.item_id}>
                          <td style={{ fontWeight: 600 }}>{item.display_name}</td>
                          <td><span className={`sb-badge ${item.state}`}>{item.state}</span></td>
                          <td className="sb-mono" style={{ fontSize: 11.5 }}>{liveId || 'Not yet in Databricks'}</td>
                          <td>
                            <div style={{ display: 'flex', gap: 8 }}>
                              <button
                                className="sb-btn-primary"
                                style={{ height: 30, fontSize: 12, padding: '0 12px' }}
                                disabled={deployingItemId === item.item_id}
                                onClick={() => handleDeployItem(item.item_id)}
                              >
                                <Rocket size={13} />
                                {deployingItemId === item.item_id ? 'Deploying...' : 'Deploy to Databricks'}
                              </button>
                              {liveUrl && (
                                <>
                                  <a
                                    href={liveUrl}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="sb-btn-secondary"
                                    style={{ textDecoration: 'none', height: 30 }}
                                  >
                                    <ExternalLink size={12} /> Open in Databricks
                                  </a>
                                  <button
                                    className="sb-btn-secondary"
                                    style={{ height: 30, color: 'var(--sb-danger-text)', borderColor: 'var(--sb-danger-border)' }}
                                    disabled={rollingBackItemId === item.item_id}
                                    onClick={() => handleRollbackItem(item.item_id)}
                                    title="Trash created dashboard or restore previous pre-deploy snapshot in Databricks"
                                  >
                                    <RotateCcw size={12} />
                                    {rollingBackItemId === item.item_id ? 'Rolling back...' : 'Rollback'}
                                  </button>
                                </>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            </div>
          </div>

          {snapshots.length > 0 && (
            <div style={{ marginBottom: 18 }}>
              <div className="sb-label" style={{ marginBottom: 8 }}>
                Pre-Deploy Snapshots &amp; Rollback Ledger ({snapshots.length})
              </div>
              <div className="sb-table-wrap">
                <table className="sb-table">
                  <thead>
                    <tr>
                      <th>Snapshot ID</th>
                      <th>Asset</th>
                      <th>Deploy Action</th>
                      <th>Databricks ID</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {snapshots.map((s) => (
                      <tr key={s.snapshot_id}>
                        <td className="sb-mono">{s.snapshot_id}</td>
                        <td style={{ fontWeight: 600 }}>{s.display_name}</td>
                        <td>
                          <span className="sb-badge info">
                            {s.action_taken === 'updated' ? 'Updated (Prior Snapshot Saved)' : 'Created (Trash on Rollback)'}
                          </span>
                        </td>
                        <td className="sb-mono" style={{ fontSize: 11.5 }}>{s.target_object_id}</td>
                        <td>
                          <span className={`sb-badge ${s.rolled_back ? 'review' : 'pass'}`}>
                            {s.rolled_back ? 'Rolled Back' : 'Active'}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <div className="sb-table-wrap">
            <table className="sb-table">
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Asset</th>
                  <th>Status</th>
                  <th>Evidence</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {validation.map((v) => (
                  <tr key={v.evidence_id}>
                    <td>
                      <strong className="sb-mono">{v.check_code}</strong>
                      <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>{v.check_name}</div>
                    </td>
                    <td style={{ fontWeight: 600 }}>{v.asset_name}</td>
                    <td><span className={`sb-badge ${v.status}`}>{v.status}</span></td>
                    <td>{v.summary}</td>
                    <td>
                      {v.status === 'review' && (
                        <button className="sb-btn-secondary" onClick={() => handleAcceptException(v.evidence_id)}>
                          <CheckCircle2 size={13} /> Accept
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
};

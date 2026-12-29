import React, { useEffect, useRef, useState } from 'react';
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
  RefreshCw,
  Rocket,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Terminal,
  Trash2,
  Upload,
} from 'lucide-react';
import { api, ApiError } from '../api';
import { FabricDeviceLoginButton } from './FabricDeviceLoginButton';
import { ProgramPanel } from './ProgramPanel';
import { SmartResourceField } from './SmartResourceField';
import { ValidationReportModal } from './ValidationReportModal';
import type {
  AvailabilityProgress,
  DataAvailabilityResponse,
  DiscoveredOption,
  ManifestRecord,
  MappingTypeCheck,
  MigrationProject,
  MigrationRunRecord,
  PlatformAccount,
  PreflightResponse,
  ProjectReadiness,
  LiveSyncStatus,
  ReportAvailability,
  RunProgress,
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

  // Step 2: Medallion Silver / Bronze live catalog+schema pickers
  const [medallionOpen, setMedallionOpen] = useState(false);
  const [silverLocations, setSilverLocations] = useState<string[]>([]);
  const [bronzeLocations, setBronzeLocations] = useState<string[]>([]);
  const [medallionCatalogs, setMedallionCatalogs] = useState<DiscoveredOption[]>([]);
  const [silverCat, setSilverCat] = useState('');
  const [silverSchemas, setSilverSchemas] = useState<DiscoveredOption[]>([]);
  const [silverSch, setSilverSch] = useState('');
  const [bronzeCat, setBronzeCat] = useState('');
  const [bronzeSchemas, setBronzeSchemas] = useState<DiscoveredOption[]>([]);
  const [bronzeSch, setBronzeSch] = useState('');

  // Steps 3-6
  const [step3Tab, setStep3Tab] = useState<'preflight' | 'medallion' | 'mappings'>('preflight');
  const [readinessView, setReadinessView] = useState<'report' | 'model'>('report');
  const [validationReportItem, setValidationReportItem] = useState<{ itemId: string; name: string } | null>(null);
  const [preflight, setPreflight] = useState<PreflightResponse | null>(null);
  const [selectedReportIds, setSelectedReportIds] = useState<string[]>([]);
  const [activeStub, setActiveStub] = useState<{ report_id: string; table_name: string; sql_stub: string } | null>(null);
  const [mappings, setMappings] = useState<TableMappingRule[]>([]);
  const [mappingTypeChecks, setMappingTypeChecks] = useState<Record<string, MappingTypeCheck>>({});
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
  const [readiness, setReadiness] = useState<ProjectReadiness | null>(null);
  const [checkingReadiness, setCheckingReadiness] = useState(false);
  const [runProgress, setRunProgress] = useState<RunProgress | null>(null);
  const [showTechnicalJson, setShowTechnicalJson] = useState(false);
  const [batchSize, setBatchSize] = useState<number>(50);
  const [runningParity, setRunningParity] = useState(false);
  const [reportSearch, setReportSearch] = useState('');
  const [reportFilter, setReportFilter] = useState<'all' | 'ready' | 'missing_cols' | 'missing_tables' | 'gold' | 'excluded'>('all');
  const [availability, setAvailability] = useState<DataAvailabilityResponse | null>(null);
  const [availabilityScope, setAvailabilityScope] = useState<'schema' | 'catalog'>('schema');
  const [availabilityProgress, setAvailabilityProgress] = useState<AvailabilityProgress | null>(null);
  const [checkingAvailability, setCheckingAvailability] = useState(false);
  const [inlineMapSelections, setInlineMapSelections] = useState<Record<string, string>>({});
  const [savingInlineMap, setSavingInlineMap] = useState<string | null>(null);
  const [showPdfCompare, setShowPdfCompare] = useState<string | null>(null);
  const [inspectedReportId, setInspectedReportId] = useState<string | null>(null);
  const [inspectorFilter, setInspectorFilter] = useState<'all' | 'missing'>('all');
  const [activeBatchId, setActiveBatchId] = useState<string | null>(null);
  const [pendingRollbackStage, setPendingRollbackStage] = useState<'full_rollback' | 'wave2' | 'wave1' | null>(null);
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

  const [syncWatch, setSyncWatch] = useState<{ startedAt: string; paused: boolean } | null>(null);
  const [liveSync, setLiveSync] = useState<LiveSyncStatus | null>(null);
  const [checkingSync, setCheckingSync] = useState(false);
  const [clock, setClock] = useState(() => Date.now());
  const loadingProjectRef = useRef<string | null>(null);
  const [drift, setDrift] = useState<Record<string, { status: 'current' | 'stale' | 'unknown'; detail: string }>>({});
  const [checkingDrift, setCheckingDrift] = useState(false);
  const [history, setHistory] = useState<Awaited<ReturnType<typeof api.projectHistory>> | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);

  const sourcePluginId = sourceMode === 'fabric_git' ? 'fabric_git' : 'fabric';
  const sourceAccounts = accounts.filter((a) => a.plugin_id === sourcePluginId);
  const targetAccounts = accounts.filter((a) => a.plugin_id === 'databricks');
  const selectedTargetAccount = targetAccounts.find((a) => a.account_id === targetAccountId);

  useEffect(() => {
    if (!activeProject) {
      setProjName('');
      setSourceWorkspaceId('');
      setSourceWorkspaceName('');
      setSilverLocations([]);
      setBronzeLocations([]);
      setPreflight(null);
      setAvailability(null);
      setAvailabilityProgress(null);
      setInspectedReportId(null);
      setSelectedReportIds([]);
      setActiveStub(null);
      setMappings([]);
      setManifest(null);
      setRun(null);
      setRunProgress(null);
      setValidation([]);
      setSnapshots([]);
      setPromotion(null);
      setDeployedUrls({});
      setReadiness(null);
      setError(null);
      return;
    }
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
    setSilverLocations(activeProject.silver_locations || []);
    setBronzeLocations(activeProject.bronze_locations || []);
    setAvailability(null);
    setInspectedReportId(null);
    setRun(null);
    setRunProgress(null);
    setValidation([]);
    setSnapshots([]);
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
    loadingProjectRef.current = projectId;
    const stale = () => loadingProjectRef.current !== projectId;
    try {
      const [mp, mfs, rns, savedAv] = await Promise.all([
        api.getMappings(projectId),
        api.listManifests(projectId),
        api.listRuns(projectId),
        api.getSavedAvailability(projectId).catch(() => ({ availability: null })),
      ]);
      if (stale()) return;
      setMappings(mp.mappings);
      setMappingTypeChecks(mp.type_checks || {});
      setManifest(mfs.manifests[0] || null);
      if (savedAv?.availability) {
        setAvailability(savedAv.availability);
        if (savedAv.availability.scope === 'catalog' || savedAv.availability.scope === 'schema') {
          setAvailabilityScope(savedAv.availability.scope);
        }
      } else {
        setAvailability(null);
      }
      if (rns.runs.length > 0) {
        setRun(rns.runs[0]);
        const [val, snps, prog] = await Promise.all([
          api.getValidation(rns.runs[0].run_id),
          api.listSnapshots(rns.runs[0].run_id),
          api.getRunProgress(rns.runs[0].run_id).catch(() => null),
        ]);
        if (stale()) return;
        setValidation(val.results);
        setSnapshots(snps.snapshots);
        setRunProgress(prog);
      } else {
        setRun(null);
        setValidation([]);
        setSnapshots([]);
        setRunProgress(null);
      }
      if (runPreflight) {
        const [pf, rdy] = await Promise.all([
          api.getPreflight(projectId),
          api.getProjectReadiness(projectId).catch(() => null),
        ]);
        if (stale()) return;
        setPreflight(pf);
        setReadiness(rdy);
        const blockedSaved = new Set(
          (savedAv?.availability?.reports || []).filter((r) => !r.can_proceed).map((r) => r.report_id)
        );
        setSelectedReportIds(
          pf.reports
            .filter((r) => !r.retired && r.readiness !== 'unsupported' && !blockedSaved.has(r.report_id))
            .map((r) => r.report_id)
        );
      }
    } catch {
      // Errors surfaced when user explicitly inspects workspace
    }
  }

  // Live polling while background staging or any Genie Code CLI subprocess is running
  useEffect(() => {
    if (!run) return;
    const isStaging = runProgress?.status === 'staging' || run.state === 'preflight_sanitizing' || run.state === 'queued';
    const cliActive = Object.values(runProgress?.cli_jobs || {}).some((j) => j.status === 'queued' || j.status === 'running');
    if (!isStaging && !cliActive) return;

    const timer = setInterval(async () => {
      try {
        const prog = await api.getRunProgress(run.run_id);
        setRunProgress(prog);
        setRun(prog.run);
        onRunUpdated(prog.run);
        if (prog.status === 'ready' && executionMode === 'direct_automated') {
          const [val, snps] = await Promise.all([api.getValidation(run.run_id), api.listSnapshots(run.run_id)]);
          setValidation(val.results);
          setSnapshots(snps.snapshots);
          setStep(6);
        }
      } catch {
        // Ignore transient poll errors
      }
    }, 2000);
    return () => clearInterval(timer);
  }, [run?.run_id, run?.state, runProgress?.status, JSON.stringify(Object.values(runProgress?.cli_jobs || {}).map((j) => j.status))]);

  useEffect(() => {
    if (!targetAccountId || !medallionOpen) return;
    api
      .discoverResources('databricks', { resource_kind: 'catalogs', account_id: targetAccountId })
      .then((res) => {
        setMedallionCatalogs(res.options);
        if (!silverCat && res.options[0]) setSilverCat(res.options[0].value);
        if (!bronzeCat && res.options[0]) setBronzeCat(res.options[0].value);
      })
      .catch(() => setMedallionCatalogs([]));
  }, [targetAccountId, medallionOpen]);

  useEffect(() => {
    if (!targetAccountId || !silverCat || !medallionOpen) return;
    api
      .discoverResources('databricks', { resource_kind: 'schemas', account_id: targetAccountId, config: { catalog: silverCat } })
      .then((res) => setSilverSchemas(res.options))
      .catch(() => setSilverSchemas([]));
  }, [targetAccountId, silverCat, medallionOpen]);

  useEffect(() => {
    if (!targetAccountId || !bronzeCat || !medallionOpen) return;
    api
      .discoverResources('databricks', { resource_kind: 'schemas', account_id: targetAccountId, config: { catalog: bronzeCat } })
      .then((res) => setBronzeSchemas(res.options))
      .catch(() => setBronzeSchemas([]));
  }, [targetAccountId, bronzeCat, medallionOpen]);

  async function handleCheckReadiness() {
    if (!activeProject) return;
    setCheckingReadiness(true);
    setError(null);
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
        staging_volume_path: stagingVolumePath.trim() || `/Volumes/${targetCatalog.trim()}/default/staging`,
        dim_date_table: dimDateTable.trim(),
        silver_locations: silverLocations.join(', '),
        bronze_locations: bronzeLocations.join(', '),
      });
      onProjectUpdated(updated);
      const rdy = await api.getProjectReadiness(updated.project_id);
      setReadiness(rdy);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Readiness check failed');
    } finally {
      setCheckingReadiness(false);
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
        staging_volume_path: stagingVolumePath.trim() || `/Volumes/${targetCatalog.trim()}/default/staging`,
        dim_date_table: dimDateTable.trim(),
        silver_locations: silverLocations.join(', '),
        bronze_locations: bronzeLocations.join(', '),
      });
      onProjectUpdated(updated);
      const [pf, mp, rdy] = await Promise.all([
        api.getPreflight(updated.project_id),
        api.getMappings(updated.project_id),
        api.getProjectReadiness(updated.project_id).catch(() => null),
      ]);
      setPreflight(pf);
      setMappings(mp.mappings);
      setMappingTypeChecks(mp.type_checks || {});
      setReadiness(rdy);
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

  async function handleMappingDecision(m: TableMappingRule, decision: 'approved' | 'rejected') {
    if (!activeProject) return;
    setError(null);
    try {
      const res = await api.decideMapping(activeProject.project_id, m.source_model_id, m.pbi_table, decision);
      setMappings(res.mappings);
      setMappingTypeChecks(res.type_checks || {});
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Mapping decision failed');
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
      const included = new Set(mf.report_ids);
      const excluded = (preflight?.reports || []).filter((r) => selectedReportIds.includes(r.report_id) && !included.has(r.report_id)).map((r) => r.name);
      setNotice(
        `Manifest ${mf.manifest_id} frozen with ${mf.report_ids.length} report(s) (SHA-256 ${mf.sha256.slice(0, 16)}…).` +
          (excluded.length ? ` Left out because their data is not ready: ${excluded.join(', ')}.` : '')
      );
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
      const started = await api.startRun(manifest.manifest_id, { async: true, batch_size: batchSize });
      setRun(started);
      onRunUpdated(started);
      const prog = await api.getRunProgress(started.run_id).catch(() => null);
      setRunProgress(prog);
      setNotice(
        executionMode === 'direct_automated'
          ? `Started automated parallel deployment (${started.run_id}) — live progress updating below.`
          : `Staging ${manifest.report_ids.length} report(s) in parallel (${started.run_id}) — batches unlock automatically as they upload.`
      );
      setStep(5);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to start migration run');
    } finally {
      setBusy(false);
    }
  }

  async function resolveActiveRunId(): Promise<string | null> {
    if (!activeProject) return null;
    const res = await api.listRuns(activeProject.project_id);
    const latest = res.runs[0] || null;
    setRun(latest);
    if (latest) onRunUpdated(latest);
    return latest ? latest.run_id : null;
  }

  async function withActiveRun<T>(action: (runId: string) => Promise<T>): Promise<T | null> {
    const current = run?.run_id || (await resolveActiveRunId());
    if (!current) return null;
    try {
      return await action(current);
    } catch (e: unknown) {
      if (!(e instanceof ApiError && e.code === 'RUN_NOT_FOUND')) throw e;
      const recovered = await resolveActiveRunId();
      if (!recovered || recovered === current) throw e;
      return await action(recovered);
    }
  }

  async function handleReconcileAll() {
    setError(null);
    setBusy(true);
    try {
      const updated = await withActiveRun((runId) => api.reconcileAllBatches(runId));
      if (!updated) {
        setError('No migration run exists for this project yet. Start one in Step 4.');
        return;
      }
      setRun(updated);
      onRunUpdated(updated);
      const [val, snps] = await Promise.all([api.getValidation(updated.run_id), api.listSnapshots(updated.run_id)]);
      setValidation(val.results);
      setSnapshots(snps.snapshots);
      setNotice('Verified live Databricks Metric Views & AI/BI Dashboards.');
      setStep(6);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Live verification failed');
    } finally {
      setBusy(false);
    }
  }

  async function handleRunBatchCli(batchId: string) {
    if (!run) return;
    setError(null);
    try {
      await api.runBatchGenieCli(run.run_id, batchId);
      const prog = await api.getRunProgress(run.run_id);
      setRunProgress(prog);
      setNotice(`Started local Genie Code CLI for batch ${batchId} — streaming live logs below.`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Genie Code CLI launch failed');
    }
  }

  async function handleRunAllCli() {
    if (!run) return;
    setError(null);
    try {
      const res = await api.runAllGenieCli(run.run_id);
      const prog = await api.getRunProgress(run.run_id);
      setRunProgress(prog);
      setNotice(`Launched ${res.jobs.length} parallel Genie Code CLI batch job(s).`);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Parallel Genie CLI launch failed');
    }
  }

  async function handleRunLiveParity() {
    setRunningParity(true);
    setError(null);
    try {
      const res = await withActiveRun((runId) => api.runLiveParity(runId));
      if (!res) {
        setError('No migration run exists for this project yet. Start one in Step 4.');
        return;
      }
      setValidation(res.results);
      setNotice('Live Databricks SQL vs. Power BI numeric parity checks completed.');
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Live numeric parity check failed');
    } finally {
      setRunningParity(false);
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

  useEffect(() => {
    setSyncWatch(null);
    setLiveSync(null);
    setDrift({});
  }, [run?.run_id]);

  async function handleCheckDrift() {
    if (!run) return;
    setCheckingDrift(true);
    try {
      const res = await api.sourceDrift(run.run_id);
      setDrift(res.items);
      const stale = Object.values(res.items).filter((d) => d.status === 'stale').length;
      setNotice(stale > 0 ? `STALE_SOURCE: ${stale} report(s) changed in Power BI after migration.` : 'No source drift detected.');
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Source drift check failed');
    } finally {
      setCheckingDrift(false);
    }
  }

  async function handleLoadHistory() {
    if (!activeProject) return;
    setLoadingHistory(true);
    try {
      setHistory(await api.projectHistory(activeProject.project_id, run?.run_id));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Could not read scan history');
    } finally {
      setLoadingHistory(false);
    }
  }

  function startSyncWatch() {
    setSyncWatch((current) => current || { startedAt: new Date().toISOString(), paused: false });
  }

  async function checkLiveSync() {
    if (!run || !syncWatch) return;
    setCheckingSync(true);
    try {
      const status = await api.liveSyncStatus(run.run_id, '');
      setLiveSync(status);
      if (status.total > 0 && status.synced === status.total) {
        setSyncWatch(null);
        setNotice(`All ${status.total} report(s) detected in Databricks — reconciling and opening Step 6.`);
        await handleReconcileAll();
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Live sync check failed');
    } finally {
      setCheckingSync(false);
    }
  }

  useEffect(() => {
    if (!syncWatch || syncWatch.paused || step !== 5 || !run) return;
    checkLiveSync();
    const poll = setInterval(checkLiveSync, 12000);
    return () => clearInterval(poll);
  }, [syncWatch?.startedAt, syncWatch?.paused, step, run?.run_id]);

  useEffect(() => {
    if (!syncWatch || syncWatch.paused) return;
    const tick = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [syncWatch?.startedAt, syncWatch?.paused]);

  function formatDuration(ms: number) {
    const total = Math.max(0, Math.floor(ms / 1000));
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    return minutes > 0 ? `${minutes}m ${String(seconds).padStart(2, '0')}s` : `${seconds}s`;
  }

  function copyText(text: string, id: string) {
    navigator.clipboard?.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1800);
  }

  async function handleCheckAvailability(
    checkAll: boolean = false,
    scopeOverride?: 'schema' | 'catalog',
    explicitReportIds?: string[]
  ) {
    if (!activeProject) return;
    const activeScope = scopeOverride || availabilityScope;
    setCheckingAvailability(true);
    setError(null);
    setNotice(null);
    try {
      const targetIds = explicitReportIds
        ? explicitReportIds
        : !checkAll && selectedReportIds.length > 0
        ? selectedReportIds
        : undefined;

      // Launch async background scan so large workspaces (50-70+ reports) stream live progress without timing out
      const init = (await api.checkDataAvailability(
        activeProject.project_id,
        targetIds,
        activeScope,
        true
      )) as AvailabilityProgress;
      setAvailabilityProgress(init);

      let finalRes: DataAvailabilityResponse | null = init.result || null;
      for (let attempt = 0; attempt < 240 && !finalRes; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, 900));
        const prog = await api.getAvailabilityProgress(activeProject.project_id);
        setAvailabilityProgress(prog);
        if (prog.status === 'ready' && prog.result) {
          finalRes = prog.result;
          break;
        }
        if (prog.status === 'failed') {
          throw new Error(prog.error || prog.stage || 'Availability scan failed');
        }
      }
      if (!finalRes) {
        throw new Error('Availability scan timed out.');
      }

      const res = finalRes;
      setAvailability(res);
      setAvailabilityProgress(null);
      const blockedIds = new Set(res.reports.filter((r) => !r.can_proceed).map((r) => r.report_id));
      setSelectedReportIds((prev) => prev.filter((id) => !blockedIds.has(id)));
      const firstBlocked = res.reports.find((r) => !r.can_proceed);
      const nextInspect =
        inspectedReportId && res.reports.some((r) => r.report_id === inspectedReportId)
          ? inspectedReportId
          : firstBlocked?.report_id || res.reports[0]?.report_id || null;
      if (nextInspect) {
        setActiveStub(null);
        setInspectedReportId(nextInspect);
      }
      if (res.dbx_error) {
        setError(`Databricks availability check warning: ${res.dbx_error}`);
      } else {
        const blockedCnt = res.summary.missing_columns + res.summary.missing_tables + res.summary.errors;
        const scopeLabel =
          res.scope === 'catalog'
            ? `full catalog ${res.target_catalog} (${res.schemas_scanned?.length || 0} schemas)`
            : `${res.target_catalog}.${res.target_schema}`;
        setNotice(
          `Checked ${res.summary.total_checked} report(s) against ${scopeLabel}: ` +
            `${res.summary.ready} Ready to Proceed, ${blockedCnt} Blocked.`
        );
      }
    } catch (e: unknown) {
      setAvailabilityProgress(null);
      setError(e instanceof Error ? e.message : 'Data availability check failed');
    } finally {
      setCheckingAvailability(false);
    }
  }

  function exportAvailabilityCsv() {
    if (!availability) return;
    const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`;
    const headers = [
      'Report',
      'Semantic Model',
      'Status',
      'Can Proceed',
      'Matched Schema',
      'Tables Available',
      'Tables Total',
      'Columns Available',
      'Columns Total',
      'Missing Tables',
      'Missing Columns',
    ];
    const rows = availability.reports.map((rep) => {
      const missTbls = rep.tables
        .filter((t) => t.status === 'missing')
        .map((t) => t.pbi_table)
        .join('; ');
      const missCols = rep.tables
        .filter((t) => t.status === 'partial')
        .map((t) => `${t.dbx_table || t.pbi_table}: ${t.columns.filter((c) => !c.available).map((c) => c.pbi_column).join(', ')}`)
        .join('; ');
      return [
        rep.report_name,
        rep.model_name,
        rep.status,
        rep.can_proceed ? 'YES' : 'NO',
        rep.matched_schema || availability.target_schema,
        rep.available_tables,
        rep.total_tables,
        rep.available_columns,
        rep.total_columns,
        missTbls,
        missCols,
      ]
        .map(esc)
        .join(',');
    });
    const csv = [headers.map(esc).join(','), ...rows].join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `readiness_${(activeProject?.name || 'migration').replace(/[^a-zA-Z0-9]+/g, '_').toLowerCase()}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice('Downloaded Readiness Report (.csv).');
  }

  async function handleInlineMapTable(rep: ReportAvailability, pbiTable: string) {
    if (!activeProject) return;
    const key = `${rep.report_id}::${pbiTable}`;
    const selectedTarget = inlineMapSelections[key];
    if (!selectedTarget) return;
    const [ucSch, ucTbl] = selectedTarget.includes('.')
      ? selectedTarget.split('.', 2)
      : [rep.matched_schema || targetSchema, selectedTarget];
    setSavingInlineMap(key);
    setError(null);
    try {
      const nextRule: TableMappingRule = {
        source_model_id: rep.model_id || 'model',
        pbi_table: pbiTable,
        uc_catalog: targetCatalog,
        uc_schema: ucSch,
        uc_table: ucTbl,
        column_renames: {},
        uc_verified: true,
        has_uc_comments: false,
        has_pk_fk: false,
      };
      const filtered = mappings.filter(
        (m) => !(m.source_model_id === nextRule.source_model_id && m.pbi_table.toLowerCase() === pbiTable.toLowerCase())
      );
      const saved = await api.saveMappings(activeProject.project_id, [...filtered, nextRule]);
      setMappings(saved.mappings);
      setNotice(`Mapped "${pbiTable}" → ${ucSch}.${ucTbl} — re-checking report…`);
      await handleCheckAvailability(false, undefined, [rep.report_id]);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to save inline table mapping');
    } finally {
      setSavingInlineMap(null);
    }
  }

  function formatMissingChecklist(reps: ReportAvailability[], schemaFqn: string): string {
    const lines: string[] = [`Missing Databricks Tables & Columns (${schemaFqn}):`];
    reps.forEach((rep) => {
      if (rep.can_proceed) return;
      lines.push(`\nReport: ${rep.report_name} (${rep.model_name})`);
      if (rep.error) {
        lines.push(`  - ERROR: ${rep.error}`);
        return;
      }
      rep.tables.forEach((t) => {
        if (t.status === 'missing') {
          lines.push(`  - MISSING TABLE: ${t.pbi_table} (${t.columns.map((c) => c.pbi_column).join(', ')})`);
        } else if (t.status === 'partial') {
          const miss = t.columns.filter((c) => !c.available).map((c) => c.pbi_column);
          lines.push(`  - TABLE ${t.dbx_table || t.pbi_table} MISSING COLUMNS: ${miss.join(', ')}`);
        }
      });
    });
    return lines.join('\n');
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
            Connect live Fabric &amp; Databricks accounts · Data Availability &amp; Clean-Up · Genie Code /importBI
          </p>
        </div>

        <div className="sb-stepper" aria-label="Migration Steps">
          {[1, 2, 3, 4, 5, 6].map((n, idx) => (
            <div className="sb-step-wrap" key={n}>
              <button
                type="button"
                title={STEP_LABELS[idx]}
                onClick={() => {
                  if (n > 1 && !activeProject && !projName.trim()) {
                    setError('Enter a Project Name in Step 1 first.');
                    return;
                  }
                  if (n === 6 && run?.batches.some((b) => b.state === 'awaiting_operator')) {
                    handleReconcileAll().then(() => setStep(6));
                    return;
                  }
                  setStep(n);
                }}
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

      {/* Floating Production Toast Notifications */}
      {(error || notice) && (
        <div className="sb-toast-stack" role="status" aria-live="polite">
          {error && (
            <div className="sb-toast error">
              <span>{error}</span>
              <button className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => setError(null)}>
                Dismiss
              </button>
            </div>
          )}
          {notice && (
            <div className="sb-toast success">
              <span>{notice}</span>
              <button className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => setNotice(null)}>
                ✕
              </button>
            </div>
          )}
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
              <div className="sb-mode-card-title">Genie Code /importBI</div>
              <div className="sb-mode-card-desc">
                Stages sanitized .pbit templates, shared .tmdl models, visual specs &amp; PDF snapshots to UC Volume with tailored /importBI prompts.
              </div>
            </button>

            <button
              type="button"
              className={`sb-mode-card ${executionMode === 'direct_automated' ? 'selected' : ''}`}
              onClick={() => setExecutionMode('direct_automated')}
            >
              <div className="sb-mode-card-title">Direct Automated Migration (Lakeview API)</div>
              <div className="sb-mode-card-desc">
                Fastest &amp; 100% unattended — deploys governed Unity Catalog Metric Views + Lakeview AI/BI Dashboards with filters, theme colors &amp; rollback snapshots.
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
            <span style={{ fontSize: 12, color: !projName.trim() ? 'var(--sb-warn-text)' : 'var(--sb-text-secondary)' }}>
              {!projName.trim()
                ? 'Enter a project name above to continue to configuration.'
                : 'Next: connect accounts and pick your live Source Fabric Workspace & Target Databricks Catalog/Schema.'}
            </span>
            <button
              className="sb-btn-primary"
              onClick={handleStep1Continue}
              disabled={busy || !projName.trim()}
              title={!projName.trim() ? 'Enter a project name first' : undefined}
            >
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
                  label="UC Staging Volume (Catalog-Wide · Shared)"
                  pluginId="databricks"
                  accountId={targetAccountId}
                  resourceKind="volumes"
                  parentConfig={{ catalog: targetCatalog }}
                  value={stagingVolumePath}
                  onChange={(val) => setStagingVolumePath(val)}
                  placeholder="/Volumes/catalog/default/staging"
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

            {/* Collapsible Optional Medallion Layers (Silver / Bronze) with Live Catalog/Schema Pickers */}
            <div style={{ marginTop: 14, borderRadius: 10, border: '1px solid var(--sb-border)', overflow: 'hidden' }}>
              <button
                type="button"
                onClick={() => setMedallionOpen((v) => !v)}
                style={{
                  width: '100%',
                  padding: '10px 14px',
                  background: 'var(--sb-surface-muted)',
                  border: 'none',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  cursor: 'pointer',
                  textAlign: 'left',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <strong style={{ fontSize: 12.5, color: 'var(--sb-text-primary)' }}>
                    Optional Medallion Layers (Silver / Bronze)
                  </strong>
                  <span className="sb-badge info">
                    {silverLocations.length + bronzeLocations.length} location{silverLocations.length + bronzeLocations.length === 1 ? '' : 's'} set
                  </span>
                </div>
                <span style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', fontWeight: 600 }}>
                  {medallionOpen ? '▾ Hide' : '▸ Configure'}
                </span>
              </button>

              {medallionOpen && (
                <div style={{ padding: 14, borderTop: '1px solid var(--sb-border)', background: 'var(--sb-surface)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginBottom: 10 }}>
                    Select Silver and Bronze catalogs/schemas from Unity Catalog so Step 3 classifies missing Gold tables into{' '}
                    <strong>Wave 2 (Amber · base data available)</strong> vs. <strong>Wave 3+ (Red · ETL first)</strong>.
                  </div>
                  <div className="sb-grid-2">
                    {/* Silver Layer Picker */}
                    <div style={{ padding: 10, borderRadius: 8, border: '1px solid var(--sb-border)' }}>
                      <div className="sb-label" style={{ marginBottom: 6 }}>Silver Layer Locations</div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 8, minHeight: 24 }}>
                        {silverLocations.length === 0 ? (
                          <span style={{ fontSize: 11, color: 'var(--sb-text-muted)' }}>None added</span>
                        ) : (
                          silverLocations.map((loc, idx) => (
                            <span key={loc} className="sb-badge info" style={{ gap: 6 }}>
                              <span className="sb-mono">{loc}</span>
                              <button
                                type="button"
                                onClick={() => setSilverLocations((prev) => prev.filter((_, i) => i !== idx))}
                                style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700, padding: 0 }}
                              >
                                ×
                              </button>
                            </span>
                          ))
                        )}
                      </div>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <select
                          className="sb-select"
                          style={{ height: 30, fontSize: 11.5, flex: 1 }}
                          value={silverCat}
                          onChange={(e) => {
                            setSilverCat(e.target.value);
                            setSilverSch('');
                          }}
                        >
                          <option value="">Catalog…</option>
                          {medallionCatalogs.map((c) => (
                            <option key={c.value} value={c.value}>{c.label}</option>
                          ))}
                        </select>
                        <select
                          className="sb-select"
                          style={{ height: 30, fontSize: 11.5, flex: 1 }}
                          value={silverSch}
                          onChange={(e) => setSilverSch(e.target.value)}
                          disabled={!silverCat}
                        >
                          <option value="">(Entire catalog)</option>
                          {silverSchemas.map((s) => (
                            <option key={s.value} value={s.value}>{s.label}</option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="sb-btn-secondary"
                          style={{ height: 30, fontSize: 11.5, padding: '0 10px' }}
                          disabled={!silverCat}
                          onClick={() => {
                            const loc = silverSch ? `${silverCat}.${silverSch}` : silverCat;
                            if (loc && !silverLocations.includes(loc)) setSilverLocations((prev) => [...prev, loc]);
                          }}
                        >
                          + Add
                        </button>
                      </div>
                    </div>

                    {/* Bronze Layer Picker */}
                    <div style={{ padding: 10, borderRadius: 8, border: '1px solid var(--sb-border)' }}>
                      <div className="sb-label" style={{ marginBottom: 6 }}>Bronze Layer Locations</div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 8, minHeight: 24 }}>
                        {bronzeLocations.length === 0 ? (
                          <span style={{ fontSize: 11, color: 'var(--sb-text-muted)' }}>None added</span>
                        ) : (
                          bronzeLocations.map((loc, idx) => (
                            <span key={loc} className="sb-badge info" style={{ gap: 6 }}>
                              <span className="sb-mono">{loc}</span>
                              <button
                                type="button"
                                onClick={() => setBronzeLocations((prev) => prev.filter((_, i) => i !== idx))}
                                style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700, padding: 0 }}
                              >
                                ×
                              </button>
                            </span>
                          ))
                        )}
                      </div>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <select
                          className="sb-select"
                          style={{ height: 30, fontSize: 11.5, flex: 1 }}
                          value={bronzeCat}
                          onChange={(e) => {
                            setBronzeCat(e.target.value);
                            setBronzeSch('');
                          }}
                        >
                          <option value="">Catalog…</option>
                          {medallionCatalogs.map((c) => (
                            <option key={c.value} value={c.value}>{c.label}</option>
                          ))}
                        </select>
                        <select
                          className="sb-select"
                          style={{ height: 30, fontSize: 11.5, flex: 1 }}
                          value={bronzeSch}
                          onChange={(e) => setBronzeSch(e.target.value)}
                          disabled={!bronzeCat}
                        >
                          <option value="">(Entire catalog)</option>
                          {bronzeSchemas.map((s) => (
                            <option key={s.value} value={s.value}>{s.label}</option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="sb-btn-secondary"
                          style={{ height: 30, fontSize: 11.5, padding: '0 10px' }}
                          disabled={!bronzeCat}
                          onClick={() => {
                            const loc = bronzeSch ? `${bronzeCat}.${bronzeSch}` : bronzeCat;
                            if (loc && !bronzeLocations.includes(loc)) setBronzeLocations((prev) => [...prev, loc]);
                          }}
                        >
                          + Add
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </div>

            {/* Early Pre-Flight Environment Readiness Pills */}
            <div style={{ marginTop: 16, padding: '12px 14px', borderRadius: 10, border: '1px solid var(--sb-border)', background: 'var(--sb-bg-canvas)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--sb-text-primary)' }}>
                  Environment Readiness Check (Schema, UC Volume &amp; Auto-PDF)
                </div>
                <button
                  type="button"
                  className="sb-btn-secondary"
                  style={{ height: 28, fontSize: 11.5 }}
                  onClick={handleCheckReadiness}
                  disabled={checkingReadiness || !activeProject}
                >
                  <ShieldCheck size={12} /> {checkingReadiness ? 'Checking…' : 'Check Readiness'}
                </button>
              </div>
              {readiness ? (
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 10 }}>
                  <span
                    className={`sb-badge ${readiness.fabric.auto_pdf_supported ? 'pass' : 'info'}`}
                    title={readiness.fabric.message}
                  >
                    {readiness.fabric.auto_pdf_supported
                      ? 'Auto-PDF: Fabric Capacity ✓'
                      : 'Auto-PDF: Pro Workspace (Manual Attach Ready)'}
                  </span>
                  <span
                    className={`sb-badge ${readiness.databricks.schema_ok ? 'pass' : 'review'}`}
                    title={readiness.databricks.schema_message}
                  >
                    {readiness.databricks.schema_ok
                      ? `Schema: Verified (${readiness.databricks.table_count} tables) ✓`
                      : 'Schema: Check Permissions'}
                  </span>
                  <span
                    className={`sb-badge ${readiness.databricks.volume_ok ? 'pass' : 'review'}`}
                    title={readiness.databricks.volume_message}
                  >
                    {readiness.databricks.volume_ok ? 'UC Volume Write: Ready ✓' : 'UC Volume: Needs PAT files Scope'}
                  </span>
                  <span
                    className={`sb-badge ${readiness.genie_cli.installed ? 'pass' : 'info'}`}
                    title={readiness.genie_cli.installed ? readiness.genie_cli.binary_path : readiness.genie_cli.install_command}
                  >
                    {readiness.genie_cli.installed ? 'Genie Code CLI: Detected ✓' : 'Genie Code: Browser Copy Mode'}
                  </span>
                  {(readiness.medallion || []).map((layer) => (
                    <span
                      key={`${layer.layer}:${layer.location}`}
                      className={`sb-badge ${layer.ok ? 'pass' : 'review'}`}
                      title={layer.message}
                    >
                      {layer.layer.charAt(0).toUpperCase() + layer.layer.slice(1)}: {layer.ok ? `${layer.location} ✓` : layer.location || 'not set'}
                    </span>
                  ))}
                  {readiness.genie_powerbi_connector?.applicable && (
                    <span className="sb-badge info" title={readiness.genie_powerbi_connector.message}>
                      Power BI Connector: Confirm in Genie Code
                    </span>
                  )}
                </div>
              ) : (
                <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 6 }}>
                  Click <strong>Check Readiness</strong> (or continue) to verify Databricks schema permissions, UC Volume write access, and Fabric PDF capacity upfront.
                </div>
              )}
            </div>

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
              <div className="sb-scanner-bar">
                <div className="sb-ctrl-group" style={{ flexBasis: '100%' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: 13.5 }}>Data Availability Scanner</strong>
                    <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                      Workspace: <strong style={{ color: 'var(--sb-text-primary)' }}>{activeProject?.source_workspace_name}</strong> · Target:{' '}
                      <strong className="sb-mono" style={{ color: 'var(--sb-text-primary)' }}>{targetCatalog}.{targetSchema}</strong> ·{' '}
                      <span className="sb-badge info">
                        {preflight.summary.total_reports} Reports → {new Set(preflight.reports.map((r) => r.model_id || r.model_name)).size} Unique Semantic Models
                      </span>
                    </span>
                  </div>
                </div>
                <div className="sb-ctrl-group">
                  <span className="sb-micro-label">1. Scan scope in Databricks</span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <div className="sb-seg-tabs">
                      <button
                        type="button"
                        className={`sb-seg-tab ${availabilityScope === 'schema' ? 'active' : ''}`}
                        onClick={() => setAvailabilityScope('schema')}
                        style={{ padding: '4px 10px', fontSize: 11.5 }}
                      >
                        Target Schema Only
                      </button>
                      <button
                        type="button"
                        className={`sb-seg-tab ${availabilityScope === 'catalog' ? 'active' : ''}`}
                        onClick={() => setAvailabilityScope('catalog')}
                        style={{ padding: '4px 10px', fontSize: 11.5 }}
                      >
                        Entire Catalog
                      </button>
                    </div>
                    <span className="sb-helper">
                      {availabilityScope === 'schema' ? (
                        <>
                          Checks only <span className="sb-mono">{targetCatalog}.{targetSchema}</span>
                        </>
                      ) : (
                        <>
                          Scans{' '}
                          {availability?.scope === 'catalog' && availability.schemas_scanned?.length
                            ? `all ${availability.schemas_scanned.length} schemas`
                            : 'every schema'}{' '}
                          across catalog <span className="sb-mono">{targetCatalog}</span>
                        </>
                      )}
                    </span>
                  </div>
                </div>
                <div className="sb-ctrl-group">
                  <span className="sb-micro-label">2. Run data availability check</span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="sb-btn-primary"
                      style={{ height: 32, fontSize: 12 }}
                      onClick={() => handleCheckAvailability(false)}
                      disabled={checkingAvailability || selectedReportIds.length === 0}
                    >
                      <Database size={13} />
                      {checkingAvailability ? 'Scanning Tables & Columns…' : `Scan ${selectedReportIds.length} Selected Report${selectedReportIds.length === 1 ? '' : 's'}`}
                    </button>
                    <button
                      type="button"
                      className="sb-btn-secondary"
                      style={{ height: 32, fontSize: 12 }}
                      onClick={() => handleCheckAvailability(true)}
                      disabled={checkingAvailability}
                    >
                      Scan All {preflight.summary.total_reports} Reports
                    </button>
                  </div>
                </div>
                <div className="sb-ctrl-group">
                  <span className="sb-micro-label">3. Export &amp; handoff</span>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="sb-btn-secondary"
                      style={{ height: 32, fontSize: 12 }}
                      onClick={exportAvailabilityCsv}
                      disabled={!availability}
                    >
                      <Download size={13} /> Export Readiness CSV
                    </button>
                    <button
                      type="button"
                      className="sb-btn-secondary"
                      style={{ height: 32, fontSize: 12 }}
                      disabled={!availability || availability.summary.missing_columns + availability.summary.missing_tables === 0}
                      onClick={() => {
                        if (!availability) return;
                        const txt = formatMissingChecklist(
                          availability.reports,
                          `${availability.target_catalog}.${availability.target_schema}`
                        );
                        copyText(txt, 'all_gaps');
                        setNotice('Copied missing tables & columns checklist for all blocked reports.');
                      }}
                    >
                      <Copy size={13} /> {copiedId === 'all_gaps' ? 'Copied Gaps ✓' : 'Copy Missing Gaps'}
                    </button>
                    <button type="button" className="sb-btn-secondary" style={{ height: 32, fontSize: 12 }} onClick={handleLoadHistory} disabled={loadingHistory}>
                      {loadingHistory ? 'Reading History…' : 'Scan History'}
                    </button>
                  </div>
                </div>
              </div>

              {history && (
                <div className="sb-card" style={{ padding: '12px 16px', marginBottom: 16 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <strong style={{ fontSize: 13 }}>
                      Scan history {history.target ? <span className="sb-mono sb-helper">({history.target}, Delta)</span> : null}
                    </strong>
                    <button type="button" className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => setHistory(null)}>
                      Close
                    </button>
                  </div>
                  {history.error && <div className="sb-helper" style={{ color: 'var(--sb-warn-text)', marginBottom: 6 }}>{history.error}</div>}
                  {run && (
                    <div className="sb-helper" style={{ marginBottom: 6 }}>
                      Run <span className="sb-mono">{run.run_id}</span>: {history.validation.length} validation record
                      {history.validation.length === 1 ? '' : 's'} in Delta
                      {history.validation.length > 0
                        ? ` (${history.validation.filter((v) => v.status === 'pass').length} pass, ${history.validation.filter((v) => v.status === 'fail').length} fail)`
                        : ''}
                      .
                    </div>
                  )}
                  {history.scans.length === 0 ? (
                    <div className="sb-helper">No scans recorded yet.</div>
                  ) : (
                    <div className="sb-table-wrap">
                      <table className="sb-table">
                        <thead>
                          <tr>
                            <th>Scanned At</th>
                            <th>Kind</th>
                            <th>Scope</th>
                            <th>Checked</th>
                            <th>Ready</th>
                            <th>Missing Cols</th>
                            <th>Missing Tables</th>
                          </tr>
                        </thead>
                        <tbody>
                          {history.scans.map((h) => (
                            <tr key={`${h.scanned_at}-${h.run_kind}`}>
                              <td className="sb-mono" style={{ fontSize: 11.5 }}>{new Date(h.scanned_at).toLocaleString()}</td>
                              <td>{h.run_kind.replace(/_/g, ' ')}</td>
                              <td>{h.scope}</td>
                              <td>{h.summary.total_checked ?? '—'}</td>
                              <td>{h.summary.ready ?? '—'}</td>
                              <td>{h.summary.missing_columns ?? '—'}</td>
                              <td>{h.summary.missing_tables ?? '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}

                  {checkingAvailability && availabilityProgress && (
                    <div className="sb-card" style={{ padding: '12px 16px', marginBottom: 14, borderColor: 'var(--sb-primary-border)' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 6 }}>
                        <strong style={{ color: 'var(--sb-text-primary)' }}>{availabilityProgress.stage}</strong>
                        <span className="sb-mono" style={{ color: 'var(--sb-primary)', fontWeight: 700 }}>
                          {availabilityProgress.percent}%
                        </span>
                      </div>
                      <div className="sb-progress-track">
                        <div className="sb-progress-fill" style={{ width: `${Math.max(6, availabilityProgress.percent)}%` }} />
                      </div>
                    </div>
                  )}
                  {availability ? (
                    <div className="sb-grid-kpi" style={{ gridTemplateColumns: 'repeat(4, minmax(0, 1fr))' }}>
                      <div className="sb-kpi">
                        <div className="sb-kpi-label">Reports Checked</div>
                        <div className="sb-kpi-value">{availability.summary.total_checked}</div>
                        <div className="sb-kpi-sub">
                          {availability.schema_table_count} tables · {availability.schemas_scanned?.length || (availability.scope === 'schema' ? 1 : 0)}{' '}
                          {(availability.schemas_scanned?.length || 1) === 1 ? 'schema' : 'schemas'} scanned
                        </div>
                      </div>
                      <div className="sb-kpi">
                        <div className="sb-kpi-label">Ready to Proceed</div>
                        <div className="sb-kpi-value" style={{ color: 'var(--sb-success-text)' }}>{availability.summary.ready}</div>
                      </div>
                      <div className="sb-kpi">
                        <div className="sb-kpi-label">Blocked · Missing Cols</div>
                        <div className="sb-kpi-value" style={{ color: 'var(--sb-warn-text)' }}>{availability.summary.missing_columns}</div>
                      </div>
                      <div className="sb-kpi">
                        <div className="sb-kpi-label">Blocked · Missing Tables</div>
                        <div className="sb-kpi-value" style={{ color: 'var(--sb-danger-text)' }}>{availability.summary.missing_tables}</div>
                      </div>
                    </div>
                  ) : (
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
                        <div className="sb-kpi-label">Semantic Models</div>
                        <div className="sb-kpi-value">{preflight.summary.shared_models}</div>
                      </div>
                    </div>
                  )}

              <div className="sb-tabs-row">
                <div className="sb-seg-tabs">
                  <button className={`sb-seg-tab ${step3Tab === 'preflight' ? 'active' : ''}`} onClick={() => setStep3Tab('preflight')}>
                    Reports &amp; Availability ({preflight.summary.total_reports})
                  </button>
                  <button className={`sb-seg-tab ${step3Tab === 'medallion' ? 'active' : ''}`} onClick={() => setStep3Tab('medallion')}>
                    Medallion &amp; Waves
                    {((availability?.summary?.amber ?? 0) > 0 || (availability?.summary?.red ?? 0) > 0)
                      ? ` (${availability?.summary?.amber ?? 0} Amber · ${availability?.summary?.red ?? 0} Red)`
                      : ''}
                  </button>
                  <button className={`sb-seg-tab ${step3Tab === 'mappings' ? 'active' : ''}`} onClick={() => setStep3Tab('mappings')}>
                    UC Table Mapping ({mappings.length})
                  </button>
                </div>
                {step3Tab === 'preflight' && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span className="sb-helper">View as:</span>
                    <div className="sb-seg-tabs">
                      <button
                        type="button"
                        className={`sb-seg-tab ${readinessView === 'report' ? 'active' : ''}`}
                        onClick={() => setReadinessView('report')}
                        style={{ padding: '4px 10px', fontSize: 11.5 }}
                      >
                        By Report ({preflight.summary.total_reports})
                      </button>
                      <button
                        type="button"
                        className={`sb-seg-tab ${readinessView === 'model' ? 'active' : ''}`}
                        onClick={() => setReadinessView('model')}
                        style={{ padding: '4px 10px', fontSize: 11.5 }}
                      >
                        By Semantic Model ({new Set(preflight.reports.map((r) => r.model_id || r.model_name)).size})
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {step3Tab === 'medallion' && activeProject && (
                <ProgramPanel
                  project={activeProject}
                  refreshKey={`${availability?.checked_at ?? ''}:${run?.run_id ?? ''}:${validation.length}`}
                  onProjectUpdated={onProjectUpdated}
                  onEditLayers={() => {
                    setMedallionOpen(true);
                    setStep(2);
                  }}
                  onReadinessChanged={() => {
                    api
                      .getSavedAvailability(activeProject.project_id)
                      .then((saved) => saved?.availability && setAvailability(saved.availability))
                      .catch(() => undefined);
                    api.getPreflight(activeProject.project_id).then(setPreflight).catch(() => undefined);
                  }}
                />
              )}

              {step3Tab === 'preflight' && (
                <>
                  {availability &&
                    (() => {
                      const impact = availability.remediation_impact || [];
                      const mismatches = availability.reports.reduce((n, r) => n + (r.type_mismatches?.length || 0), 0);
                      if (impact.length === 0 && mismatches === 0) return null;
                      const top = impact[0];
                      const what = top ? (top.kind === 'column' ? `missing column ${top.gap}` : `missing table ${top.gap}`) : '';
                      return (
                        <div className="sb-alert warn" style={{ marginBottom: 14, flexWrap: 'wrap' }}>
                          <span>
                            {top ? (
                              <>
                                <strong>Top remediation impact:</strong>{' '}
                                {top.unlocks > 0 ? (
                                  <>
                                    Fixing <span className="sb-mono">{what}</span> unlocks <strong>{top.unlocks}</strong> blocked report
                                    {top.unlocks === 1 ? '' : 's'}
                                    {top.models.length > 0 ? ` sharing ${top.models.join(', ')}` : ''}.
                                  </>
                                ) : (
                                  <>
                                    <span className="sb-mono">{what}</span> blocks <strong>{top.affects}</strong> report{top.affects === 1 ? '' : 's'}
                                    {top.models.length > 0 ? ` sharing ${top.models.join(', ')}` : ''}; each also has other gaps.
                                  </>
                                )}
                              </>
                            ) : (
                              <strong>Column type checks</strong>
                            )}
                          </span>
                          {mismatches > 0 && (
                            <span className="sb-badge review">
                              {mismatches} Type Mismatch{mismatches === 1 ? '' : 'es'} Flagged
                            </span>
                          )}
                        </div>
                      );
                    })()}
                  {readinessView === 'model' && (
                    <div className="sb-table-wrap" style={{ marginBottom: 14 }}>
                      <table className="sb-table">
                        <thead>
                          <tr>
                            <th>Semantic Model</th>
                            <th>Reports</th>
                            <th>Readiness</th>
                            <th>Missing Tables</th>
                            <th>Missing Columns</th>
                          </tr>
                        </thead>
                        <tbody>
                          {(availability?.semantic_models && availability.semantic_models.length > 0
                            ? availability.semantic_models
                            : Object.values(
                                preflight.reports.reduce<Record<string, { model_id: string; model_name: string; reports: { report_id: string; report_name: string }[] }>>(
                                  (acc, r) => {
                                    const key = r.model_id || r.model_name;
                                    acc[key] = acc[key] || { model_id: key, model_name: r.model_name || key, reports: [] };
                                    acc[key].reports.push({ report_id: r.report_id, report_name: r.name });
                                    return acc;
                                  },
                                  {}
                                )
                              ).map((m) => ({ ...m, report_count: m.reports.length, status: null, missing_tables: [], missing_columns: [] }))
                          ).map((m) => (
                            <tr key={m.model_id}>
                              <td>
                                <strong>{m.model_name}</strong>
                                <div className="sb-helper">{m.reports.map((r) => r.report_name).join(', ')}</div>
                              </td>
                              <td>
                                {m.report_count} report{m.report_count === 1 ? '' : 's'}
                              </td>
                              <td>
                                {m.status === 'ready' ? (
                                  <span className="sb-badge pass">Ready</span>
                                ) : m.status === 'missing_columns' ? (
                                  <span className="sb-badge review">Missing Columns</span>
                                ) : m.status === 'missing_tables' ? (
                                  <span className="sb-badge fail">Missing Tables</span>
                                ) : m.status === 'error' ? (
                                  <span className="sb-badge fail">Scan Error</span>
                                ) : (
                                  <span className="sb-badge info">Not scanned</span>
                                )}
                              </td>
                              <td className="sb-mono" style={{ fontSize: 11.5 }}>{m.missing_tables.join(', ') || '—'}</td>
                              <td className="sb-mono" style={{ fontSize: 11.5 }}>{m.missing_columns.join(', ') || '—'}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {readinessView === 'report' && (() => {
                    const availByReportId: Record<string, ReportAvailability> = {};
                    if (availability) {
                      for (const ar of availability.reports) availByReportId[ar.report_id] = ar;
                    }
                    const inspectedAvail = inspectedReportId ? availByReportId[inspectedReportId] || null : null;

                    const filteredReports = preflight.reports.filter((r) => {
                      const av = availByReportId[r.report_id];
                      if (reportFilter === 'ready') {
                        if (r.retired) return false;
                        if (av ? !av.can_proceed : r.readiness !== 'ready') return false;
                      }
                      if (reportFilter === 'missing_cols' && av?.status !== 'missing_columns') return false;
                      if (reportFilter === 'missing_tables' && av?.status !== 'missing_tables') return false;
                      if (reportFilter === 'gold' && (r.retired || r.readiness !== 'needs_gold_view')) return false;
                      if (reportFilter === 'excluded' && !r.retired) return false;
                      const q = reportSearch.trim().toLowerCase();
                      if (!q) return true;
                      return r.name.toLowerCase().includes(q) || (r.model_name || '').toLowerCase().includes(q);
                    });

                    const isBlockedByAvail = (rid: string) => {
                      const av = availByReportId[rid];
                      return Boolean(av && !av.can_proceed);
                    };

                    const selectableVisible = filteredReports.filter(
                      (r) => !r.retired && r.readiness !== 'unsupported' && !isBlockedByAvail(r.report_id)
                    );
                    const allVisibleChecked =
                      selectableVisible.length > 0 && selectableVisible.every((r) => selectedReportIds.includes(r.report_id));
                    const blockedCount = availability
                      ? availability.reports.filter((r) => !r.can_proceed).length
                      : 0;

                    return (
                      <div className={activeStub || inspectedAvail ? 'sb-split-triage' : ''}>
                        <div className="sb-card" style={{ marginBottom: 0 }}>
                          <div className="sb-filter-bar">
                            <div style={{ position: 'relative', flex: '1 1 220px', maxWidth: 320 }}>
                              <Search size={14} style={{ position: 'absolute', left: 10, top: 10, color: 'var(--sb-text-muted)' }} />
                              <input
                                className="sb-input"
                                style={{ height: 34, paddingLeft: 32 }}
                                placeholder="Search reports or semantic models…"
                                value={reportSearch}
                                onChange={(e) => setReportSearch(e.target.value)}
                              />
                            </div>
                            <div className="sb-filter-pills">
                              <button
                                type="button"
                                className={`sb-filter-pill ${reportFilter === 'all' ? 'active' : ''}`}
                                onClick={() => setReportFilter('all')}
                              >
                                All ({preflight.summary.total_reports})
                              </button>
                              <button
                                type="button"
                                className={`sb-filter-pill ${reportFilter === 'ready' ? 'active' : ''}`}
                                onClick={() => setReportFilter('ready')}
                              >
                                Ready ({availability ? availability.summary.ready : preflight.summary.ready})
                              </button>
                              {availability && (
                                <>
                                  <button
                                    type="button"
                                    className={`sb-filter-pill ${reportFilter === 'missing_cols' ? 'active' : ''}`}
                                    onClick={() => setReportFilter('missing_cols')}
                                  >
                                    Missing Cols ({availability.summary.missing_columns})
                                  </button>
                                  <button
                                    type="button"
                                    className={`sb-filter-pill ${reportFilter === 'missing_tables' ? 'active' : ''}`}
                                    onClick={() => setReportFilter('missing_tables')}
                                  >
                                    Missing Tables ({availability.summary.missing_tables})
                                  </button>
                                </>
                              )}
                              {preflight.summary.needs_gold_view > 0 && (
                                <button
                                  type="button"
                                  className={`sb-filter-pill ${reportFilter === 'gold' ? 'active' : ''}`}
                                  onClick={() => setReportFilter('gold')}
                                >
                                  Needs Gold View ({preflight.summary.needs_gold_view})
                                </button>
                              )}
                              <button
                                type="button"
                                className={`sb-filter-pill ${reportFilter === 'excluded' ? 'active' : ''}`}
                                onClick={() => setReportFilter('excluded')}
                              >
                                Excluded ({preflight.summary.retired_or_unused})
                              </button>
                            </div>
                          </div>

                          {filteredReports.length === 0 ? (
                            <div className="sb-empty">
                              No reports match the current search or filter.
                            </div>
                          ) : (
                            <div className="sb-table-wrap">
                              <table className="sb-table">
                                <thead>
                                  <tr>
                                    <th style={{ width: 38 }}>
                                      <input
                                        type="checkbox"
                                        checked={allVisibleChecked}
                                        onChange={(e) => {
                                          if (e.target.checked) {
                                            setSelectedReportIds((prev) =>
                                              Array.from(new Set([...prev, ...selectableVisible.map((r) => r.report_id)]))
                                            );
                                          } else {
                                            const visSet = new Set(selectableVisible.map((r) => r.report_id));
                                            setSelectedReportIds((prev) => prev.filter((id) => !visSet.has(id)));
                                          }
                                        }}
                                        title="Select or deselect all visible ready reports"
                                      />
                                    </th>
                                    <th>Report &amp; Semantic Model</th>
                                    {availability ? (
                                      <>
                                        <th style={{ width: 92 }}>Tables</th>
                                        <th style={{ width: 92 }}>Columns</th>
                                        <th>Availability</th>
                                      </>
                                    ) : (
                                      <>
                                        <th>Layout</th>
                                        <th>Readiness &amp; Notes</th>
                                      </>
                                    )}
                                    <th style={{ width: 155 }}>Actions</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {filteredReports.map((r) => {
                                    const av = availByReportId[r.report_id];
                                    const blocked = Boolean(av && !av.can_proceed);
                                    const checked = selectedReportIds.includes(r.report_id) && !blocked && !r.retired;
                                    const stubFinding = r.findings.find((f) => f.gold_view_sql_stub);
                                    const isInspecting = inspectedReportId === r.report_id;
                                    const tblPct = av && av.total_tables > 0 ? Math.round((av.available_tables / av.total_tables) * 100) : 0;
                                    const colPct = av && av.total_columns > 0 ? Math.round((av.available_columns / av.total_columns) * 100) : 0;

                                    return (
                                      <tr
                                        key={r.report_id}
                                        style={{
                                          opacity: r.retired ? 0.55 : 1,
                                          background: isInspecting ? 'var(--sb-primary-soft)' : undefined,
                                          cursor: av ? 'pointer' : undefined,
                                        }}
                                        onClick={() => {
                                          if (av) {
                                            setActiveStub(null);
                                            setInspectedReportId(r.report_id);
                                          }
                                        }}
                                      >
                                        <td onClick={(e) => e.stopPropagation()}>
                                          <input
                                            type="checkbox"
                                            disabled={r.retired || blocked}
                                            title={blocked ? 'Blocked — fix missing tables/columns in Databricks first' : undefined}
                                            checked={checked}
                                            onChange={(e) => {
                                              if (e.target.checked) setSelectedReportIds((prev) => [...prev, r.report_id]);
                                              else setSelectedReportIds((prev) => prev.filter((id) => id !== r.report_id));
                                            }}
                                          />
                                        </td>
                                        <td>
                                          <div style={{ fontWeight: 600, textDecoration: r.retired ? 'line-through' : 'none' }}>{r.name}</div>
                                          <div className="sb-mono" style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                                            Model: {r.model_name}
                                          </div>
                                        </td>
                                        {availability ? (
                                          <>
                                            <td className="sb-mono" style={{ fontSize: 12 }}>
                                              {av && av.status !== 'error' ? (
                                                <>
                                                  <div style={{ fontWeight: 600, color: av.missing_tables === 0 ? 'var(--sb-success-text)' : 'var(--sb-danger-text)' }}>
                                                    {av.available_tables} / {av.total_tables}
                                                  </div>
                                                  <div className="sb-avail-bar">
                                                    <div
                                                      className={`sb-avail-bar-fill ${av.missing_tables === 0 ? 'ok' : 'err'}`}
                                                      style={{ width: `${tblPct}%` }}
                                                    />
                                                  </div>
                                                </>
                                              ) : (
                                                <span style={{ color: 'var(--sb-text-muted)' }}>—</span>
                                              )}
                                            </td>
                                            <td className="sb-mono" style={{ fontSize: 12 }}>
                                              {av && av.status !== 'error' ? (
                                                <>
                                                  <div
                                                    style={{
                                                      fontWeight: 600,
                                                      color:
                                                        av.missing_columns === 0
                                                          ? 'var(--sb-success-text)'
                                                          : av.missing_tables > 0
                                                          ? 'var(--sb-danger-text)'
                                                          : 'var(--sb-warn-text)',
                                                    }}
                                                  >
                                                    {av.available_columns} / {av.total_columns}
                                                  </div>
                                                  <div className="sb-avail-bar">
                                                    <div
                                                      className={`sb-avail-bar-fill ${
                                                        av.missing_columns === 0 ? 'ok' : av.missing_tables > 0 ? 'err' : 'warn'
                                                      }`}
                                                      style={{ width: `${colPct}%` }}
                                                    />
                                                  </div>
                                                </>
                                              ) : (
                                                <span style={{ color: 'var(--sb-text-muted)' }}>—</span>
                                              )}
                                            </td>
                                            <td>
                                              {!av ? (
                                                <span className="sb-badge info">Not checked</span>
                                              ) : av.status === 'ready' ? (
                                                <span className="sb-badge pass">✓ Ready to Proceed</span>
                                              ) : av.status === 'missing_columns' ? (
                                                <span className="sb-badge review">
                                                  ⚠ Blocked · {av.missing_columns} col{av.missing_columns === 1 ? '' : 's'} missing
                                                </span>
                                              ) : av.status === 'missing_tables' ? (
                                                <span className="sb-badge fail">
                                                  ✕ Blocked · {av.missing_tables} table{av.missing_tables === 1 ? '' : 's'} missing
                                                </span>
                                              ) : (
                                                <span className="sb-badge fail" title={av.error || ''}>
                                                  ✕ Check Error
                                                </span>
                                              )}
                                              {av?.verdict && av.verdict !== 'green' && (
                                                <span
                                                  className={`sb-badge ${av.verdict === 'red' ? 'fail' : av.verdict === 'amber' ? 'review' : 'info'}`}
                                                  style={{ marginLeft: 6 }}
                                                >
                                                  {av.verdict === 'red'
                                                    ? 'Red · ETL first'
                                                    : av.verdict === 'amber'
                                                    ? 'Amber · Agent Migrator IQ'
                                                    : 'Not classified'}
                                                </span>
                                              )}
                                              {av?.data_quality && av.data_quality.tables_checked > 0 && (
                                                <span
                                                  className={`sb-badge ${av.data_quality.empty > 0 ? 'fail' : av.data_quality.unknown > 0 ? 'info' : 'pass'}`}
                                                  title={
                                                    av.data_quality.unknown > 0
                                                      ? 'Row counts could not be read for some tables (for example the SQL warehouse is stopped).'
                                                      : ''
                                                  }
                                                >
                                                  {av.data_quality.unknown === av.data_quality.tables_checked
                                                    ? 'Row counts not readable'
                                                    : `${av.data_quality.populated}/${av.data_quality.tables_checked - av.data_quality.unknown} tables populated${av.data_quality.unknown > 0 ? ` · ${av.data_quality.unknown} not readable` : ''}`}
                                                  {av.data_quality.empty > 0 ? ` · ${av.data_quality.empty} empty` : ''}
                                                </span>
                                              )}
                                              {(av?.data_quality?.stale ?? 0) > 0 && (
                                                <span
                                                  className="sb-badge review"
                                                  title={`Tables not modified in the last ${av?.data_quality?.max_age_days} days`}
                                                >
                                                  ⏱ {av?.data_quality?.stale} stale (&gt;{av?.data_quality?.max_age_days}d)
                                                </span>
                                              )}
                                              {av?.type_mismatches && av.type_mismatches.length > 0 && (
                                                <span
                                                  className="sb-badge review"
                                                  title={av.type_mismatches
                                                    .map((m) => `${m.table}.${m.column}: Power BI ${m.pbi_type} vs Databricks ${m.databricks_type} — ${m.reason}`)
                                                    .join('\n')}
                                                >
                                                  ⚠ {av.type_mismatches.length} type mismatch{av.type_mismatches.length === 1 ? '' : 'es'}
                                                </span>
                                              )}
                                              {av?.migration_flags && av.migration_flags.length > 0 && (
                                                <span
                                                  className="sb-badge review"
                                                  style={{ marginLeft: 6 }}
                                                  title={av.migration_flags.map((flag) => flag.message).join('\n')}
                                                >
                                                  ⚠ {av.migration_flags.length} migration flag{av.migration_flags.length === 1 ? '' : 's'}
                                                </span>
                                              )}
                                            </td>
                                          </>
                                        ) : (
                                          <>
                                            <td>
                                              <span className={`sb-badge ${r.layout_format === 'PBIR_LEGACY' ? 'pass' : 'review'}`}>
                                                {r.layout_format}
                                              </span>
                                            </td>
                                            <td>
                                              <span className={`sb-badge ${r.retired ? 'retired' : r.readiness}`}>
                                                {r.retired ? 'excluded' : r.readiness}
                                              </span>
                                              {r.findings.slice(0, 1).map((f, i) => (
                                                <div key={i} style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                                                  {f.message}
                                                </div>
                                              ))}
                                            </td>
                                          </>
                                        )}
                                        <td onClick={(e) => e.stopPropagation()}>
                                          <div style={{ display: 'flex', gap: 6 }}>
                                            {av && (
                                              <button
                                                type="button"
                                                className={isInspecting ? 'sb-btn-primary' : 'sb-btn-secondary'}
                                                style={{ height: 28, fontSize: 11.5, padding: '0 10px' }}
                                                onClick={() => {
                                                  setActiveStub(null);
                                                  setInspectedReportId(r.report_id);
                                                }}
                                              >
                                                {isInspecting ? 'Viewing' : 'Inspect'}
                                              </button>
                                            )}
                                            {stubFinding && (
                                              <button
                                                type="button"
                                                className="sb-btn-secondary"
                                                style={{ height: 28, fontSize: 11.5, padding: '0 8px' }}
                                                onClick={() => {
                                                  setInspectedReportId(null);
                                                  setActiveStub({
                                                    report_id: r.report_id,
                                                    table_name: stubFinding.table_name || 'table',
                                                    sql_stub: stubFinding.gold_view_sql_stub || '',
                                                  });
                                                }}
                                              >
                                                SQL
                                              </button>
                                            )}
                                            <button
                                              type="button"
                                              className="sb-btn-secondary"
                                              style={{ height: 28, fontSize: 11.5, padding: '0 8px' }}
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
                        </div>

                        {/* Right Side-Panel: Live Table & Column Availability Inspector */}
                        {inspectedAvail && !activeStub && (
                          <div className="sb-card" style={{ borderColor: 'var(--sb-primary-border)', marginBottom: 0 }}>
                            <div className="sb-card-header" style={{ marginBottom: 10 }}>
                              <div style={{ minWidth: 0 }}>
                                <div style={{ fontSize: 11, color: 'var(--sb-text-muted)' }}>Table &amp; Column Availability</div>
                                <h3 className="sb-card-title" style={{ fontSize: 14, marginTop: 2 }}>{inspectedAvail.report_name}</h3>
                              </div>
                              <button
                                type="button"
                                className="sb-btn-secondary"
                                style={{ height: 26, fontSize: 11 }}
                                onClick={() => setInspectedReportId(null)}
                              >
                                Close
                              </button>
                            </div>

                            {inspectedAvail.migration_flags && inspectedAvail.migration_flags.length > 0 && (
                              <div className="sb-avail-banner warn">
                                <strong>Migration flags (the report can still proceed):</strong>
                                <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
                                  {inspectedAvail.migration_flags.map((flag) => (
                                    <li key={flag.code}>{flag.message}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {inspectedAvail.status === 'ready' ? (
                              <div className="sb-avail-banner ok">
                                <strong>All {inspectedAvail.total_tables} table(s) &amp; {inspectedAvail.total_columns} column(s) available</strong> in{' '}
                                <code className="sb-mono">
                                  {availability?.target_catalog}.{inspectedAvail.matched_schema || availability?.target_schema}
                                </code>
                                . Cleared to proceed.
                              </div>
                            ) : inspectedAvail.status === 'missing_columns' ? (
                              <div className="sb-avail-banner warn">
                                <strong>Blocked — {inspectedAvail.missing_columns} column(s) missing.</strong> All required tables exist, but missing columns must be added in Databricks before migrating.
                              </div>
                            ) : inspectedAvail.status === 'missing_tables' ? (
                              <div className="sb-avail-banner err">
                                <strong>Blocked — {inspectedAvail.missing_tables} table(s) missing</strong> in{' '}
                                <code className="sb-mono">
                                  {availability?.scope === 'catalog'
                                    ? `catalog ${availability.target_catalog}`
                                    : `${availability?.target_catalog}.${availability?.target_schema}`}
                                </code>
                                . Load missing tables and click Re-check.
                              </div>
                            ) : (
                              <div className="sb-avail-banner err">
                                <strong>Error inspecting report:</strong> {inspectedAvail.error || 'Unknown error'}
                              </div>
                            )}

                            {inspectedAvail.check_scope === 'report' && (inspectedAvail.unused_tables?.length ?? 0) > 0 && (
                              <div style={{ fontSize: 12, marginBottom: 10, color: 'var(--sb-text-muted)' }}>
                                Checked only the tables and columns this report uses. Not used by this report, so not checked:{' '}
                                {inspectedAvail.unused_tables?.join(', ')}.
                              </div>
                            )}

                            {inspectedAvail.tables.length > 0 && (
                              <>
                                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                                  <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--sb-text-secondary)' }}>
                                    Required Tables ({inspectedAvail.available_tables}/{inspectedAvail.total_tables})
                                  </span>
                                  <div className="sb-seg-tabs" style={{ padding: 2 }}>
                                    <button
                                      type="button"
                                      className={`sb-seg-tab ${inspectorFilter === 'all' ? 'active' : ''}`}
                                      style={{ padding: '3px 10px', fontSize: 11 }}
                                      onClick={() => setInspectorFilter('all')}
                                    >
                                      All
                                    </button>
                                    <button
                                      type="button"
                                      className={`sb-seg-tab ${inspectorFilter === 'missing' ? 'active' : ''}`}
                                      style={{ padding: '3px 10px', fontSize: 11 }}
                                      onClick={() => setInspectorFilter('missing')}
                                    >
                                      Missing Only
                                    </button>
                                  </div>
                                </div>

                                <div style={{ maxHeight: 420, overflowY: 'auto', paddingRight: 2 }}>
                                  {(() => {
                                    const visTables =
                                      inspectorFilter === 'missing'
                                        ? inspectedAvail.tables.filter((t) => t.status !== 'available')
                                        : inspectedAvail.tables;
                                    if (visTables.length === 0) {
                                      return (
                                        <div style={{ padding: '20px 10px', textAlign: 'center', fontSize: 12, color: 'var(--sb-success-text)', fontWeight: 600 }}>
                                          ✓ Zero missing tables or columns for this report!
                                        </div>
                                      );
                                    }
                                    return visTables.map((tbl) => {
                                      const visCols =
                                        inspectorFilter === 'missing'
                                          ? tbl.columns.filter((c) => !c.available)
                                          : tbl.columns;
                                      return (
                                        <div className="sb-avail-table-card" key={tbl.pbi_table}>
                                          <div className="sb-avail-table-head">
                                            <div>
                                              <strong>{tbl.pbi_table}</strong>
                                              <span style={{ color: 'var(--sb-text-muted)', margin: '0 6px' }}>→</span>
                                              {tbl.dbx_table ? (
                                                <code className="sb-mono">
                                                  {availability?.scope === 'catalog' && tbl.dbx_schema
                                                    ? `${tbl.dbx_schema}.${tbl.dbx_table}`
                                                    : tbl.dbx_table}
                                                </code>
                                              ) : (
                                                <span className="sb-mono" style={{ color: 'var(--sb-danger-text)', fontWeight: 700 }}>
                                                  NOT FOUND
                                                </span>
                                              )}
                                              {tbl.dbx_table && (tbl.last_altered || tbl.row_status || tbl.table_comment) && (
                                                <div className="sb-helper" style={{ marginTop: 3 }}>
                                                  {tbl.row_status === 'has_rows' ? 'Has rows' : tbl.row_status === 'empty' ? 'Empty table' : 'Rows unknown'}
                                                  {tbl.last_altered
                                                    ? ` · last modified ${new Date(tbl.last_altered).toLocaleDateString()}${tbl.age_days != null ? ` (${tbl.age_days}d ago)` : ''}`
                                                    : ''}
                                                  {tbl.stale ? ' · stale' : ''}
                                                  {tbl.table_comment ? ` · ${tbl.table_comment}` : ''}
                                                  {tbl.table_tags && Object.keys(tbl.table_tags).length > 0
                                                    ? ` · tags: ${Object.entries(tbl.table_tags).map(([k, v]) => (v ? `${k}=${v}` : k)).join(', ')}`
                                                    : ''}
                                                </div>
                                              )}
                                            </div>
                                            <span
                                              className={`sb-badge ${
                                                tbl.status === 'available' ? 'pass' : tbl.status === 'partial' ? 'review' : 'fail'
                                              }`}
                                            >
                                              {tbl.status === 'available'
                                                ? `✓ ${tbl.available_columns}/${tbl.total_columns}`
                                                : tbl.status === 'partial'
                                                ? `⚠ ${tbl.missing_columns} missing`
                                                : '✕ Missing'}
                                            </span>
                                          </div>
                                          <div className="sb-avail-col-list">
                                            {tbl.status === 'missing' && availability?.available_uc_tables && (
                                              (() => {
                                                const ucOpts = Object.entries(availability.available_uc_tables).flatMap(([sch, tbls]) =>
                                                  tbls.map((tn) => ({ value: `${sch}.${tn}`, label: `${sch}.${tn}` }))
                                                );
                                                if (!ucOpts.length) return null;
                                                const mapKey = `${inspectedAvail.report_id}::${tbl.pbi_table}`;
                                                return (
                                                  <div
                                                    style={{
                                                      display: 'flex',
                                                      gap: 6,
                                                      alignItems: 'center',
                                                      padding: '4px 6px 8px',
                                                      borderBottom: '1px dashed var(--sb-border)',
                                                      marginBottom: 4,
                                                    }}
                                                  >
                                                    <select
                                                      className="sb-select"
                                                      style={{ height: 28, fontSize: 11, flex: 1 }}
                                                      value={inlineMapSelections[mapKey] || ''}
                                                      onChange={(e) =>
                                                        setInlineMapSelections((prev) => ({ ...prev, [mapKey]: e.target.value }))
                                                      }
                                                    >
                                                      <option value="">Map to existing UC table…</option>
                                                      {ucOpts.slice(0, 200).map((opt) => (
                                                        <option key={opt.value} value={opt.value}>
                                                          {opt.label}
                                                        </option>
                                                      ))}
                                                    </select>
                                                    <button
                                                      type="button"
                                                      className="sb-btn-secondary"
                                                      style={{ height: 28, fontSize: 11, padding: '0 8px', whiteSpace: 'nowrap' }}
                                                      disabled={!inlineMapSelections[mapKey] || savingInlineMap === mapKey}
                                                      onClick={() => handleInlineMapTable(inspectedAvail, tbl.pbi_table)}
                                                    >
                                                      {savingInlineMap === mapKey ? 'Saving…' : 'Map & Re-check'}
                                                    </button>
                                                  </div>
                                                );
                                              })()
                                            )}
                                            {visCols.map((c) => (
                                              <div
                                                key={c.pbi_column}
                                                className={`sb-avail-col-row ${c.available ? '' : 'missing'}`}
                                              >
                                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                                                  <span style={{ fontWeight: 700, color: c.available ? 'var(--sb-success-text)' : 'var(--sb-danger-text)' }}>
                                                    {c.available ? '✓' : '✕'}
                                                  </span>
                                                  <span
                                                    className="sb-mono"
                                                    style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                                                    title={[
                                                      c.comment ? `Comment: ${c.comment}` : '',
                                                      c.tags && Object.keys(c.tags).length > 0
                                                        ? `Tags: ${Object.entries(c.tags).map(([k, v]) => (v ? `${k}=${v}` : k)).join(', ')}`
                                                        : '',
                                                      c.type_reason ? `Type: ${c.type_reason}` : '',
                                                    ]
                                                      .filter(Boolean)
                                                      .join('\n')}
                                                  >
                                                    {c.pbi_column}
                                                  </span>
                                                  {c.type_check === 'incompatible' && <span className="sb-badge review">type</span>}
                                                  {c.comment && <span className="sb-helper">· {c.comment}</span>}
                                                </div>
                                                <span
                                                  className="sb-mono"
                                                  style={{
                                                    fontSize: 10.5,
                                                    color: c.available ? 'var(--sb-text-muted)' : 'var(--sb-danger-text)',
                                                    flexShrink: 0,
                                                  }}
                                                >
                                                  {c.pbi_data_type ? `${c.pbi_data_type} → ` : ''}
                                                  {c.data_type}
                                                  {c.nullable === false ? ' NOT NULL' : c.nullable === true ? ' NULL' : ''}
                                                </span>
                                              </div>
                                            ))}
                                          </div>
                                        </div>
                                      );
                                    });
                                  })()}
                                </div>

                                {!inspectedAvail.can_proceed && (
                                  <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
                                    <button
                                      type="button"
                                      className="sb-btn-secondary"
                                      style={{ flex: 1, fontSize: 12 }}
                                      onClick={() => {
                                        const txt = formatMissingChecklist(
                                          [inspectedAvail],
                                          `${availability?.target_catalog}.${availability?.target_schema}`
                                        );
                                        copyText(txt, `gap_${inspectedAvail.report_id}`);
                                        setNotice(`Copied missing list for "${inspectedAvail.report_name}".`);
                                      }}
                                    >
                                      <Copy size={13} />{' '}
                                      {copiedId === `gap_${inspectedAvail.report_id}` ? 'Copied ✓' : 'Copy Missing List'}
                                    </button>
                                    <button
                                      type="button"
                                      className="sb-btn-primary"
                                      style={{ flex: 1, fontSize: 12 }}
                                      onClick={() => handleCheckAvailability(false)}
                                      disabled={checkingAvailability}
                                    >
                                      <RotateCcw size={13} /> Re-check
                                    </button>
                                  </div>
                                )}
                              </>
                            )}
                          </div>
                        )}

                        {/* Side-Panel Gold View SQL Inspector */}
                        {activeStub && (
                          <div className="sb-card" style={{ borderColor: 'var(--sb-primary-border)', marginBottom: 0 }}>
                            <div className="sb-card-header" style={{ marginBottom: 10 }}>
                              <h3 className="sb-card-title" style={{ fontSize: 13.5 }}>
                                <FileCode2 size={14} style={{ marginRight: 6, verticalAlign: 'middle' }} />
                                Gold View SQL ({activeStub.table_name})
                              </h3>
                              <button className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => setActiveStub(null)}>
                                Close
                              </button>
                            </div>
                            <div className="sb-code-box" style={{ marginBottom: 12, maxHeight: 280, overflowY: 'auto' }}>
                              {activeStub.sql_stub}
                            </div>
                            <div style={{ display: 'flex', gap: 8 }}>
                              <button className="sb-btn-secondary" style={{ flex: 1 }} onClick={() => copyText(activeStub.sql_stub, 'stub')}>
                                <Copy size={13} /> {copiedId === 'stub' ? 'Copied ✓' : 'Copy SQL'}
                              </button>
                              <button
                                className="sb-btn-primary"
                                style={{ flex: 1 }}
                                onClick={() => handleOverride(activeStub.report_id, { gold_view_resolved: true })}
                              >
                                <CheckCircle2 size={14} /> Mark Ready
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {/* Sticky Bottom Selection Action Bar */}
                  <div className="sb-sticky-bar">
                    <div style={{ fontSize: 12.5 }}>
                      <strong>{selectedReportIds.length} Ready Report{selectedReportIds.length === 1 ? '' : 's'} Selected</strong>
                      <span style={{ color: 'var(--sb-text-secondary)', marginLeft: 8 }}>
                        {availability && availability.reports.some((r) => !r.can_proceed)
                          ? `· ${availability.reports.filter((r) => !r.can_proceed).length} Blocked report(s) held until missing tables/columns are fixed`
                          : `· ${preflight.summary.shared_models} Semantic Model${preflight.summary.shared_models === 1 ? '' : 's'} · Single-Wait Parallel Staging`}
                      </span>
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <button className="sb-btn-secondary" onClick={() => setStep(2)}>
                        Back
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
                            <th>Match Method</th>
                            <th>Confidence</th>
                            <th>Type Check</th>
                            <th>Approval</th>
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
                                    next[idx] = { ...m, pbi_table: e.target.value, match_method: 'manual', confidence: 1 };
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
                                    next[idx] = { ...m, uc_catalog: e.target.value, match_method: 'manual', confidence: 1 };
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
                                    next[idx] = { ...m, uc_schema: e.target.value, match_method: 'manual', confidence: 1 };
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
                                    next[idx] = { ...m, uc_table: e.target.value, match_method: 'manual', confidence: 1 };
                                    setMappings(next);
                                  }}
                                />
                              </td>
                              <td>
                                <span className={`sb-badge ${m.uc_verified ? 'pass' : 'info'}`} style={{ whiteSpace: 'nowrap' }}>
                                  {(m.match_method || 'manual').replace(/_/g, ' ')}
                                </span>
                              </td>
                              <td className="sb-mono" style={{ fontSize: 12 }}>
                                {Math.round((m.confidence ?? 1) * 100)}%
                              </td>
                              <td>
                                {(() => {
                                  const tc = mappingTypeChecks[`${m.source_model_id}|${m.pbi_table.toLowerCase()}`];
                                  if (!tc || tc.status === 'unchecked') return <span className="sb-badge info">Not scanned</span>;
                                  if (tc.status === 'missing_table') return <span className="sb-badge fail">Table missing</span>;
                                  if (tc.status === 'incompatible')
                                    return (
                                      <span className="sb-badge review" title={tc.issues.join('\n')}>
                                        ⚠ {tc.issues.length} type mismatch{tc.issues.length === 1 ? '' : 'es'}
                                      </span>
                                    );
                                  return <span className="sb-badge pass">{tc.checked_columns} cols compatible</span>;
                                })()}
                              </td>
                              <td>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                  <span
                                    className={`sb-badge ${m.approval_status === 'rejected' ? 'fail' : m.approval_status === 'pending' ? 'review' : 'pass'}`}
                                    title={m.decided_by ? `${m.decided_by}${m.decided_at ? ` · ${m.decided_at}` : ''}` : ''}
                                  >
                                    {m.approval_status === 'rejected'
                                      ? 'Rejected'
                                      : m.approval_status === 'pending'
                                      ? 'Pending'
                                      : m.approval_status === 'approved'
                                      ? 'Approved'
                                      : 'Unsaved'}
                                  </span>
                                  {m.approval_status && m.approval_status !== 'approved' && m.pbi_table && (
                                    <button type="button" className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => handleMappingDecision(m, 'approved')}>
                                      Approve
                                    </button>
                                  )}
                                  {m.approval_status && m.approval_status !== 'rejected' && m.pbi_table && (
                                    <button type="button" className="sb-btn-secondary" style={{ height: 26, fontSize: 11 }} onClick={() => handleMappingDecision(m, 'rejected')}>
                                      Reject
                                    </button>
                                  )}
                                </div>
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
                  <div className="sb-kpi-label">Migration Plan</div>
                  <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span className="sb-mono" style={{ fontWeight: 700 }}>{manifest.manifest_id}</span>
                    <span className={`sb-badge ${manifest.state}`}>{manifest.state}</span>
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Auto-Selected Flow</div>
                  <div style={{ marginTop: 6, fontSize: 13.5, fontWeight: 600 }}>
                    {executionMode === 'direct_automated'
                      ? `Direct Automated (${manifest.report_ids.length} Report${manifest.report_ids.length === 1 ? '' : 's'})`
                      : manifest.report_ids.length > manifest.model_ids.length && manifest.model_ids.length > 0
                        ? `Shared-Model Genie Code (${manifest.model_ids.length} Model · ${manifest.report_ids.length} Reports)`
                        : `Single-Pass Genie Code (${manifest.report_ids.length} Report${manifest.report_ids.length === 1 ? '' : 's'})`}
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Target Schema &amp; SHA-256</div>
                  <div className="sb-mono" style={{ marginTop: 6, fontSize: 11.5 }}>
                    {manifest.target_catalog}.{manifest.target_schema} · {manifest.sha256.slice(0, 14)}…
                  </div>
                </div>
              </div>

              {manifest.report_ids.length > 5 && executionMode === 'genie_two_wave' && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
                  <label className="sb-label" style={{ margin: 0 }}>Bulk Batch Size (Reports per Genie Batch):</label>
                  <select
                    className="sb-select"
                    style={{ width: 140, height: 32 }}
                    value={batchSize}
                    onChange={(e) => setBatchSize(Number(e.target.value))}
                  >
                    <option value={5}>5 reports / batch</option>
                    <option value={10}>10 reports / batch</option>
                    <option value={15}>15 reports / batch</option>
                    <option value={20}>20 reports / batch</option>
                    <option value={50}>50 reports / batch</option>
                    <option value={100}>100 reports / batch (Genie Code maximum)</option>
                  </select>
                </div>
              )}

              <div style={{ marginBottom: 16 }}>
                <button
                  type="button"
                  className="sb-btn-secondary"
                  style={{ height: 28, fontSize: 11.5 }}
                  onClick={() => setShowTechnicalJson((v) => !v)}
                >
                  <FileCode2 size={12} /> {showTechnicalJson ? 'Hide Technical Snapshot (SHA-256)' : 'View Technical Snapshot (SHA-256)'}
                </button>
                {showTechnicalJson && (
                  <div className="sb-code-box" style={{ marginTop: 8 }}>
                    {JSON.stringify(JSON.parse(manifest.canonical_json), null, 2)}
                  </div>
                )}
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
                        ? 'Starting Parallel Staging…'
                        : executionMode === 'direct_automated'
                          ? 'Execute Automated Direct Deploy to Databricks'
                          : 'Stage Clean Package for Genie Code'}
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

      {/* STEP 5: Single-Wait Genie Code Staging & Parallel Batch Hand-off */}
      {step === 5 && (
        <>
          {!run ? (
            <div className="sb-card">
              <div className="sb-empty">Approve your Migration Plan in Step 4 and click <strong>Stage Clean Package for Genie Code</strong> to begin.</div>
            </div>
          ) : (
            <>
              {/* Live Async Staging Progress Banner */}
              {(runProgress?.status === 'staging' || run.state === 'preflight_sanitizing' || run.state === 'queued') && (
                <div className="sb-card" style={{ borderColor: 'var(--sb-primary)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <div style={{ fontWeight: 700, fontSize: 14 }}>
                      Staging Clean Packages in Parallel… ({runProgress?.percent ?? 10}%)
                    </div>
                    <span className="sb-badge info">
                      {runProgress?.completed_reports ?? 0} / {runProgress?.total_reports ?? 0} Reports · {runProgress?.batches_ready ?? 0}/{runProgress?.total_batches ?? 1} Batches Ready
                    </span>
                  </div>
                  <div style={{ height: 8, borderRadius: 99, background: 'var(--sb-border)', overflow: 'hidden', marginBottom: 8 }}>
                    <div
                      style={{
                        width: `${Math.max(6, runProgress?.percent ?? 10)}%`,
                        height: '100%',
                        background: 'var(--sb-primary)',
                        transition: 'width 0.35s ease',
                      }}
                    />
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                    {runProgress?.stage || 'Extracting Power BI semantic models, report layouts, PDFs & uploading to Databricks UC Volume…'}
                  </div>
                </div>
              )}

              {/* Hosted Databricks App Mode Banner (when running inside Databricks Apps) */}
              {runProgress?.genie_cli?.hosted_databricks_app && (
                <div className="sb-alert info" style={{ marginBottom: 14 }}>
                  <span>
                    <strong>Hosted Databricks App Mode:</strong> Local Genie Code CLI is disabled inside Databricks Apps (U2M browser OAuth is unsupported there). Use{' '}
                    <strong>Copy Command + Open in Databricks ↗</strong> under your native SSO identity, or switch to{' '}
                    <strong>Direct Automated Migration (Lakeview API)</strong> for zero-click publishing.
                  </span>
                </div>
              )}

              {/* Top Summary Bar: Single-Pass vs Shared-Model + Bulk Parallel CLI + Open in Databricks */}
              {run.batches.length > 0 && (
                <div className="sb-card" style={{ padding: '14px 18px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <span className="sb-badge pass">
                          {run.batches.some((b) => b.wave === 1)
                            ? 'Shared-Model Flow · Step A (Metrics) + Step B (Dashboards) Staged Together'
                            : `Single-Pass Flow · ${run.batches.length} Batch${run.batches.length === 1 ? '' : 'es'} Staged Upfront`}
                        </span>
                        {runProgress?.execution_mode && (
                          <span className="sb-badge info">Mode: {runProgress.execution_mode.label}</span>
                        )}
                        {runProgress?.genie_cli?.installed && (
                          <span className="sb-badge pass">Local Genie Code CLI Ready ✓</span>
                        )}
                      </div>
                      <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                        {run.batches.some((b) => b.wave === 1)
                          ? 'Run Step A first to publish shared Metric Views, then run Step B batch(es) in parallel in Genie Code.'
                          : 'Copy the /importBI command below into Databricks Genie Code (or run via local CLI), then click Verify Live Dashboards.'}
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      {runProgress?.genie_cli?.installed && run.batches.some((b) => b.state === 'awaiting_operator') && (
                        <button className="sb-btn-secondary" onClick={handleRunAllCli} disabled={busy}>
                          <Terminal size={13} /> Run {run.batches.filter((b) => b.state === 'awaiting_operator').length > 1 ? 'Batches in Parallel (Genie CLI)' : 'via Genie CLI'}
                        </button>
                      )}
                      {(() => {
                        const dbxHost = selectedTargetAccount?.config?.host?.replace(/^https?:\/\//, '').replace(/\/$/, '');
                        const openUrl = runProgress?.databricks_urls?.volume_explorer_url || (dbxHost ? `https://${dbxHost}` : '');
                        if (!openUrl) return null;
                        return (
                          <a href={openUrl} target="_blank" rel="noreferrer" className="sb-btn-secondary" style={{ textDecoration: 'none' }} onClick={startSyncWatch}>
                            <ExternalLink size={13} /> Open in Databricks
                          </a>
                        );
                      })()}
                      {run.batches.some((b) => b.state === 'awaiting_operator') && (
                        <button className="sb-btn-primary" onClick={handleReconcileAll} disabled={busy}>
                          <CheckCircle2 size={14} /> Verify Live Dashboards in Databricks <ArrowRight size={15} />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {syncWatch && run.batches.length > 0 && (
                <div className="sb-card" style={{ padding: '14px 18px', borderColor: 'var(--sb-primary-border)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 10 }}>
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 14 }}>Live Databricks Sync Tracker</strong>
                        <span className={`sb-badge ${syncWatch.paused ? 'review' : 'pass'}`}>
                          {syncWatch.paused ? 'Paused' : '● Watching Lakeview API (every 12s)'}
                        </span>
                        <span className="sb-badge info sb-mono">Elapsed: {formatDuration(clock - new Date(syncWatch.startedAt).getTime())}</span>
                      </div>
                      <div className="sb-helper" style={{ marginTop: 3 }}>
                        Detecting dashboards created or updated in Databricks since this run was staged (
                        <span className="sb-mono">{new Date(liveSync?.since || run.created_at).toLocaleString()}</span>, Databricks clock). Reconciles
                        and opens Step 6 automatically at 100%.
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <button
                        className="sb-btn-secondary"
                        onClick={() => setSyncWatch({ ...syncWatch, paused: !syncWatch.paused })}
                      >
                        {syncWatch.paused ? 'Resume Watch' : 'Pause Watch'}
                      </button>
                      <button className="sb-btn-secondary" onClick={checkLiveSync} disabled={checkingSync}>
                        <RefreshCw size={13} /> {checkingSync ? 'Checking…' : 'Check Now'}
                      </button>
                      <button className="sb-btn-primary" onClick={handleReconcileAll} disabled={busy}>
                        Verify &amp; Open Step 6{liveSync ? ` (${liveSync.synced}/${liveSync.total} Synced)` : ''} <ArrowRight size={15} />
                      </button>
                    </div>
                  </div>
                  {liveSync && (
                    <>
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, fontWeight: 700, marginBottom: 6 }}>
                        <span>
                          {liveSync.synced} / {liveSync.total} Synced · {liveSync.percent}% · Elapsed:{' '}
                          {formatDuration(clock - new Date(syncWatch.startedAt).getTime())}
                        </span>
                        <span style={{ color: 'var(--sb-primary)' }}>{liveSync.percent}% Synced</span>
                      </div>
                      <div className="sb-progress-track" style={{ marginBottom: 12 }}>
                        <div className="sb-progress-fill" style={{ width: `${Math.max(2, liveSync.percent)}%` }} />
                      </div>
                      <div className="sb-table-wrap">
                        <table className="sb-table">
                          <thead>
                            <tr>
                              <th>Report</th>
                              <th>Live Status in Databricks</th>
                              <th>Detected Dashboard</th>
                              <th>Synced At</th>
                            </tr>
                          </thead>
                          <tbody>
                            {liveSync.items.map((it) => (
                              <tr key={it.item_id}>
                                <td>
                                  <strong>{it.report_name}</strong>
                                </td>
                                <td>
                                  {it.synced ? <span className="sb-badge pass">✓ Synced</span> : <span className="sb-badge info">Waiting in Databricks…</span>}
                                </td>
                                <td className="sb-mono" style={{ fontSize: 11.5 }}>
                                  {it.synced && it.url ? (
                                    <a href={it.url} target="_blank" rel="noreferrer">
                                      {it.dashboard_name || it.dashboard_id.slice(0, 8)} ↗
                                    </a>
                                  ) : (
                                    '—'
                                  )}
                                </td>
                                <td className="sb-mono" style={{ fontSize: 11.5 }}>
                                  {it.synced_at
                                    ? new Date(it.synced_at).getTime() >= new Date(syncWatch.startedAt).getTime()
                                      ? `${new Date(it.synced_at).toLocaleTimeString()} (+${formatDuration(
                                          new Date(it.synced_at).getTime() - new Date(syncWatch.startedAt).getTime()
                                        )})`
                                      : new Date(it.synced_at).toLocaleString()
                                    : '—'}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* Compact Parallel Batch Overview Grid (when 2+ batches exist) */}
              {run.batches.length > 1 && (
                <div className="sb-batch-grid">
                  {run.batches.map((b) => {
                    const isA = b.wave === 1;
                    const repBatches = run.batches.filter((x) => x.wave === 2).length;
                    const isSelected = (activeBatchId || run.batches[0].batch_id) === b.batch_id;
                    const pdfReadyCount = b.artifact_files.filter((f) => f.pdf_filename).length;
                    const samplePalette = b.artifact_files.find((f) => f.color_palette && f.color_palette.length > 0)?.color_palette || [];
                    return (
                      <div
                        key={`mini_${b.batch_id}`}
                        className={`sb-batch-mini-card ${isSelected ? 'selected' : ''}`}
                        style={{ cursor: 'pointer' }}
                        onClick={() => setActiveBatchId(b.batch_id)}
                      >
                        <div>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                            <span style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', color: 'var(--sb-text-secondary)' }}>
                              {isA ? 'Step A · Shared Metrics' : `Step B · Batch ${b.batch_no}/${repBatches}`}
                            </span>
                            <span className={`sb-badge ${b.state === 'validated' ? 'pass' : 'info'}`}>
                              {b.state === 'awaiting_operator' ? 'Ready ✓' : b.state}
                            </span>
                          </div>
                          <div style={{ fontWeight: 700, fontSize: 13.5 }}>
                            {isA
                              ? `${b.artifact_files.length} Shared Model${b.artifact_files.length === 1 ? '' : 's'}`
                              : `${b.artifact_files.length} Report${b.artifact_files.length === 1 ? '' : 's'} ${pdfReadyCount > 0 ? `· ${pdfReadyCount} PDF${pdfReadyCount === 1 ? '' : 's'}` : ''}`}
                          </div>
                          {samplePalette.length > 0 && (
                            <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginTop: 8 }}>
                              {samplePalette.slice(0, 6).map((hex) => (
                                <span
                                  key={hex}
                                  style={{ width: 11, height: 11, borderRadius: '50%', background: hex, border: '1px solid rgba(15,23,42,0.15)' }}
                                />
                              ))}
                              <span style={{ fontSize: 10.5, color: 'var(--sb-text-secondary)', marginLeft: 4 }}>Palette Locked</span>
                            </div>
                          )}
                        </div>
                        <div style={{ display: 'flex', gap: 6 }} onClick={(e) => e.stopPropagation()}>
                          <button
                            className="sb-btn-primary"
                            style={{ flex: 1, height: 30, fontSize: 11.5 }}
                            onClick={() => {
                              copyText(b.generated_prompt, b.batch_id);
                              startSyncWatch();
                            }}
                          >
                            <Copy size={12} /> {copiedId === b.batch_id ? 'Copied ✓' : 'Copy'}
                          </button>
                          <button
                            className="sb-btn-secondary"
                            style={{ height: 30, fontSize: 11.5 }}
                            onClick={() => setActiveBatchId(b.batch_id)}
                          >
                            Details
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {(run.batches.length > 1
                ? run.batches.filter((b) => b.batch_id === (activeBatchId || run.batches[0].batch_id))
                : run.batches
              ).map((b) => {
                const isSharedStepA = b.wave === 1;
                const hasSharedStepA = run.batches.some((x) => x.wave === 1);
                const reportBatchTotal = run.batches.filter((x) => x.wave === 2).length;
                const cliJob = runProgress?.cli_jobs?.[b.batch_id];
                const dbxHost = selectedTargetAccount?.config?.host?.replace(/^https?:\/\//, '').replace(/\/$/, '');
                const openDbxUrl = runProgress?.databricks_urls?.workspace_url || (dbxHost ? `https://${dbxHost}` : '');
                return (
                  <div className="sb-card" key={b.batch_id}>
                    <div className="sb-card-header">
                      <div>
                        <div className="sb-section-tag">
                          {isSharedStepA
                            ? 'Step A · Shared Business Metrics'
                            : hasSharedStepA
                              ? `Step B · Dashboards${reportBatchTotal > 1 ? ` (Batch ${b.batch_no}/${reportBatchTotal})` : ''}`
                              : `Genie Code Package${reportBatchTotal > 1 ? ` · Batch ${b.batch_no}/${reportBatchTotal}` : ''}`}
                        </div>
                        <h3 className="sb-card-title">
                          {isSharedStepA
                            ? 'Shared Semantic Models (.tmdl → Unity Catalog Metric Views)'
                            : 'Clean Reports (.pbit + PDF Visual Ref + Power BI Color Spec → AI/BI Dashboards)'}
                        </h3>
                        <div className="sb-mono" style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                          {b.volume_path}
                        </div>
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <a
                          href={api.batchZipDownloadUrl(run.run_id, b.batch_id)}
                          className="sb-btn-secondary"
                          style={{ textDecoration: 'none' }}
                        >
                          <Download size={13} /> Download Bundle (.zip)
                        </a>
                        <span className={`sb-badge ${b.state}`}>{b.state === 'awaiting_operator' ? 'ready' : b.state}</span>
                      </div>
                    </div>

                    {(() => {
                      const firstErr = (b.artifact_files as { upload_error?: string }[]).find((a) => a.upload_error)?.upload_error;
                      if (!firstErr) return null;
                      return (
                        <div className="sb-alert info" style={{ marginBottom: 14 }}>
                          <span>
                            <strong>UC Volume auto-upload skipped:</strong> {firstErr}. Use a standard Databricks PAT with <code>files</code> scope for auto-upload, or click <strong>Download Bundle (.zip)</strong> and upload directly in Databricks Catalog Explorer / Genie Code.
                          </span>
                        </div>
                      );
                    })()}

                    <div style={{ marginBottom: 16 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 8, flexWrap: 'wrap' }}>
                        <label className="sb-label" style={{ margin: 0 }}>
                          Genie Code /importBI Command
                        </label>
                        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                          {runProgress?.genie_cli?.installed && (
                            <button
                              className="sb-btn-secondary"
                              onClick={() => handleRunBatchCli(b.batch_id)}
                              disabled={cliJob?.status === 'running' || cliJob?.status === 'queued'}
                            >
                              <Terminal size={13} /> {cliJob?.status === 'running' ? 'Running in CLI…' : 'Run via Genie CLI'}
                            </button>
                          )}
                          <button className="sb-btn-primary" style={{ height: 32, fontSize: 12 }} onClick={() => {
                              copyText(b.generated_prompt, b.batch_id);
                              startSyncWatch();
                            }}>
                            <Copy size={13} /> {copiedId === b.batch_id ? 'Copied ✓' : 'Copy Command'}
                          </button>
                          {openDbxUrl && (
                            <a href={openDbxUrl} target="_blank" rel="noreferrer" className="sb-btn-secondary" style={{ textDecoration: 'none', height: 32, fontSize: 12 }} onClick={startSyncWatch}>
                              <ExternalLink size={13} /> Open in Databricks
                            </a>
                          )}
                        </div>
                      </div>
                      <div className="sb-code-box">{b.generated_prompt}</div>
                    </div>

                    {cliJob && (
                      <div style={{ marginBottom: 16 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                          <span className="sb-label" style={{ margin: 0 }}>Genie Code CLI Live Output</span>
                          <span className={`sb-badge ${cliJob.status === 'succeeded' ? 'pass' : cliJob.status === 'failed' ? 'fail' : 'info'}`}>
                            {cliJob.status}
                          </span>
                        </div>
                        <div className="sb-code-box" style={{ maxHeight: 160, overflowY: 'auto' }}>
                          {cliJob.logs.join('\n')}
                        </div>
                      </div>
                    )}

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
                                    {f.screenshot_status && (
                                      <div style={{ fontSize: 10.5, color: 'var(--sb-text-secondary)', maxWidth: 260 }}>
                                        Screenshots: {f.screenshot_paths?.length ?? 0} staged · {f.screenshot_status}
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

                    {b.state === 'awaiting_operator' && run.batches.length > 1 && (
                      <div className="sb-footer-actions">
                        <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                          Verify just this batch independently, or use <strong>Verify Live Dashboards in Databricks</strong> above when all batches finish.
                        </span>
                        <button className="sb-btn-secondary" onClick={() => handleCompleteBatch(b.batch_id, b.wave)} disabled={busy}>
                          <Layers size={14} /> Verify This Batch
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}

              {run.batches.length > 0 && run.batches.some((b) => b.state === 'awaiting_operator') && (
                <div className="sb-footer-actions" style={{ marginTop: 8 }}>
                  <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                    Finished running in Databricks Genie Code? Verify live objects and proceed to Step 6.
                  </span>
                  <button className="sb-btn-primary" onClick={handleReconcileAll} disabled={busy}>
                    <CheckCircle2 size={14} /> Verify Live Dashboards in Databricks <ArrowRight size={15} />
                  </button>
                </div>
              )}
            </>
          )}
        </>
      )}

      {step === 6 && !run && (
        <div className="sb-card">
          <div className="sb-card-header">
            <div>
              <div className="sb-section-tag">Reconciliation, Release &amp; Rollback</div>
              <h3 className="sb-card-title">No migration run loaded</h3>
            </div>
            <button className="sb-btn-secondary" disabled={busy} onClick={handleReconcileAll}>
              <RefreshCw size={13} /> {busy ? 'Syncing…' : 'Sync from Databricks'}
            </button>
          </div>
          <div className="sb-empty" style={{ fontSize: 13 }}>
            This project has no run in view. Sync from Databricks loads the latest run for this project and checks Databricks for the
            dashboards Genie Code created. If no run exists yet, start one in Step 4.
          </div>
        </div>
      )}

      {/* STEP 6: BI-Truth Validation & Promotion */}
      {step === 6 && run && (
        <div className="sb-card">
          <div className="sb-card-header">
            <div>
              <div className="sb-section-tag">Reconciliation, Release &amp; Rollback</div>
              <h3 className="sb-card-title">Live Databricks Deployment, Rollback &amp; Git / DABs Promotion</h3>
              <div className="sb-helper" style={{ marginTop: 4 }}>
                {(() => {
                  const reports = run.items.filter((i) => i.asset_type === 'report');
                  const reconciled = reports.filter((i) => Boolean(i.target_object_id && /^[0-9a-f]{32}$/i.test(i.target_object_id)));
                  const lastAt = reconciled.reduce((m, i) => Math.max(m, new Date(i.updated_at).getTime()), 0);
                  const duration = lastAt ? formatDuration(lastAt - new Date(run.created_at).getTime()) : '—';
                  return (
                    <>
                      <strong>
                        {reconciled.length}/{reports.length} Reports Reconciled
                      </strong>{' '}
                      · Total Migration Duration: <strong>{duration}</strong> ·{' '}
                    </>
                  );
                })()}
                Run <span className="sb-mono">{run.run_id}</span>
                {runProgress?.execution_mode && (
                  <>
                    {' '}
                    · Mode: <span className="sb-badge info">{runProgress.execution_mode.label}</span>
                  </>
                )}
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button className="sb-btn-secondary" disabled={checkingDrift} onClick={handleCheckDrift} title="Compare each report's Power BI model with the version that was migrated">
                <ShieldCheck size={13} /> {checkingDrift ? 'Checking Drift…' : 'Check Source Drift'}
              </button>
              <button className="sb-btn-secondary" disabled={busy} onClick={handleReconcileAll} title="Re-check Databricks for the dashboards Genie Code created">
                <RefreshCw size={13} /> {busy ? 'Syncing…' : 'Sync from Databricks'}
              </button>
              <button
                className="sb-btn-secondary"
                disabled={runningParity || busy}
                onClick={handleRunLiveParity}
                title="Execute live KPI totals on Databricks SQL Warehouse vs Power BI DAX"
              >
                <Database size={13} /> {runningParity ? 'Checking Parity…' : 'Run Live Numeric Parity'}
              </button>
              <button className="sb-btn-primary" onClick={handlePromote} disabled={busy}>
                <GitBranch size={15} /> Export DABs Release Bundle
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

          {/* Unity Catalog Metric Views — Direct Catalog Explorer Links */}
          {run.items.some((i) => i.asset_type === 'semantic_model') && (
            <div style={{ marginBottom: 18 }}>
              <div className="sb-label" style={{ marginBottom: 8 }}>
                Governed Unity Catalog Metric Views ({run.items.filter((i) => i.asset_type === 'semantic_model').length})
              </div>
              <div className="sb-table-wrap">
                <table className="sb-table">
                  <thead>
                    <tr>
                      <th>Metric View</th>
                      <th>State</th>
                      <th>Unity Catalog FQN</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {run.items
                      .filter((i) => i.asset_type === 'semantic_model')
                      .map((mv) => {
                        const dbxHost = selectedTargetAccount?.config?.host?.replace(/^https?:\/\//, '').replace(/\/$/, '');
                        const fqn = mv.target_object_id || '';
                        const parts = fqn.split('.');
                        const explorerUrl =
                          dbxHost && parts.length === 3
                            ? `https://${dbxHost}/explore/data/${parts[0]}/${parts[1]}/${parts[2]}`
                            : '';
                        return (
                          <tr key={mv.item_id}>
                            <td style={{ fontWeight: 600 }}>{mv.display_name}</td>
                            <td><span className={`sb-badge ${mv.state}`}>{mv.state}</span></td>
                            <td className="sb-mono" style={{ fontSize: 11.5 }}>{fqn || 'Pending creation'}</td>
                            <td>
                              {explorerUrl ? (
                                <a
                                  href={explorerUrl}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="sb-btn-secondary"
                                  style={{ textDecoration: 'none', height: 28, fontSize: 11.5 }}
                                >
                                  <ExternalLink size={12} /> Open in Catalog Explorer
                                </a>
                              ) : (
                                <span style={{ fontSize: 11.5, color: 'var(--sb-text-muted)' }}>—</span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                  </tbody>
                </table>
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
                      const hasPdf = run.batches.some((b) =>
                        b.artifact_files.some((af) => af.item_id === item.item_id && Boolean(af.pdf_filename))
                      );
                      return (
                        <tr key={item.item_id}>
                          <td style={{ fontWeight: 600 }}>{item.display_name}</td>
                          <td>
                            <span className={`sb-badge ${item.state}`}>{item.state}</span>
                            {drift[item.item_id] && (
                              <span
                                className={`sb-badge ${drift[item.item_id].status === 'stale' ? 'fail' : drift[item.item_id].status === 'current' ? 'pass' : 'info'}`}
                                style={{ marginLeft: 6 }}
                                title={drift[item.item_id].detail}
                              >
                                {drift[item.item_id].status === 'stale' ? 'STALE_SOURCE' : drift[item.item_id].status === 'current' ? 'Source current' : 'Drift unknown'}
                              </span>
                            )}
                          </td>
                          <td className="sb-mono" style={{ fontSize: 11.5 }}>{liveId || 'Not yet in Databricks'}</td>
                          <td>
                            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                              <button
                                className="sb-btn-primary"
                                style={{ height: 30, fontSize: 12, padding: '0 12px' }}
                                disabled={deployingItemId === item.item_id}
                                onClick={() => handleDeployItem(item.item_id)}
                              >
                                <Rocket size={13} />
                                {deployingItemId === item.item_id ? 'Deploying...' : 'Deploy to Databricks'}
                              </button>
                              <button
                                type="button"
                                className="sb-btn-secondary"
                                style={{ height: 30, fontSize: 12 }}
                                onClick={() => setValidationReportItem({ itemId: item.item_id, name: item.display_name })}
                              >
                                <ShieldCheck size={13} /> Validation Report
                              </button>
                              {hasPdf && (
                                <button
                                  type="button"
                                  className="sb-btn-secondary"
                                  style={{ height: 30, fontSize: 12 }}
                                  onClick={() => setShowPdfCompare((cur) => (cur === item.item_id ? null : item.item_id))}
                                >
                                  {showPdfCompare === item.item_id ? 'Hide PDF Compare' : 'PDF vs. Parity'}
                                </button>
                              )}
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

          {/* Side-by-Side Power BI Visual PDF vs. Live Numeric Parity Sign-Off Panel */}
          {showPdfCompare && (() => {
            const cmpItem = run.items.find((i) => i.item_id === showPdfCompare);
            const itemChecks = validation.filter((v) => v.item_id === showPdfCompare || v.asset_name === cmpItem?.display_name);
            const pdfUrl = `/api/v1/migration-factory/runs/${run.run_id}/items/${showPdfCompare}/pdf`;
            return (
              <div className="sb-card" style={{ marginBottom: 18, borderColor: 'var(--sb-primary-border)' }}>
                <div className="sb-card-header" style={{ marginBottom: 10 }}>
                  <div>
                    <div className="sb-section-tag">Visual &amp; Numeric Sign-Off</div>
                    <h4 className="sb-card-title" style={{ fontSize: 14 }}>
                      {cmpItem?.display_name || 'Report'} — Source Power BI PDF vs. Live Databricks Parity
                    </h4>
                  </div>
                  <button className="sb-btn-secondary" style={{ height: 28, fontSize: 11.5 }} onClick={() => setShowPdfCompare(null)}>
                    Close
                  </button>
                </div>
                <div className="sb-grid-2">
                  <div>
                    <div className="sb-label">Source Power BI Visual Snapshot (.pdf)</div>
                    <iframe
                      src={pdfUrl}
                      title="Power BI Visual Reference PDF"
                      style={{ width: '100%', height: 360, border: '1px solid var(--sb-border)', borderRadius: 8, background: '#fff' }}
                    />
                  </div>
                  <div>
                    <div className="sb-label">Live Databricks Verification &amp; KPI Parity</div>
                    {itemChecks.length === 0 ? (
                      <div className="sb-empty" style={{ padding: 24 }}>
                        Click <strong>Run Live Numeric Parity</strong> above to populate live KPI totals.
                      </div>
                    ) : (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxHeight: 360, overflowY: 'auto' }}>
                        {itemChecks.map((chk) => (
                          <div key={chk.evidence_id} style={{ padding: 10, borderRadius: 8, border: '1px solid var(--sb-border)', background: 'var(--sb-surface-muted)' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                              <strong style={{ fontSize: 12 }}>{chk.check_code} · {chk.check_name}</strong>
                              <span className={`sb-badge ${chk.status}`}>{chk.status}</span>
                            </div>
                            <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)' }}>{chk.summary}</div>
                            {chk.diffs && chk.diffs.length > 0 && (
                              <div style={{ marginTop: 6, fontSize: 11.5 }} className="sb-mono">
                                {chk.diffs.map((d, di) => (
                                  <div key={di}>
                                    {d.measure}: PBI={d.pbi === null ? 'not compared' : Number(d.pbi).toLocaleString()} vs DBX={Number(d.dbx).toLocaleString()} ({d.status})
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            );
          })()}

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

          {/* Validation Report Modal (Layer 1 Structural Audit + Expanded Parity + Layer 2 Screen Comparison) */}
          {validationReportItem && (
            <ValidationReportModal
              runId={run.run_id}
              itemId={validationReportItem.itemId}
              reportName={validationReportItem.name}
              onClose={() => setValidationReportItem(null)}
            />
          )}

          {/* Isolated Safe Recovery & Rollback Zone */}
          <div className="sb-danger-zone">
            <div>
              <div style={{ fontWeight: 700, fontSize: 13, color: 'var(--sb-danger-text)' }}>
                Safe Recovery &amp; Rollback Zone
              </div>
              <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)', marginTop: 2 }}>
                {snapshots.length} pre-deploy snapshot{snapshots.length === 1 ? '' : 's'} saved. Revert individual dashboards above, reopen Step 5, or undo the entire run cleanly.
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                className="sb-btn-secondary"
                disabled={busy}
                onClick={() => setPendingRollbackStage('wave2')}
              >
                <RotateCcw size={13} /> Revert Dashboards to Step 5
              </button>
              <button
                className="sb-btn-secondary"
                style={{ color: 'var(--sb-danger-text)', borderColor: 'var(--sb-danger-border)' }}
                disabled={busy}
                onClick={() => setPendingRollbackStage('full_rollback')}
              >
                <RotateCcw size={13} /> Undo Entire Run
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Confirmation Modal for Run Rollback */}
      {pendingRollbackStage && run && (
        <div className="sb-modal-backdrop" onClick={() => setPendingRollbackStage(null)}>
          <div className="sb-modal" onClick={(e) => e.stopPropagation()}>
            <h3 style={{ margin: '0 0 8px', fontSize: 16, fontWeight: 700 }}>
              {pendingRollbackStage === 'full_rollback' ? 'Undo Entire Migration Run?' : 'Revert Dashboards Back to Step 5?'}
            </h3>
            <p style={{ margin: '0 0 18px', fontSize: 13, color: 'var(--sb-text-secondary)' }}>
              {pendingRollbackStage === 'full_rollback'
                ? 'This will restore updated Databricks dashboards to their pre-deploy snapshots and move newly created dashboards from this run to Databricks Trash.'
                : 'This will roll back deployed dashboards from this run and reopen Step 5 so you can re-stage or re-run Genie Code.'}
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button className="sb-btn-secondary" onClick={() => setPendingRollbackStage(null)}>
                Cancel
              </button>
              <button
                className="sb-btn-primary"
                style={{ background: '#be123c' }}
                onClick={async () => {
                  const stage = pendingRollbackStage;
                  setPendingRollbackStage(null);
                  await handleRollbackRun(stage);
                }}
              >
                <RotateCcw size={14} /> Confirm Rollback
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

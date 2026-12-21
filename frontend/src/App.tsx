import React, { useEffect, useState } from 'react';
import {
  Boxes,
  CheckCircle2,
  ClipboardList,
  Database,
  Layers,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  PlusCircle,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Sun,
  Trash2,
  Network,
} from 'lucide-react';
import { api } from './api';
import { EnterpriseOverview } from './components/EnterpriseOverview';
import type { TenantOverview } from './components/EnterpriseOverview';
import { SettingsPage } from './components/SettingsPage';
import { WizardView } from './components/WizardView';
import type { AuditEventRecord, GenieCliInfo, MigrationProject, MigrationRunRecord, PlatformAccount } from './types';

type NavTab =
  | 'wizard'
  | 'projects'
  | 'runs'
  | 'handoff'
  | 'approvals'
  | 'workspaces'
  | 'readiness'
  | 'validation'
  | 'enterprise'
  | 'settings';

async function loadTenantOverview(signal: AbortSignal, refresh: boolean): Promise<TenantOverview> {
  let res = await api.tenantOverview(refresh);
  while (res.status === 'running' || !res.result) {
    await new Promise((resolve) => setTimeout(resolve, 5000));
    if (signal.aborted) throw new Error('Tenant scan view closed.');
    res = await api.tenantOverview(false);
  }
  return res.result;
}

export default function App() {
  const [collapsed, setCollapsed] = useState(false);
  const [darkMode, setDarkMode] = useState(false);
  const [activeTab, setActiveTab] = useState<NavTab>('projects');
  const [wizardStep, setWizardStep] = useState(1);

  const [accounts, setAccounts] = useState<PlatformAccount[]>([]);
  const [projects, setProjects] = useState<MigrationProject[]>([]);
  const [activeProject, setActiveProject] = useState<MigrationProject | null>(null);
  const [runs, setRuns] = useState<MigrationRunRecord[]>([]);
  const [audit, setAudit] = useState<AuditEventRecord[]>([]);
  const [projectSearch, setProjectSearch] = useState('');
  const [pendingDeleteProject, setPendingDeleteProject] = useState<MigrationProject | null>(null);
  const [health, setHealth] = useState<{
    status: string;
    env: string;
    allow_self_approval: boolean;
    genie_cli?: GenieCliInfo;
    quotas: Record<string, { used: number; limit: number }>;
  } | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', darkMode ? 'dark' : 'light');
  }, [darkMode]);

  useEffect(() => {
    refreshAll();
  }, []);

  async function refreshAll() {
    const [accs, prjs, rns, aud, hlth] = await Promise.all([
      api.listAccounts(),
      api.listProjects(),
      api.listRuns(),
      api.listAudit(),
      api.health(),
    ]);
    setAccounts(accs.accounts);
    setProjects(prjs.projects);
    if (!activeProject && prjs.projects.length > 0) {
      setActiveProject(prjs.projects[0]);
    }
    setRuns(rns.runs);
    setAudit(aud.events);
    setHealth(hlth);
  }

  function openWizardAt(step: number, tab: NavTab) {
    setActiveTab(tab);
    setWizardStep(step);
  }

  function startNewProject() {
    setActiveProject(null);
    setActiveTab('wizard');
    setWizardStep(1);
  }

  const hasFabric = accounts.some((a) => a.plugin_id === 'fabric' || a.plugin_id === 'fabric_git');
  const hasDatabricks = accounts.some((a) => a.plugin_id === 'databricks');
  const hasGenieCli = Boolean(health?.genie_cli?.installed);

  const totalReportsMigrated = runs.reduce(
    (sum, r) => sum + r.items.filter((i) => i.asset_type === 'report' && ['validated', 'promoted', 'handed_off'].includes(i.state)).length,
    0
  );
  const totalMetricViews = runs.reduce(
    (sum, r) => sum + r.items.filter((i) => i.asset_type === 'semantic_model').length,
    0
  );
  const completedRunsCount = runs.filter((r) => r.state === 'completed' || r.state === 'completed_with_exceptions').length;

  const filteredProjects = projects.filter((p) => {
    const q = projectSearch.trim().toLowerCase();
    if (!q) return true;
    return (
      p.name.toLowerCase().includes(q) ||
      (p.source_workspace_name || '').toLowerCase().includes(q) ||
      `${p.target_catalog}.${p.target_schema}`.toLowerCase().includes(q)
    );
  });

  const topTitle: Record<NavTab, string> = {
    projects: 'Projects Overview',
    wizard: 'Migration Wizard',
    workspaces: 'Connect & Readiness',
    readiness: 'Report Triage & SQL',
    approvals: 'Review Plan & Approval',
    handoff: 'Genie Command Center',
    runs: 'Runs & Batches',
    validation: 'BI-Truth Parity & Rollback',
    enterprise: 'Enterprise BI Overview',
    settings: 'Accounts & Settings',
  };

  return (
    <div className="sb-shell">
      {/* Sleek Production Navy Sidebar */}
      <aside className={`sb-sidebar ${collapsed ? 'collapsed' : ''}`}>
        <div className="sb-brand">
          <div className="sb-brand-left">
            <div className="sb-logo-badge">BM</div>
            {!collapsed && (
              <div>
                <div className="sb-brand-title">BI Migration</div>
                <div className="sb-brand-sub">Factory · Fabric → Databricks</div>
              </div>
            )}
          </div>
          <button
            className="sb-icon-ghost"
            onClick={() => setCollapsed((c) => !c)}
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          >
            {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </button>
        </div>

        <nav className="sb-nav">
          {!collapsed && <div className="sb-nav-section">Workspace</div>}
          <button className={`sb-nav-item ${activeTab === 'projects' ? 'active' : ''}`} onClick={() => setActiveTab('projects')}>
            <Boxes size={16} />
            {!collapsed && (
              <span style={{ flex: 1, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span>Projects</span>
                {projects.length > 0 && (
                  <span style={{ fontSize: 10.5, padding: '1px 6px', borderRadius: 99, background: 'rgba(255,255,255,0.12)' }}>
                    {projects.length}
                  </span>
                )}
              </span>
            )}
          </button>
          <button className={`sb-nav-item ${activeTab === 'wizard' ? 'active' : ''}`} onClick={startNewProject}>
            <PlusCircle size={16} />
            {!collapsed && <span>New Migration Project</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'workspaces' ? 'active' : ''}`} onClick={() => openWizardAt(2, 'workspaces')}>
            <Database size={16} />
            {!collapsed && <span>Connect &amp; Readiness</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'enterprise' ? 'active' : ''}`} onClick={() => setActiveTab('enterprise')}>
            <Network size={16} />
            {!collapsed && <span>Enterprise BI Overview</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'runs' ? 'active' : ''}`} onClick={() => setActiveTab('runs')}>
            <Layers size={16} />
            {!collapsed && (
              <span style={{ flex: 1, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span>Runs &amp; Batches</span>
                {runs.length > 0 && <span className="sb-dot ok" style={{ marginRight: 0 }} />}
              </span>
            )}
          </button>

          <div className="sb-nav-divider" />
          {!collapsed && <div className="sb-nav-section">Execution &amp; Governance</div>}

          <button className={`sb-nav-item ${activeTab === 'readiness' ? 'active' : ''}`} onClick={() => openWizardAt(3, 'readiness')}>
            <ClipboardList size={16} />
            {!collapsed && <span>Report Triage &amp; SQL</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'approvals' ? 'active' : ''}`} onClick={() => openWizardAt(4, 'approvals')}>
            <ShieldCheck size={16} />
            {!collapsed && <span>Plan &amp; Approval</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'handoff' ? 'active' : ''}`} onClick={() => openWizardAt(5, 'handoff')}>
            <Sparkles size={16} />
            {!collapsed && <span>Genie Command Center</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'validation' ? 'active' : ''}`} onClick={() => openWizardAt(6, 'validation')}>
            <CheckCircle2 size={16} />
            {!collapsed && <span>BI-Truth &amp; Rollback</span>}
          </button>
        </nav>

        {/* Pinned Platform Health Card */}
        <div className="sb-sidebar-footer">
          <button
            className={`sb-nav-item ${activeTab === 'settings' ? 'active' : ''}`}
            onClick={() => {
              setActiveTab('settings');
              refreshAll();
            }}
          >
            <Settings size={16} />
            {!collapsed && <span>Accounts &amp; Vault</span>}
          </button>
          {!collapsed && (
            <div className="sb-conn-summary">
              <div style={{ fontSize: 10.5, fontWeight: 700, color: 'rgba(255,255,255,0.88)', marginBottom: 2 }}>
                Platform Health
              </div>
              <div className="sb-conn-row">
                <span>
                  <span className={`sb-dot ${hasFabric ? 'ok' : 'off'}`} />
                  Microsoft Fabric
                </span>
                <span className="sb-mono">{hasFabric ? 'Connected' : 'Not set'}</span>
              </div>
              <div className="sb-conn-row">
                <span>
                  <span className={`sb-dot ${hasDatabricks ? 'ok' : 'off'}`} />
                  Databricks UC
                </span>
                <span className="sb-mono">{hasDatabricks ? 'Ready' : 'Not set'}</span>
              </div>
              <div className="sb-conn-row">
                <span>
                  <span className={`sb-dot ${hasGenieCli ? 'ok' : 'off'}`} />
                  Genie Code CLI
                </span>
                <span className="sb-mono">{hasGenieCli ? 'Detected' : 'Browser'}</span>
              </div>
            </div>
          )}
        </div>
      </aside>

      {/* Main Viewport */}
      <div className="sb-main">
        <header className="sb-topbar">
          <div className="sb-topbar-left">
            <span className="sb-topbar-title">{topTitle[activeTab]}</span>
            <span className="sb-topbar-sep" />
            <span className="sb-active-label">Active Project:</span>
            <select
              className="sb-project-select"
              value={activeProject?.project_id || ''}
              onChange={(e) => {
                if (!e.target.value) {
                  startNewProject();
                  return;
                }
                const found = projects.find((p) => p.project_id === e.target.value) || null;
                setActiveProject(found);
              }}
            >
              <option value="">{projects.length === 0 ? 'No projects yet — create one' : '— New Project —'}</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>

          <div className="sb-topbar-right">
            {hasGenieCli && (
              <span className="sb-badge pass" style={{ height: 28, display: 'inline-flex', alignItems: 'center' }}>
                Genie CLI Ready ✓
              </span>
            )}
            <button className="sb-pill-btn" onClick={() => setDarkMode((d) => !d)} title="Toggle light / dark theme">
              {darkMode ? <Sun size={15} /> : <Moon size={15} />}
            </button>
            <button
              className="sb-pill-btn"
              style={
                activeTab === 'settings'
                  ? { borderColor: 'var(--sb-primary)', background: 'var(--sb-primary-soft)', color: 'var(--sb-primary)' }
                  : undefined
              }
              onClick={() => {
                setActiveTab('settings');
                refreshAll();
              }}
            >
              <Settings size={15} style={{ color: 'var(--sb-primary)' }} />
              <span>Accounts &amp; Settings</span>
            </button>
          </div>
        </header>

        <main className="sb-content">
          {['wizard', 'workspaces', 'readiness', 'approvals', 'handoff', 'validation'].includes(activeTab) && (
            <WizardView
              activeProject={activeProject}
              accounts={accounts}
              onRefreshAccounts={refreshAll}
              step={wizardStep}
              setStep={setWizardStep}
              onProjectCreated={(proj) => {
                setProjects((prev) => [proj, ...prev]);
                setActiveProject(proj);
              }}
              onProjectUpdated={(proj) => {
                setProjects((prev) => prev.map((p) => (p.project_id === proj.project_id ? proj : p)));
                setActiveProject(proj);
              }}
              onRunUpdated={() => refreshAll()}
              onOpenSettings={() => setActiveTab('settings')}
            />
          )}

          {activeTab === 'enterprise' && <EnterpriseOverview load={loadTenantOverview} />}

          {activeTab === 'settings' && (
            <SettingsPage
              accounts={accounts}
              audit={audit}
              health={health}
              onRefresh={refreshAll}
              onGoToWizard={() => openWizardAt(2, 'wizard')}
            />
          )}

          {/* Screen 1: Executive Projects Home */}
          {activeTab === 'projects' && (
            <>
              <div className="sb-page-header">
                <div>
                  <h1 className="sb-page-title">Migration Projects</h1>
                  <p className="sb-page-subtitle">
                    Track Fabric → Databricks migrations, shared Metric Views, live numeric parity, and 1-click recovery points.
                  </p>
                </div>
                <button className="sb-btn-primary" onClick={startNewProject}>
                  + New Migration Project
                </button>
              </div>

              {(() => {
                const liveDashboardsCount = runs.reduce(
                  (acc, r) =>
                    acc +
                    r.items.filter(
                      (i) => i.asset_type === 'report' && Boolean(i.target_object_id && /^[0-9a-f]{32}$/i.test(i.target_object_id))
                    ).length,
                  0
                );
                const completionPct = runs.length > 0 ? Math.round((completedRunsCount / runs.length) * 100) : 0;
                return (
                  <div className="sb-grid-kpi" style={{ gridTemplateColumns: 'repeat(5, 1fr)', marginBottom: 20 }}>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Active Projects</div>
                      <div className="sb-kpi-value">{projects.length}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                        {accounts.length} connected account{accounts.length === 1 ? '' : 's'}
                      </div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Reports Migrated</div>
                      <div className="sb-kpi-value">{totalReportsMigrated}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>
                        Across {runs.length} run{runs.length === 1 ? '' : 's'}
                      </div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Live Dashboards</div>
                      <div className="sb-kpi-value" style={{ color: 'var(--sb-success-text)' }}>{liveDashboardsCount}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--sb-success-text)', marginTop: 4 }}>Verified in Lakeview</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">UC Metric Views</div>
                      <div className="sb-kpi-value">{totalMetricViews}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>Governed KPI layer</div>
                    </div>
                    <div className="sb-kpi">
                      <div className="sb-kpi-label">Portfolio Completion</div>
                      <div className="sb-kpi-value">{completionPct}%</div>
                      <div className="sb-progress-track" style={{ marginTop: 8 }}>
                        <div className="sb-progress-fill" style={{ width: `${Math.max(completionPct, runs.length ? 8 : 0)}%` }} />
                      </div>
                    </div>
                  </div>
                );
              })()}

              <div className="sb-card">
                <div className="sb-card-header">
                  <div>
                    <h2 className="sb-card-title">Configured Workspaces</h2>
                    <p className="sb-page-subtitle">Select any project to resume triage, run Genie Code batches, or check live parity.</p>
                  </div>
                  <div style={{ position: 'relative', minWidth: 240 }}>
                    <Search size={14} style={{ position: 'absolute', left: 10, top: 10, color: 'var(--sb-text-muted)' }} />
                    <input
                      className="sb-input"
                      style={{ height: 34, paddingLeft: 32 }}
                      placeholder="Search projects or schemas…"
                      value={projectSearch}
                      onChange={(e) => setProjectSearch(e.target.value)}
                    />
                  </div>
                </div>

                {projects.length === 0 ? (
                  <div className="sb-empty">
                    <div className="sb-empty-title">No migration projects yet</div>
                    <p style={{ fontSize: 12.5 }}>Connect your Fabric and Databricks accounts, then launch the Migration Wizard.</p>
                    <button className="sb-btn-primary" onClick={startNewProject}>
                      Launch Migration Wizard →
                    </button>
                  </div>
                ) : (
                  <div className="sb-table-wrap">
                    <table className="sb-table">
                      <thead>
                        <tr>
                          <th>Project</th>
                          <th>Source → Target Lineage</th>
                          <th>Mode</th>
                          <th>Latest Run</th>
                          <th style={{ textAlign: 'right' }}>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredProjects.map((p) => {
                          const projRuns = runs.filter((r) => r.project_id === p.project_id);
                          const latest = projRuns[0];
                          const repCount = latest ? latest.items.filter((i) => i.asset_type === 'report').length : 0;
                          const doneCount = latest
                            ? latest.items.filter((i) => i.asset_type === 'report' && ['validated', 'promoted'].includes(i.state)).length
                            : 0;
                          const pct = repCount > 0 ? Math.round((doneCount / repCount) * 100) : latest ? 50 : 0;
                          return (
                            <tr
                              key={p.project_id}
                              style={{ cursor: 'pointer' }}
                              onClick={() => {
                                setActiveProject(p);
                                const targetStep = latest
                                  ? latest.state.includes('completed')
                                    ? 6
                                    : 5
                                  : 2;
                                const targetTab = latest
                                  ? latest.state.includes('completed')
                                    ? 'validation'
                                    : 'handoff'
                                  : 'workspaces';
                                openWizardAt(targetStep, targetTab);
                              }}
                            >
                              <td>
                                <div style={{ fontWeight: 700 }}>{p.name}</div>
                                <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)' }}>
                                  {projRuns.length} run{projRuns.length === 1 ? '' : 's'}
                                </div>
                              </td>
                              <td className="sb-mono" style={{ fontSize: 12 }}>
                                {p.source_workspace_name || 'Unset'} → {p.target_catalog && p.target_schema ? `${p.target_catalog}.${p.target_schema}` : '—'}
                              </td>
                              <td>
                                <span className={`sb-badge ${p.execution_mode === 'direct_automated' ? 'pass' : 'info'}`}>
                                  {p.execution_mode === 'direct_automated' ? 'Direct Automated' : 'Genie Code'}
                                </span>
                              </td>
                              <td style={{ minWidth: 160 }}>
                                {latest ? (
                                  <div>
                                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, marginBottom: 4 }}>
                                      <span className={`sb-badge ${latest.state.includes('completed') ? 'pass' : 'info'}`}>
                                        {latest.state.replace(/_/g, ' ')}
                                      </span>
                                      <span className="sb-mono">{pct}%</span>
                                    </div>
                                    <div className="sb-progress-track">
                                      <div className={`sb-progress-fill ${pct === 100 ? 'ok' : ''}`} style={{ width: `${Math.max(10, pct)}%` }} />
                                    </div>
                                  </div>
                                ) : (
                                  <span style={{ fontSize: 12, color: 'var(--sb-text-muted)' }}>Not run yet</span>
                                )}
                              </td>
                              <td style={{ textAlign: 'right' }} onClick={(e) => e.stopPropagation()}>
                                <div style={{ display: 'inline-flex', gap: 8 }}>
                                  <button
                                    className="sb-btn-primary"
                                    style={{ height: 30, fontSize: 12 }}
                                    onClick={() => {
                                      setActiveProject(p);
                                      const targetStep = latest
                                        ? latest.state.includes('completed')
                                          ? 6
                                          : 5
                                        : 2;
                                      const targetTab = latest
                                        ? latest.state.includes('completed')
                                          ? 'validation'
                                          : 'handoff'
                                        : 'workspaces';
                                      openWizardAt(targetStep, targetTab);
                                    }}
                                  >
                                    {latest ? 'Open Project →' : 'Configure →'}
                                  </button>
                                  <button
                                    className="sb-btn-secondary"
                                    style={{ height: 30, fontSize: 12, color: 'var(--sb-danger-text)' }}
                                    onClick={() => setPendingDeleteProject(p)}
                                    title="Delete project and local staged files"
                                  >
                                    <Trash2 size={13} />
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
            </>
          )}

          {activeTab === 'runs' && (
            <div className="sb-card">
              <div className="sb-card-header">
                <div>
                  <h2 className="sb-card-title">Runs &amp; Parallel Batches</h2>
                  <p className="sb-page-subtitle">Live history of staged Genie Code runs and direct deployments.</p>
                </div>
                <button className="sb-btn-secondary" onClick={refreshAll}>Refresh</button>
              </div>
              {runs.length === 0 ? (
                <div className="sb-empty">
                  <div className="sb-empty-title">No migration runs yet</div>
                  <p style={{ fontSize: 12.5 }}>Lock &amp; approve your migration plan in Step 4 to stage packages into Unity Catalog.</p>
                </div>
              ) : (
                <div className="sb-table-wrap">
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Run ID</th>
                        <th>Flow</th>
                        <th>Mode</th>
                        <th>Batches</th>
                        <th>Items</th>
                        <th>State</th>
                        <th style={{ textAlign: 'right' }}>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runs.map((r) => (
                        <tr key={r.run_id}>
                          <td className="sb-mono" style={{ fontWeight: 700 }}>{r.run_id}</td>
                          <td>
                            <span className="sb-badge info">
                              {r.batches.some((b) => b.wave === 1) ? 'Shared-Model' : 'Single-Pass'}
                            </span>
                          </td>
                          <td>{r.execution_mode ? <span className="sb-badge info">{r.execution_mode.label}</span> : '—'}</td>
                          <td>{r.batches.length} batch{r.batches.length === 1 ? '' : 'es'}</td>
                          <td>{r.items.length}</td>
                          <td>
                            <span className={`sb-badge ${r.state.includes('completed') ? 'pass' : r.state === 'failed' ? 'fail' : 'review'}`}>
                              {r.state.replace(/_/g, ' ')}
                            </span>
                          </td>
                          <td style={{ textAlign: 'right' }}>
                            <button
                              className="sb-btn-secondary"
                              onClick={() => {
                                const foundProj = projects.find((p) => p.project_id === r.project_id);
                                if (foundProj) setActiveProject(foundProj);
                                openWizardAt(r.state.includes('completed') ? 6 : 5, r.state.includes('completed') ? 'validation' : 'handoff');
                              }}
                            >
                              {r.state.includes('completed') ? 'Open Verification →' : 'Open Command Center →'}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </main>
      </div>

      {/* Confirmation Modal before Project Deletion */}
      {pendingDeleteProject && (
        <div className="sb-modal-backdrop" onClick={() => setPendingDeleteProject(null)}>
          <div className="sb-modal" onClick={(e) => e.stopPropagation()}>
            <h3 style={{ margin: '0 0 8px', fontSize: 16, fontWeight: 700 }}>Delete Migration Project?</h3>
            <p style={{ margin: '0 0 18px', fontSize: 13, color: 'var(--sb-text-secondary)' }}>
              This will permanently remove <strong>{pendingDeleteProject.name}</strong> and its local staged files. Dashboards already published in Databricks will not be touched.
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button className="sb-btn-secondary" onClick={() => setPendingDeleteProject(null)}>
                Cancel
              </button>
              <button
                className="sb-btn-primary"
                style={{ background: '#be123c' }}
                onClick={async () => {
                  const targetId = pendingDeleteProject.project_id;
                  setPendingDeleteProject(null);
                  await api.deleteProject(targetId);
                  if (activeProject?.project_id === targetId) setActiveProject(null);
                  await refreshAll();
                }}
              >
                <Trash2 size={14} /> Delete Project
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

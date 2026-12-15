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
  Settings,
  ShieldCheck,
  Sparkles,
  Sun,
  Trash2,
} from 'lucide-react';
import { api } from './api';
import { SettingsPage } from './components/SettingsPage';
import { WizardView } from './components/WizardView';
import type { AuditEventRecord, MigrationProject, MigrationRunRecord, PlatformAccount } from './types';

type NavTab =
  | 'wizard'
  | 'projects'
  | 'runs'
  | 'handoff'
  | 'approvals'
  | 'workspaces'
  | 'readiness'
  | 'validation'
  | 'settings';

export default function App() {
  const [collapsed, setCollapsed] = useState(false);
  const [darkMode, setDarkMode] = useState(false);
  const [activeTab, setActiveTab] = useState<NavTab>('wizard');
  const [wizardStep, setWizardStep] = useState(1);

  const [accounts, setAccounts] = useState<PlatformAccount[]>([]);
  const [projects, setProjects] = useState<MigrationProject[]>([]);
  const [activeProject, setActiveProject] = useState<MigrationProject | null>(null);
  const [runs, setRuns] = useState<MigrationRunRecord[]>([]);
  const [audit, setAudit] = useState<AuditEventRecord[]>([]);
  const [health, setHealth] = useState<{
    status: string;
    env: string;
    allow_self_approval: boolean;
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

  const hasFabric = accounts.some((a) => a.plugin_id === 'fabric' || a.plugin_id === 'fabric_git');
  const hasDatabricks = accounts.some((a) => a.plugin_id === 'databricks');

  const topTitle: Record<NavTab, string> = {
    projects: 'Projects',
    wizard: 'New Sync Wizard',
    workspaces: 'Workspaces Setup',
    readiness: 'Clean-Data & Mapping',
    approvals: 'Manifest & Approval',
    handoff: 'Genie /importBI',
    runs: 'Runs & Queue',
    validation: 'BI-Truth Suite',
    settings: 'Accounts & Settings',
  };

  return (
    <div className="sb-shell">
      {/* Exact SemaBridge Deep-Navy Sidebar (#212C4C) */}
      <aside className={`sb-sidebar ${collapsed ? 'collapsed' : ''}`}>
        <div className="sb-brand">
          <div className="sb-brand-left">
            <div className="sb-logo-badge">SB</div>
            {!collapsed && (
              <div>
                <div className="sb-brand-title">SemaBridge</div>
                <div className="sb-brand-sub">BI Migration Factory</div>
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
            {!collapsed && <span>Projects</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'wizard' ? 'active' : ''}`} onClick={() => openWizardAt(1, 'wizard')}>
            <PlusCircle size={16} />
            {!collapsed && <span>New Sync Wizard</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'workspaces' ? 'active' : ''}`} onClick={() => openWizardAt(2, 'workspaces')}>
            <Database size={16} />
            {!collapsed && <span>Workspaces</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'runs' ? 'active' : ''}`} onClick={() => setActiveTab('runs')}>
            <Layers size={16} />
            {!collapsed && <span>Runs &amp; Queue</span>}
          </button>

          <div className="sb-nav-divider" />
          {!collapsed && <div className="sb-nav-section">Migration Factory</div>}

          <button className={`sb-nav-item ${activeTab === 'readiness' ? 'active' : ''}`} onClick={() => openWizardAt(3, 'readiness')}>
            <ClipboardList size={16} />
            {!collapsed && <span>Clean-Data &amp; Mapping</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'approvals' ? 'active' : ''}`} onClick={() => openWizardAt(4, 'approvals')}>
            <ShieldCheck size={16} />
            {!collapsed && <span>Manifest &amp; Approval</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'handoff' ? 'active' : ''}`} onClick={() => openWizardAt(5, 'handoff')}>
            <Sparkles size={16} />
            {!collapsed && <span>Genie /importBI</span>}
          </button>
          <button className={`sb-nav-item ${activeTab === 'validation' ? 'active' : ''}`} onClick={() => openWizardAt(6, 'validation')}>
            <CheckCircle2 size={16} />
            {!collapsed && <span>BI-Truth Suite</span>}
          </button>
        </nav>

        {/* Pinned Bottom Account Settings + Connection Health (Exact SemaBridge AppShell Pattern) */}
        <div className="sb-sidebar-footer">
          <button
            className={`sb-nav-item ${activeTab === 'settings' ? 'active' : ''}`}
            onClick={() => {
              setActiveTab('settings');
              refreshAll();
            }}
          >
            <Settings size={16} />
            {!collapsed && <span>Settings &amp; Accounts</span>}
          </button>
          {!collapsed && (
            <div className="sb-conn-summary">
              <div className="sb-conn-row">
                <span>
                  <span className={`sb-dot ${hasFabric ? 'ok' : 'off'}`} />
                  Fabric Source
                </span>
                <span className="sb-mono">{hasFabric ? 'Ready' : 'Not set'}</span>
              </div>
              <div className="sb-conn-row">
                <span>
                  <span className={`sb-dot ${hasDatabricks ? 'ok' : 'off'}`} />
                  Databricks
                </span>
                <span className="sb-mono">{hasDatabricks ? 'Ready' : 'Not set'}</span>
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
                const found = projects.find((p) => p.project_id === e.target.value) || null;
                setActiveProject(found);
              }}
            >
              {projects.length === 0 ? (
                <option value="">No projects yet — create one in Wizard</option>
              ) : (
                projects.map((p) => (
                  <option key={p.project_id} value={p.project_id}>
                    {p.name}
                  </option>
                ))
              )}
            </select>
          </div>

          <div className="sb-topbar-right">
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

          {activeTab === 'settings' && (
            <SettingsPage
              accounts={accounts}
              audit={audit}
              health={health}
              onRefresh={refreshAll}
              onGoToWizard={() => openWizardAt(2, 'wizard')}
            />
          )}

          {activeTab === 'projects' && (
            <div className="sb-card">
              <div className="sb-card-header">
                <h2 className="sb-card-title">Migration Projects</h2>
                <button className="sb-btn-primary" onClick={() => openWizardAt(1, 'wizard')}>
                  + New Migration Project
                </button>
              </div>
              {projects.length === 0 ? (
                <div className="sb-empty">
                  <div className="sb-empty-title">No migration projects yet</div>
                  <p style={{ fontSize: 12.5 }}>Connect your Fabric and Databricks accounts, then launch the New Sync Wizard.</p>
                  <button className="sb-btn-primary" onClick={() => openWizardAt(1, 'wizard')}>
                    Launch Migration Wizard →
                  </button>
                </div>
              ) : (
                <div className="sb-table-wrap">
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Project Name</th>
                        <th>Execution Mode</th>
                        <th>Source Workspace</th>
                        <th>Target Catalog.Schema</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {projects.map((p) => (
                        <tr key={p.project_id}>
                          <td style={{ fontWeight: 600 }}>{p.name}</td>
                          <td>
                            <span className={`sb-badge ${p.execution_mode === 'direct_automated' ? 'pass' : 'info'}`}>
                              {p.execution_mode === 'direct_automated' ? 'Direct Automated' : 'Genie Two-Wave'}
                            </span>
                          </td>
                          <td>{p.source_workspace_name || 'Not configured'}</td>
                          <td className="sb-mono">{p.target_catalog && p.target_schema ? `${p.target_catalog}.${p.target_schema}` : '—'}</td>
                          <td>
                            <div style={{ display: 'flex', gap: 8 }}>
                              <button
                                className="sb-btn-secondary"
                                onClick={() => {
                                  setActiveProject(p);
                                  openWizardAt(2, 'wizard');
                                }}
                              >
                                Open
                              </button>
                              <button
                                className="sb-btn-secondary"
                                style={{ color: 'var(--sb-danger-text)' }}
                                onClick={async () => {
                                  await api.deleteProject(p.project_id);
                                  if (activeProject?.project_id === p.project_id) setActiveProject(null);
                                  await refreshAll();
                                }}
                                title="Delete project and all local staged/exported files"
                              >
                                <Trash2 size={13} /> Delete
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {activeTab === 'runs' && (
            <div className="sb-card">
              <div className="sb-card-header">
                <h2 className="sb-card-title">Runs &amp; Queue</h2>
                <button className="sb-btn-secondary" onClick={refreshAll}>Refresh</button>
              </div>
              {runs.length === 0 ? (
                <div className="sb-empty">
                  <div className="sb-empty-title">No migration runs yet</div>
                  <p style={{ fontSize: 12.5 }}>Approve a manifest in Step 4 to stage Wave 1 artifacts into Unity Catalog.</p>
                </div>
              ) : (
                <div className="sb-table-wrap">
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Run ID</th>
                        <th>Wave</th>
                        <th>State</th>
                        <th>Items</th>
                        <th>Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runs.map((r) => (
                        <tr key={r.run_id}>
                          <td className="sb-mono" style={{ fontWeight: 600 }}>{r.run_id}</td>
                          <td>Wave {r.current_wave}</td>
                          <td><span className={`sb-badge ${r.state.includes('completed') ? 'pass' : 'review'}`}>{r.state}</span></td>
                          <td>{r.items.length}</td>
                          <td>
                            <button className="sb-btn-secondary" onClick={() => openWizardAt(5, 'handoff')}>
                              Open Hand-off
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
    </div>
  );
}

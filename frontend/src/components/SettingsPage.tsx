import React, { useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Edit3,
  KeyRound,
  Plug,
  PlugZap,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sliders,
  Trash2,
  XCircle,
} from 'lucide-react';
import { api } from '../api';
import { FabricDeviceLoginButton } from './FabricDeviceLoginButton';
import type { AuditEventRecord, PlatformAccount } from '../types';

const PLUGIN_PRESETS: Record<
  'fabric' | 'fabric_git' | 'databricks',
  {
    label: string;
    badge: string;
    authModes: string[];
    configFields: { key: string; label: string; placeholder: string }[];
    secretFields: { key: string; label: string; placeholder: string }[];
  }
> = {
  fabric: {
    label: 'Microsoft Fabric / Power BI Service',
    badge: 'FABRIC / PBI',
    authModes: ['service_principal', 'oauth'],
    configFields: [
      { key: 'tenant_id', label: 'Entra Tenant ID', placeholder: '00000000-0000-0000-0000-000000000000' },
      { key: 'client_id', label: 'App Registration Client ID', placeholder: 'app-client-guid' },
      { key: 'workspace_id', label: 'Default Workspace ID (optional)', placeholder: 'workspace-guid' },
    ],
    secretFields: [
      { key: 'client_secret', label: 'Service Principal Client Secret (Secret VALUE, not Secret ID)', placeholder: 'Paste Entra Secret Value' },
      { key: 'access_token', label: 'Delegated Bearer Token (optional)', placeholder: 'eyJ0eXAi...' },
    ],
  },
  fabric_git: {
    label: 'Fabric Git Mirror (Read-Only · PBIP)',
    badge: 'FABRIC GIT',
    authModes: ['local_path', 'pat'],
    configFields: [
      { key: 'local_repo_path', label: 'Local Git Clone Path', placeholder: '/path/to/fabric-pbip-repo' },
      { key: 'repo_url', label: 'Git Repository URL (optional)', placeholder: 'https://dev.azure.com/org/proj/_git/bi' },
      { key: 'branch', label: 'Branch', placeholder: 'main' },
    ],
    secretFields: [{ key: 'git_token', label: 'Read-Only Git PAT (optional)', placeholder: 'ghp_... or azdo pat' }],
  },
  databricks: {
    label: 'Databricks Unity Catalog & AI/BI Workspace',
    badge: 'DATABRICKS',
    authModes: ['pat', 'oauth_m2m'],
    configFields: [
      { key: 'host', label: 'Workspace Host', placeholder: 'adb-1234567890.12.azuredatabricks.net' },
      { key: 'http_path', label: 'SQL Warehouse HTTP Path', placeholder: '/sql/1.0/warehouses/abc123' },
      { key: 'catalog', label: 'Default Unity Catalog', placeholder: 'main' },
      { key: 'schema', label: 'Default Migration Schema', placeholder: 'bi_migrated' },
      { key: 'staging_volume', label: 'UC Staging Volume Path', placeholder: '/Volumes/main/bi_migrated/staging' },
      { key: 'client_id', label: 'OAuth M2M Client ID (optional)', placeholder: 'service-principal-id' },
    ],
    secretFields: [
      { key: 'access_token', label: 'Personal Access Token (dapi...)', placeholder: 'dapi...' },
      { key: 'client_secret', label: 'OAuth M2M Client Secret (optional)', placeholder: 'dose...' },
    ],
  },
};

interface SettingsPageProps {
  accounts: PlatformAccount[];
  audit: AuditEventRecord[];
  health: {
    status: string;
    env: string;
    allow_self_approval: boolean;
    quotas: Record<string, { used: number; limit: number }>;
  } | null;
  onRefresh: () => Promise<void>;
  onGoToWizard: () => void;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({
  accounts,
  audit,
  health,
  onRefresh,
  onGoToWizard,
}) => {
  const [tab, setTab] = useState<'connections' | 'governance' | 'audit'>('connections');
  const [editingId, setEditingId] = useState('');
  const [pluginId, setPluginId] = useState<'fabric' | 'fabric_git' | 'databricks'>('fabric');
  const [name, setName] = useState('');
  const [authMode, setAuthMode] = useState('service_principal');
  const [config, setConfig] = useState<Record<string, string>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const preset = PLUGIN_PRESETS[pluginId];

  function switchPlugin(next: 'fabric' | 'fabric_git' | 'databricks') {
    setPluginId(next);
    setAuthMode(PLUGIN_PRESETS[next].authModes[0]);
    setConfig({});
    setSecrets({});
    setEditingId('');
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    setNotice('');
    try {
      const cleanSecrets = Object.fromEntries(Object.entries(secrets).filter(([, v]) => v.trim() !== ''));
      await api.saveAccount({
        account_id: editingId,
        name: name.trim() || `${preset.badge} Account`,
        plugin_id: pluginId,
        auth_mode: authMode,
        config,
        secrets: cleanSecrets,
      });
      setEditingId('');
      setName('');
      setConfig({});
      setSecrets({});
      setNotice('Account saved and credentials encrypted with Fernet Vault.');
      await onRefresh();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save account');
    }
  }

  async function handleTest(accountId: string) {
    setBusyId(accountId);
    setError('');
    setNotice('');
    try {
      const res = await api.testAccount(accountId);
      if (res.status === 'connected') setNotice(`CONNECTED: ${res.message}`);
      else setError(`CONNECTION FAILED: ${res.message}`);
      await onRefresh();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Connection test failed');
    } finally {
      setBusyId('');
    }
  }

  function handleEdit(acc: PlatformAccount) {
    setEditingId(acc.account_id);
    setPluginId(acc.plugin_id);
    setName(acc.name);
    setAuthMode(acc.auth_mode);
    setConfig({ ...acc.config });
    setSecrets({});
  }

  return (
    <div>
      <div className="sb-page-header">
        <div>
          <h1 className="sb-page-title">Accounts &amp; Workspace Settings</h1>
          <p className="sb-page-subtitle">
            Connect your live Microsoft Fabric / Power BI tenant and Databricks Unity Catalog workspace.
          </p>
        </div>

        <div className="sb-seg-tabs">
          {[
            { id: 'connections' as const, label: 'Connections', icon: Plug },
            { id: 'governance' as const, label: 'Governance', icon: Sliders },
            { id: 'audit' as const, label: 'Audit & Quotas', icon: Activity },
          ].map(({ id, label, icon: Icon }) => (
            <button key={id} type="button" onClick={() => setTab(id)} className={`sb-seg-tab ${tab === id ? 'active' : ''}`}>
              <Icon size={13} /> {label}
            </button>
          ))}
        </div>
      </div>

      {error && <div className="sb-alert error">{error}</div>}
      {notice && (
        <div className="sb-alert success">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <ShieldCheck size={16} /> {notice}
          </span>
          <button className="sb-btn-secondary" onClick={onGoToWizard}>
            Open Migration Wizard →
          </button>
        </div>
      )}

      {tab === 'connections' && (
        <>
          {/* Saved Accounts Vault */}
          <div className="sb-card">
            <div className="sb-card-header">
              <div>
                <h2 className="sb-card-title">Saved Platform Accounts ({accounts.length})</h2>
                <p className="sb-page-subtitle">
                  Credentials are encrypted at rest via Fernet Vault and injected per run.
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                <FabricDeviceLoginButton
                  onAuthenticated={async (acc) => {
                    setNotice(`Signed in to Microsoft Fabric as ${acc.config?.user || acc.name}.`);
                    await onRefresh();
                  }}
                />
                <button
                  type="button"
                  className="sb-btn-secondary"
                  onClick={async () => {
                    const res = await api.importEnvAccounts();
                    if (res.imported_count === 0) {
                      setError('No FABRIC_* or DATABRICKS_* environment variables found. Add an account manually below.');
                    } else {
                      setNotice(`Imported ${res.imported_count} account(s) from environment variables.`);
                      await onRefresh();
                    }
                  }}
                >
                  <RefreshCw size={13} /> Import from .env
                </button>
              </div>
            </div>

            {accounts.length === 0 ? (
              <div className="sb-empty">
                <KeyRound size={24} style={{ color: 'var(--sb-primary)' }} />
                <div className="sb-empty-title">No platform accounts connected yet</div>
                <div style={{ fontSize: 12.5, maxWidth: 460, margin: '0 auto' }}>
                  Click <strong>Sign in with Microsoft</strong> above or use the form below to connect your{' '}
                  <strong>Microsoft Fabric</strong> source and <strong>Databricks</strong> target workspace.
                </div>
              </div>
            ) : (
              <div className="sb-grid-2">
                {accounts.map((acc) => (
                  <div key={acc.account_id} className="sb-account-card">
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                      <div>
                        <div style={{ fontWeight: 700, fontSize: 13.5 }}>{acc.name}</div>
                        <div className="sb-mono" style={{ fontSize: 11, color: 'var(--sb-primary)', marginTop: 2 }}>
                          {acc.plugin_id.toUpperCase()} · {acc.auth_mode}
                        </div>
                      </div>
                      <span className={`sb-badge ${acc.last_test_status}`}>
                        {acc.last_test_status === 'connected' ? (
                          <CheckCircle2 size={12} />
                        ) : acc.last_test_status === 'failed' ? (
                          <XCircle size={12} />
                        ) : null}
                        {acc.last_test_status}
                      </span>
                    </div>

                    <div className="sb-mono" style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', lineHeight: 1.55 }}>
                      {Object.entries(acc.config)
                        .filter(([, v]) => v)
                        .slice(0, 4)
                        .map(([k, v]) => (
                          <div key={k}>
                            {k}: <span style={{ color: 'var(--sb-text-primary)' }}>{v}</span>
                          </div>
                        ))}
                      {Object.entries(acc.masked_secrets).map(([k, v]) => (
                        <div key={k}>
                          {k}: <span style={{ color: 'var(--sb-warn-text)' }}>{v}</span>
                        </div>
                      ))}
                    </div>

                    {acc.last_test_message && (
                      <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', borderTop: '1px solid var(--sb-border)', paddingTop: 8 }}>
                        {acc.last_test_message}
                      </div>
                    )}

                    <div style={{ display: 'flex', gap: 8, marginTop: 'auto', paddingTop: 4 }}>
                      <button
                        type="button"
                        className="sb-btn-secondary"
                        disabled={busyId === acc.account_id}
                        onClick={() => handleTest(acc.account_id)}
                      >
                        <PlugZap size={13} style={{ color: 'var(--sb-primary)' }} />
                        {busyId === acc.account_id ? 'Testing...' : 'Test Connection'}
                      </button>
                      <button type="button" className="sb-btn-secondary" onClick={() => handleEdit(acc)}>
                        <Edit3 size={13} /> Edit
                      </button>
                      <button
                        type="button"
                        className="sb-btn-secondary"
                        style={{ marginLeft: 'auto', color: 'var(--sb-danger-text)' }}
                        onClick={async () => {
                          await api.deleteAccount(acc.account_id);
                          await onRefresh();
                        }}
                        title={`Delete ${acc.name}`}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Add / Update Platform Connection Form */}
          <form className="sb-card" onSubmit={handleSave}>
            <div className="sb-card-header">
              <div>
                <div className="sb-section-tag">{editingId ? 'Edit Connection' : 'New Connection'}</div>
                <h2 className="sb-card-title">{preset.label}</h2>
              </div>

              <div className="sb-seg-tabs">
                {(['fabric', 'fabric_git', 'databricks'] as const).map((pid) => (
                  <button
                    key={pid}
                    type="button"
                    onClick={() => switchPlugin(pid)}
                    className={`sb-seg-tab ${pluginId === pid ? 'active' : ''}`}
                  >
                    {PLUGIN_PRESETS[pid].badge}
                  </button>
                ))}
              </div>
            </div>

            <div className="sb-grid-2" style={{ marginBottom: 14 }}>
              <div>
                <label className="sb-label">Connection Name</label>
                <input
                  className="sb-input"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={`e.g. Prod ${preset.badge}`}
                  required
                />
              </div>
              <div>
                <label className="sb-label">Authentication Mode</label>
                <select className="sb-select" value={authMode} onChange={(e) => setAuthMode(e.target.value)}>
                  {preset.authModes.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="sb-grid-2" style={{ marginBottom: 14 }}>
              {preset.configFields.map((f) => (
                <div key={f.key}>
                  <label className="sb-label">{f.label}</label>
                  <input
                    className="sb-input sb-mono"
                    value={config[f.key] || ''}
                    placeholder={f.placeholder}
                    onChange={(e) => setConfig((prev) => ({ ...prev, [f.key]: e.target.value }))}
                  />
                </div>
              ))}
            </div>

            <div className="sb-grid-2">
              {preset.secretFields.map((f) => (
                <div key={f.key}>
                  <label className="sb-label">{f.label}</label>
                  <input
                    type="password"
                    className="sb-input sb-mono"
                    value={secrets[f.key] || ''}
                    placeholder={editingId ? 'Leave blank to keep existing secret' : f.placeholder}
                    onChange={(e) => setSecrets((prev) => ({ ...prev, [f.key]: e.target.value }))}
                  />
                </div>
              ))}
            </div>

            <div className="sb-footer-actions">
              {editingId ? (
                <button
                  type="button"
                  className="sb-btn-secondary"
                  onClick={() => {
                    setEditingId('');
                    setName('');
                    setConfig({});
                    setSecrets({});
                  }}
                >
                  Cancel
                </button>
              ) : (
                <span style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                  After saving, click <strong>Test Connection</strong> to verify live access before creating a migration wave.
                </span>
              )}
              <button type="submit" className="sb-btn-primary">
                <Plus size={15} /> {editingId ? 'Update Account' : 'Save Account'}
              </button>
            </div>
          </form>
        </>
      )}

      {tab === 'governance' && (
        <div className="sb-card">
          <h2 className="sb-card-title" style={{ marginBottom: 16 }}>Governance &amp; Migration Controls</h2>
          <div className="sb-grid-3">
            <div className="sb-kpi">
              <div className="sb-kpi-label">Environment</div>
              <div className="sb-kpi-value">{health?.env?.toUpperCase() || 'DEV'}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Separation of Duties</div>
              <div className="sb-kpi-value" style={{ fontSize: 15 }}>
                {health?.allow_self_approval ? 'Dev (Self-Approve Allowed)' : 'Strict (Distinct Approver)'}
              </div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Approval Expiry</div>
              <div className="sb-kpi-value">7 Days</div>
            </div>
          </div>
        </div>
      )}

      {tab === 'audit' && (
        <div className="sb-card">
          <div className="sb-card-header">
            <h2 className="sb-card-title">Audit Trail ({audit.length} events)</h2>
            <button className="sb-btn-secondary" onClick={onRefresh}>Refresh</button>
          </div>
          {audit.length === 0 ? (
            <div className="sb-empty">No audit events recorded yet.</div>
          ) : (
            <div className="sb-table-wrap">
              <table className="sb-table">
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Resource</th>
                    <th>Correlation ID</th>
                  </tr>
                </thead>
                <tbody>
                  {audit.map((e) => (
                    <tr key={e.event_id}>
                      <td className="sb-mono">{new Date(e.occurred_at).toLocaleString()}</td>
                      <td>{e.actor}</td>
                      <td><span className="sb-badge info">{e.action}</span></td>
                      <td className="sb-mono">{e.resource_type}:{e.resource_id}</td>
                      <td className="sb-mono">{e.correlation_id}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

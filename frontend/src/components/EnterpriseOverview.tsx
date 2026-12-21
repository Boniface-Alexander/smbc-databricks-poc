import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, Building2, ChevronDown, ChevronRight, Database, FileBarChart, FolderOpen, Layers, RefreshCw } from 'lucide-react';

export interface TenantTotals {
  domains: number;
  workspaces: number;
  semanticModels: number;
  reports: number;
}

export interface TenantReport {
  id: string;
  name: string;
  reportType: string | null;
  workspaceId: string;
  workspaceName: string;
}

export interface TenantUnboundReport extends TenantReport {
  datasetId: string | null;
  datasetWorkspaceId: string | null;
}

export interface TenantSemanticModel {
  id: string;
  name: string;
  configuredBy: string | null;
  tablesCount: number | null;
  schemaRetrievalError: string | null;
  reports: TenantReport[];
  crossWorkspaceReports: TenantReport[];
}

export interface TenantWorkspace {
  id: string;
  name: string;
  type: string | null;
  state: string | null;
  reportCount: number;
  semanticModels: TenantSemanticModel[];
  unboundReports: TenantUnboundReport[];
}

export interface TenantDomain {
  id: string | null;
  name: string;
  parentDomainId: string | null;
  isUnassigned: boolean;
  totals: Omit<TenantTotals, 'domains'>;
  workspaces: TenantWorkspace[];
}

export interface TenantScanErrorInfo {
  code: string;
  message: string;
  httpStatus: number | null;
  endpoint: string;
  remediation: string[];
}

export interface TenantOverview {
  status: 'ok' | 'partial' | 'error';
  tenantId: string;
  scannedAt: string;
  error: TenantScanErrorInfo | null;
  notes: string[];
  totals: TenantTotals;
  domains: TenantDomain[];
}

interface EnterpriseOverviewProps {
  load: (signal: AbortSignal, refresh: boolean) => Promise<TenantOverview>;
}

const domainKey = (domain: TenantDomain): string => `d:${domain.id ?? 'unassigned'}`;

const Toggle: React.FC<{ open: boolean; onClick: () => void; label: string; children: React.ReactNode }> = ({ open, onClick, label, children }) => (
  <button
    type="button"
    onClick={onClick}
    aria-expanded={open}
    aria-label={`${open ? 'Collapse' : 'Expand'} ${label}`}
    style={{
      display: 'flex',
      alignItems: 'center',
      gap: 8,
      width: '100%',
      background: 'transparent',
      border: 'none',
      padding: '6px 4px',
      cursor: 'pointer',
      color: 'var(--sb-text-primary)',
      textAlign: 'left',
      fontSize: 13,
    }}
  >
    {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
    {children}
  </button>
);

const ReportRow: React.FC<{ report: TenantReport; showWorkspace?: boolean }> = ({ report, showWorkspace }) => (
  <li style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '3px 0', fontSize: 12.5 }}>
    <FileBarChart size={12} />
    <span>{report.name}</span>
    {report.reportType === 'PaginatedReport' && <span className="sb-badge info">Paginated</span>}
    {showWorkspace && <span className="sb-badge review">from {report.workspaceName}</span>}
  </li>
);

const ModelNode: React.FC<{ model: TenantSemanticModel; open: boolean; onToggle: () => void }> = ({ model, open, onToggle }) => {
  const usage = model.reports.length + model.crossWorkspaceReports.length;
  return (
    <div style={{ marginLeft: 22 }}>
      <Toggle open={open} onClick={onToggle} label={model.name}>
        <Database size={13} />
        <span style={{ fontWeight: 600 }}>{model.name}</span>
        <span className={`sb-badge ${usage > 1 ? 'pass' : usage === 0 ? 'retired' : 'info'}`}>
          {usage} report{usage === 1 ? '' : 's'}
        </span>
        {model.crossWorkspaceReports.length > 0 && (
          <span className="sb-badge review">{model.crossWorkspaceReports.length} cross-workspace</span>
        )}
        <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--sb-text-muted)' }}>
          {model.tablesCount !== null ? `${model.tablesCount} tables` : 'tables n/a'}
          {model.configuredBy ? ` · ${model.configuredBy}` : ''}
        </span>
      </Toggle>
      {open && (
        <div style={{ marginLeft: 30, paddingBottom: 6 }}>
          {model.schemaRetrievalError && (
            <div className="sb-badge review" style={{ whiteSpace: 'normal', marginBottom: 4 }}>
              Schema unavailable: {model.schemaRetrievalError}
            </div>
          )}
          {usage === 0 ? (
            <div style={{ fontSize: 12, color: 'var(--sb-text-muted)' }}>No reports use this semantic model.</div>
          ) : (
            <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
              {model.reports.map((r) => (
                <ReportRow key={r.id} report={r} />
              ))}
              {model.crossWorkspaceReports.map((r) => (
                <ReportRow key={r.id} report={r} showWorkspace />
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
};

const WorkspaceNode: React.FC<{
  workspace: TenantWorkspace;
  expanded: Set<string>;
  toggle: (key: string) => void;
}> = ({ workspace, expanded, toggle }) => {
  const key = `w:${workspace.id}`;
  const open = expanded.has(key);
  return (
    <div style={{ marginLeft: 22, borderLeft: '1px solid var(--sb-border)', paddingLeft: 8 }}>
      <Toggle open={open} onClick={() => toggle(key)} label={workspace.name}>
        <FolderOpen size={13} />
        <span style={{ fontWeight: 600 }}>{workspace.name}</span>
        <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--sb-text-muted)' }}>
          {workspace.semanticModels.length} models · {workspace.reportCount} reports
        </span>
      </Toggle>
      {open && (
        <div style={{ paddingBottom: 6 }}>
          {workspace.semanticModels.length === 0 && workspace.unboundReports.length === 0 && (
            <div style={{ marginLeft: 30, fontSize: 12, color: 'var(--sb-text-muted)' }}>No semantic models or reports.</div>
          )}
          {workspace.semanticModels.map((m) => (
            <ModelNode key={m.id} model={m} open={expanded.has(`m:${m.id}`)} onToggle={() => toggle(`m:${m.id}`)} />
          ))}
          {workspace.unboundReports.length > 0 && (
            <div style={{ marginLeft: 30, marginTop: 4 }}>
              <div className="sb-kpi-label" style={{ marginBottom: 2 }}>
                Reports without a scanned semantic model (paginated or external)
              </div>
              <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
                {workspace.unboundReports.map((r) => (
                  <ReportRow key={r.id} report={r} />
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

function orderDomains(domains: TenantDomain[]): { domain: TenantDomain; depth: number }[] {
  const ids = new Set(domains.map((d) => d.id));
  const ordered: { domain: TenantDomain; depth: number }[] = [];
  const visit = (domain: TenantDomain, depth: number) => {
    ordered.push({ domain, depth });
    domains.filter((d) => d.parentDomainId && d.parentDomainId === domain.id).forEach((child) => visit(child, depth + 1));
  };
  domains.filter((d) => !d.parentDomainId || !ids.has(d.parentDomainId)).forEach((d) => visit(d, 0));
  return ordered;
}

export const EnterpriseOverview: React.FC<EnterpriseOverviewProps> = ({ load }) => {
  const [overview, setOverview] = useState<TenantOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [requestError, setRequestError] = useState('');
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const loadRef = useRef(load);
  loadRef.current = load;
  const abortRef = useRef<AbortController | null>(null);

  const run = useCallback(async (refresh: boolean) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setRequestError('');
    try {
      const next = await loadRef.current(controller.signal, refresh);
      if (controller.signal.aborted) return;
      setOverview(next);
      setExpanded(new Set(next.domains.length === 1 ? [domainKey(next.domains[0])] : []));
    } catch (err) {
      if (controller.signal.aborted) return;
      setRequestError(err instanceof Error ? err.message : 'Tenant scan request failed.');
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    run(false);
    return () => abortRef.current?.abort();
  }, [run]);

  const toggle = (key: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const expandAll = () => {
    if (!overview) return;
    const keys = new Set<string>();
    overview.domains.forEach((d) => {
      keys.add(domainKey(d));
      d.workspaces.forEach((w) => {
        keys.add(`w:${w.id}`);
        w.semanticModels.forEach((m) => keys.add(`m:${m.id}`));
      });
    });
    setExpanded(keys);
  };

  const totals = overview?.totals;
  const kpis: { label: string; value: number }[] = totals
    ? [
        { label: 'Business Domains', value: totals.domains },
        { label: 'Workspaces', value: totals.workspaces },
        { label: 'Unique Semantic Models', value: totals.semanticModels },
        { label: 'Reports', value: totals.reports },
      ]
    : [];

  return (
    <div className="sb-card">
      <div className="sb-card-header">
        <div>
          <div className="sb-section-tag">Tenant discovery</div>
          <h2 className="sb-card-title" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Building2 size={16} /> Enterprise BI Overview
          </h2>
          {overview && overview.status !== 'error' && (
            <div style={{ marginTop: 6, fontSize: 11.5, color: 'var(--sb-text-muted)' }}>
              {overview.tenantId ? <span className="sb-mono">{overview.tenantId}</span> : 'Tenant'} · scanned{' '}
              {new Date(overview.scannedAt).toLocaleString()}
              {overview.status === 'partial' && (
                <span className="sb-badge review" style={{ marginLeft: 6 }}>
                  Partial scan
                </span>
              )}
            </div>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {overview && overview.domains.length > 0 && (
            <>
              <button type="button" className="sb-btn-secondary" style={{ height: 32, fontSize: 12 }} onClick={expandAll}>
                Expand all
              </button>
              <button type="button" className="sb-btn-secondary" style={{ height: 32, fontSize: 12 }} onClick={() => setExpanded(new Set())}>
                Collapse all
              </button>
            </>
          )}
          <button type="button" className="sb-btn-primary" style={{ height: 32, fontSize: 12 }} disabled={loading} onClick={() => run(true)}>
            <RefreshCw size={12} className={loading ? 'sb-spin' : undefined} /> {loading ? 'Scanning tenant…' : 'Rescan tenant'}
          </button>
        </div>
      </div>

      {requestError && (
        <div className="sb-alert error" role="alert" style={{ marginBottom: 14 }}>
          {requestError}
        </div>
      )}

      {overview?.status === 'error' && overview.error && (
        <div className="sb-alert error" role="alert" style={{ marginBottom: 14 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700 }}>
            <AlertTriangle size={14} /> Tenant scan could not run
            {overview.error.httpStatus !== null && <span className="sb-badge fail">HTTP {overview.error.httpStatus}</span>}
          </div>
          <div style={{ marginTop: 6 }}>{overview.error.message}</div>
          {overview.error.remediation.length > 0 && (
            <ol style={{ margin: '8px 0 0', paddingLeft: 18 }}>
              {overview.error.remediation.map((step) => (
                <li key={step} style={{ marginBottom: 3 }}>
                  {step}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}

      {overview && overview.notes.length > 0 && (
        <div className="sb-avail-banner warn" role="status" style={{ marginBottom: 14 }}>
          {overview.notes.map((note) => (
            <div key={note}>{note}</div>
          ))}
        </div>
      )}

      {loading && !overview && (
        <div className="sb-empty">
          <div className="sb-empty-title">Scanning tenant…</div>
          <div>Admin scans are polled every 30–60 seconds, so large tenants can take several minutes.</div>
        </div>
      )}

      {overview && overview.status !== 'error' && (
        <>
          <div className="sb-grid-kpi" style={{ gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', marginBottom: 14 }}>
            {kpis.map((kpi) => (
              <div className="sb-kpi" key={kpi.label}>
                <div className="sb-kpi-label">{kpi.label}</div>
                <div className="sb-kpi-value">{kpi.value.toLocaleString()}</div>
              </div>
            ))}
          </div>

          {overview.domains.length === 0 ? (
            <div className="sb-empty">
              <div className="sb-empty-title">No workspaces found</div>
              <div>The scan returned no active shared workspaces for this tenant.</div>
            </div>
          ) : (
            <div>
              {orderDomains(overview.domains).map(({ domain, depth }) => {
                const key = domainKey(domain);
                const open = expanded.has(key);
                const parent = depth > 0 ? overview.domains.find((d) => d.id === domain.parentDomainId) : undefined;
                return (
                  <div key={key} className="sb-avail-table-card" style={{ marginLeft: depth * 22 }}>
                    <div className="sb-avail-table-head">
                      <Toggle open={open} onClick={() => toggle(key)} label={domain.name}>
                        <Layers size={14} />
                        <span style={{ fontWeight: 700 }}>{domain.name}</span>
                        {domain.isUnassigned && <span className="sb-badge retired">No domain</span>}
                        {parent && <span className="sb-badge info">Subdomain of {parent.name}</span>}
                        <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--sb-text-muted)' }}>
                          {domain.totals.workspaces} workspaces · {domain.totals.semanticModels} models · {domain.totals.reports} reports
                        </span>
                      </Toggle>
                    </div>
                    {open && (
                      <div style={{ padding: '6px 10px 10px' }}>
                        {domain.workspaces.length === 0 ? (
                          <div style={{ fontSize: 12, color: 'var(--sb-text-muted)', marginLeft: 22 }}>
                            No scanned workspaces are assigned to this domain.
                          </div>
                        ) : (
                          domain.workspaces.map((w) => <WorkspaceNode key={w.id} workspace={w} expanded={expanded} toggle={toggle} />)
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </>
      )}
    </div>
  );
};

export default EnterpriseOverview;

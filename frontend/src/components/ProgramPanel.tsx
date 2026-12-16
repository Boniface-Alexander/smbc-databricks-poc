import React, { useCallback, useEffect, useState } from 'react';
import { Download, Layers, Sparkles } from 'lucide-react';
import { api } from '../api';
import type { DiscoveredOption, GoldBuildPlan, MigrationProject, Portfolio, Verdict } from '../types';

interface ProgramPanelProps {
  project: MigrationProject;
  refreshKey: string;
  onProjectUpdated: (project: MigrationProject) => void;
  onReadinessChanged: () => void;
}

const VERDICT_BADGE: Record<Verdict, string> = { green: 'pass', amber: 'review', red: 'fail', unknown: 'info' };
const VERDICT_LABEL: Record<Verdict, string> = {
  green: 'Green · data ready',
  amber: 'Amber · Gold layer needed',
  red: 'Red · ETL first',
  unknown: 'Not classified',
};
const STATE_BADGE: Record<string, string> = {
  proposed: 'info',
  needs_attention: 'review',
  approved: 'info',
  applied: 'pass',
  failed: 'fail',
  rolled_back: 'review',
};
const STATUS_LABEL: Record<string, string> = {
  not_started: 'Not started',
  staged: 'Staged for Genie Code',
  migrated: 'Migrated',
  verified: 'Verified ✓',
  parity_failed: 'Parity failed',
  needs_review: 'Needs review',
  failed: 'Failed',
};

const csvCell = (value: string): string => `"${value.replace(/"/g, '""')}"`;

export const ProgramPanel: React.FC<ProgramPanelProps> = ({ project, refreshKey, onProjectUpdated, onReadinessChanged }) => {
  const [portfolio, setPortfolio] = useState<Portfolio | null>(null);
  const [plans, setPlans] = useState<GoldBuildPlan[]>([]);
  const [endpoints, setEndpoints] = useState<DiscoveredOption[]>([]);
  const [silver, setSilver] = useState(project.silver_locations.join(', '));
  const [bronze, setBronze] = useState(project.bronze_locations.join(', '));
  const [endpoint, setEndpoint] = useState(project.agent_model_endpoint);
  const [approver, setApprover] = useState('');
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const [openPlanId, setOpenPlanId] = useState<string | null>(null);

  const reload = useCallback(async () => {
    const [nextPortfolio, nextPlans] = await Promise.all([
      api.getPortfolio(project.project_id).catch(() => null),
      api.listGoldBuilds(project.project_id).catch(() => ({ plans: [] })),
    ]);
    setPortfolio(nextPortfolio);
    setPlans(nextPlans.plans);
  }, [project.project_id]);

  useEffect(() => {
    reload();
  }, [reload, refreshKey]);

  useEffect(() => {
    setSilver(project.silver_locations.join(', '));
    setBronze(project.bronze_locations.join(', '));
    setEndpoint(project.agent_model_endpoint);
    api
      .listModelEndpoints(project.project_id)
      .then((res) => setEndpoints(res.endpoints))
      .catch(() => setEndpoints([]));
  }, [project.project_id, project.silver_locations, project.bronze_locations, project.agent_model_endpoint]);

  const run = async (label: string, action: () => Promise<string>) => {
    setBusy(label);
    setMessage('');
    try {
      setMessage(await action());
      await reload();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Request failed.');
    } finally {
      setBusy('');
    }
  };

  const saveLayers = () =>
    run('layers', async () => {
      const updated = await api.updateProject(project.project_id, {
        silver_locations: silver,
        bronze_locations: bronze,
        agent_model_endpoint: endpoint,
      });
      onProjectUpdated(updated);
      return 'Saved. Re-run the readiness scan to classify reports as Green, Amber or Red.';
    });

  const downloadEtlChecklist = () => {
    if (!portfolio) return;
    const rows = [
      ['source_table', 'columns', 'reports_unlocked', 'reports'].join(','),
      ...portfolio.etl_checklist.map((row) =>
        [csvCell(row.pbi_table), csvCell(row.columns.join('; ')), String(row.reports.length), csvCell(row.reports.join('; '))].join(',')
      ),
    ];
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([rows.join('\n')], { type: 'text/csv' }));
    link.download = `etl_checklist_${project.project_id}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  };

  const summary = portfolio?.summary;

  return (
    <div className="sb-card" style={{ marginBottom: 16 }}>
      <div className="sb-card-header">
        <h2 className="sb-card-title">
          <Layers size={16} /> Program Portfolio · Readiness Triage &amp; Waves
        </h2>
      </div>

      <div className="sb-grid-3" style={{ marginBottom: 12 }}>
        <div>
          <label className="sb-label" htmlFor="silver-locations">Silver locations (catalog or catalog.schema, comma-separated)</label>
          <input id="silver-locations" className="sb-input" value={silver} onChange={(e) => setSilver(e.target.value)} placeholder="prod_silver.sales" />
        </div>
        <div>
          <label className="sb-label" htmlFor="bronze-locations">Bronze locations</label>
          <input id="bronze-locations" className="sb-input" value={bronze} onChange={(e) => setBronze(e.target.value)} placeholder="prod_bronze" />
        </div>
        <div>
          <label className="sb-label" htmlFor="agent-endpoint">Agent Migrator IQ model endpoint</label>
          <select id="agent-endpoint" className="sb-select" value={endpoint} onChange={(e) => setEndpoint(e.target.value)}>
            <option value="">None — rename and cast rules only</option>
            {endpoint && !endpoints.some((opt) => opt.value === endpoint) && <option value={endpoint}>{endpoint}</option>}
            {endpoints.map((opt) => (
              <option key={opt.value} value={opt.value}>{opt.label}</option>
            ))}
          </select>
        </div>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
        <button type="button" className="sb-btn-secondary" style={{ height: 32, fontSize: 12 }} disabled={busy !== ''} onClick={saveLayers}>
          {busy === 'layers' ? 'Saving…' : 'Save data layers'}
        </button>
        <button
          type="button"
          className="sb-btn-secondary"
          style={{ height: 32, fontSize: 12 }}
          disabled={busy !== ''}
          onClick={() =>
            run('usage', async () => {
              const res = await api.syncUsage(project.project_id);
              onReadinessChanged();
              return `Usage synced: ${res.view_events} view event(s) across ${res.reports_with_views} report(s) in the last 28 days.`;
            })
          }
        >
          {busy === 'usage' ? 'Reading viewer activity…' : 'Sync Power BI usage (find unused reports)'}
        </button>
      </div>
      {message && (
        <div className="sb-avail-banner warn" role="status" style={{ marginBottom: 12 }}>
          {message}
        </div>
      )}

      {summary && summary.total > 0 ? (
        <>
          <div className="sb-grid-kpi" style={{ marginBottom: 12 }}>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Green · migrate now</div>
              <div className="sb-kpi-value" style={{ color: 'var(--sb-success-text)' }}>{summary.green}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Amber · Gold layer needed</div>
              <div className="sb-kpi-value" style={{ color: 'var(--sb-warn-text)' }}>{summary.amber}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Red · ETL first</div>
              <div className="sb-kpi-value">{summary.red}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Migrated / Verified</div>
              <div className="sb-kpi-value">{summary.migrated} / {summary.verified}</div>
            </div>
          </div>
          {!portfolio.medallion_configured && summary.unknown > 0 && (
            <div className="sb-avail-banner warn" style={{ marginBottom: 12 }}>
              {summary.unknown} report(s) are not classified. Set the Silver and Bronze locations above and re-run the readiness scan.
            </div>
          )}

          {portfolio.waves.map((wave) => (
            <div key={String(wave.wave)} style={{ marginBottom: 12 }}>
              <strong style={{ fontSize: 12.5 }}>{wave.label} ({wave.reports.length})</strong>
              {wave.reports.length > 0 && (
                <div className="sb-table-wrap" style={{ marginTop: 6 }}>
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Report</th>
                        <th>Verdict</th>
                        <th>Gaps</th>
                        <th>Migration status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {wave.reports.map((report) => (
                        <tr key={report.report_id}>
                          <td>{report.report_name}</td>
                          <td>
                            <span className={`sb-badge ${VERDICT_BADGE[report.verdict]}`}>{VERDICT_LABEL[report.verdict]}</span>
                          </td>
                          <td>
                            {report.missing_tables} table(s), {report.missing_columns} column(s)
                            {report.flag_count > 0 ? ` · ${report.flag_count} flag(s)` : ''}
                          </td>
                          <td>{STATUS_LABEL[report.migration_status] || report.migration_status}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ))}

          {portfolio.etl_checklist.length > 0 && (
            <div style={{ marginBottom: 12 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                <strong style={{ fontSize: 12.5 }}>ETL checklist for Data Engineering ({portfolio.etl_checklist.length} source table(s))</strong>
                <button type="button" className="sb-btn-secondary" style={{ height: 28, fontSize: 11.5 }} onClick={downloadEtlChecklist}>
                  <Download size={12} /> Download CSV
                </button>
              </div>
              <div className="sb-table-wrap" style={{ marginTop: 6 }}>
                <table className="sb-table">
                  <thead>
                    <tr>
                      <th>Source table to ingest</th>
                      <th>Columns needed</th>
                      <th>Reports unlocked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {portfolio.etl_checklist.map((row) => (
                      <tr key={row.pbi_table}>
                        <td className="sb-mono">{row.pbi_table}</td>
                        <td>{row.columns.join(', ')}</td>
                        <td>{row.reports.length}: {row.reports.join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {(portfolio.amber_groups.length > 0 || plans.length > 0) && (
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 12.5 }}>
                  <Sparkles size={13} /> Agent Migrator IQ · Gold layer builds
                </strong>
                <button
                  type="button"
                  className="sb-btn-primary"
                  style={{ height: 30, fontSize: 12 }}
                  disabled={busy !== '' || portfolio.amber_groups.length === 0}
                  onClick={() =>
                    run('propose', async () => {
                      const res = await api.proposeGoldBuilds(project.project_id);
                      return `Agent Migrator IQ proposed ${res.plans.length} Gold view(s). Review the SQL, then approve.`;
                    })
                  }
                >
                  {busy === 'propose' ? 'Planning Gold views…' : `Propose Gold builds (${portfolio.amber_groups.length} table(s))`}
                </button>
                <label className="sb-label" htmlFor="gold-approver" style={{ margin: 0 }}>Approver</label>
                <input
                  id="gold-approver"
                  className="sb-input"
                  style={{ width: 220, height: 30 }}
                  value={approver}
                  onChange={(e) => setApprover(e.target.value)}
                  placeholder="approver@company.com"
                />
              </div>
              {portfolio.amber_groups.length > 0 && (
                <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 6 }}>
                  Waiting for Gold: {portfolio.amber_groups.map((g) => `${g.pbi_table} (${g.reports.length} report(s), from ${g.base_layer})`).join(' · ')}
                </div>
              )}
              {plans.map((plan) => (
                <div key={plan.plan_id} className="sb-kpi" style={{ marginTop: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <strong className="sb-mono" style={{ fontSize: 12 }}>{plan.target_fqn}</strong>
                    <span className={`sb-badge ${STATE_BADGE[plan.state] || 'info'}`}>{plan.state.replace('_', ' ')}</span>
                    <span style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)' }}>
                      from {plan.base_layer} · unlocks {plan.reports.join(', ')}
                    </span>
                    <button
                      type="button"
                      className="sb-btn-secondary"
                      style={{ height: 26, fontSize: 11 }}
                      onClick={() => setOpenPlanId(openPlanId === plan.plan_id ? null : plan.plan_id)}
                    >
                      {openPlanId === plan.plan_id ? 'Hide SQL' : 'Review SQL'}
                    </button>
                    {plan.state === 'proposed' && (
                      <button
                        type="button"
                        className="sb-btn-secondary"
                        style={{ height: 26, fontSize: 11 }}
                        disabled={busy !== '' || approver.trim() === ''}
                        onClick={() =>
                          run(plan.plan_id, async () => {
                            await api.approveGoldBuild(plan.plan_id, approver.trim());
                            return `Approved ${plan.target_fqn}. It can now be created in Databricks.`;
                          })
                        }
                      >
                        Approve
                      </button>
                    )}
                    {plan.state === 'approved' && (
                      <button
                        type="button"
                        className="sb-btn-primary"
                        style={{ height: 26, fontSize: 11 }}
                        disabled={busy !== ''}
                        onClick={() =>
                          run(plan.plan_id, async () => {
                            const res = await api.applyGoldBuild(plan.plan_id);
                            onReadinessChanged();
                            const verdicts = Object.entries(res.verdicts).map(([name, verdict]) => `${name}: ${verdict}`);
                            return res.plan.state === 'applied'
                              ? `Created ${plan.target_fqn}. Re-validated — ${verdicts.join(', ')}.`
                              : `Databricks rejected the build: ${res.plan.error || 'unknown error'}`;
                          })
                        }
                      >
                        Create in Databricks &amp; re-validate
                      </button>
                    )}
                    {plan.state === 'applied' && (
                      <button
                        type="button"
                        className="sb-btn-secondary"
                        style={{ height: 26, fontSize: 11 }}
                        disabled={busy !== ''}
                        onClick={() =>
                          run(plan.plan_id, async () => {
                            await api.rollbackGoldBuild(plan.plan_id);
                            onReadinessChanged();
                            return `Rolled back ${plan.target_fqn}.`;
                          })
                        }
                      >
                        Roll back
                      </button>
                    )}
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)', marginTop: 4 }}>{plan.validation_message}</div>
                  {plan.unresolved.length > 0 && (
                    <ul style={{ margin: '4px 0 0 18px', padding: 0, fontSize: 11.5 }}>
                      {plan.unresolved.map((column) => (
                        <li key={column.name}>
                          <strong>{column.name}</strong> could not be derived: {column.reason}
                        </li>
                      ))}
                    </ul>
                  )}
                  {openPlanId === plan.plan_id && (
                    <pre className="sb-mono" style={{ fontSize: 11, whiteSpace: 'pre-wrap', marginTop: 6 }}>
                      {plan.ddl_sql || 'No SQL was generated.'}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      ) : (
        <div style={{ fontSize: 11.5, color: 'var(--sb-text-secondary)' }}>
          Run the readiness scan to give every report a Green, Amber or Red verdict and place it in a wave.
        </div>
      )}
    </div>
  );
};

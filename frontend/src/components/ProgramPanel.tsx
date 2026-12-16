import React, { useCallback, useEffect, useState } from 'react';
import { Download, Layers, RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { MigrationProject, Portfolio, Verdict } from '../types';
// Agent Migrator IQ types kept commented out (handled by a separate dedicated tool)
// import type { DiscoveredOption, GoldBuildPlan } from '../types';

interface ProgramPanelProps {
  project: MigrationProject;
  refreshKey: string;
  onProjectUpdated: (project: MigrationProject) => void;
  onReadinessChanged: () => void;
  onEditLayers?: () => void;
}

const VERDICT_BADGE: Record<Verdict, string> = { green: 'pass', amber: 'review', red: 'fail', unknown: 'info' };
const VERDICT_LABEL: Record<Verdict, string> = {
  green: 'Green · data ready',
  amber: 'Amber · Gold layer needed',
  red: 'Red · ETL first',
  unknown: 'Not classified',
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

export const ProgramPanel: React.FC<ProgramPanelProps> = ({
  project,
  refreshKey,
  onReadinessChanged,
  onEditLayers,
}) => {
  const [portfolio, setPortfolio] = useState<Portfolio | null>(null);
  const [busy, setBusy] = useState('');
  const [banner, setBanner] = useState<{ kind: 'ok' | 'warn' | 'err'; text: string } | null>(null);

  /*
   * Agent Migrator IQ state & controls — commented out because a separate tool handles Gold layer generation.
   * Backend endpoints (/gold-builds/*) remain intact if re-enabled in the future.
   *
   * const [plans, setPlans] = useState<GoldBuildPlan[]>([]);
   * const [endpoints, setEndpoints] = useState<DiscoveredOption[]>([]);
   * const [approver, setApprover] = useState('');
   * const [openPlanId, setOpenPlanId] = useState<string | null>(null);
   */

  const reload = useCallback(async () => {
    const nextPortfolio = await api.getPortfolio(project.project_id).catch(() => null);
    setPortfolio(nextPortfolio);
  }, [project.project_id]);

  useEffect(() => {
    reload();
  }, [reload, refreshKey]);

  const run = async (label: string, action: () => Promise<{ kind: 'ok' | 'warn'; text: string }>) => {
    setBusy(label);
    setBanner(null);
    try {
      const outcome = await action();
      setBanner(outcome);
      await reload();
    } catch (err) {
      setBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Request failed.' });
    } finally {
      setBusy('');
    }
  };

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
    setBanner({ kind: 'ok', text: `Downloaded etl_checklist_${project.project_id}.csv for Data Engineering.` });
  };

  const downloadAmberHandoff = () => {
    if (!portfolio) return;
    const rows = [
      ['pbi_table', 'base_layer', 'base_table', 'reports_unlocked', 'reports'].join(','),
      ...portfolio.amber_groups.map((g) =>
        [
          csvCell(g.pbi_table),
          csvCell(g.base_layer || ''),
          csvCell(g.base_table || ''),
          String(g.reports.length),
          csvCell(g.reports.join('; ')),
        ].join(',')
      ),
    ];
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([rows.join('\n')], { type: 'text/csv' }));
    link.download = `amber_gold_handoff_${project.project_id}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
    setBanner({ kind: 'ok', text: `Downloaded amber_gold_handoff_${project.project_id}.csv for external Agent Migrator IQ.` });
  };

  const summary = portfolio?.summary;

  return (
    <div className="sb-card" style={{ marginBottom: 16 }}>
      <div className="sb-card-header" style={{ flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 className="sb-card-title" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <Layers size={16} /> Medallion Triage, Waves &amp; ETL Handoff
          </h2>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 6, alignItems: 'center', fontSize: 11.5 }}>
            <span className="sb-badge pass">
              Gold: {project.target_catalog}.{project.target_schema}
            </span>
            <span className={`sb-badge ${project.silver_locations.length > 0 ? 'info' : 'retired'}`}>
              Silver: {project.silver_locations.length > 0 ? project.silver_locations.join(', ') : 'Not set'}
            </span>
            <span className={`sb-badge ${project.bronze_locations.length > 0 ? 'info' : 'retired'}`}>
              Bronze: {project.bronze_locations.length > 0 ? project.bronze_locations.join(', ') : 'Not set'}
            </span>
            {onEditLayers && (
              <button
                type="button"
                className="sb-btn-secondary"
                style={{ height: 24, fontSize: 11, padding: '0 8px' }}
                onClick={onEditLayers}
              >
                Edit Medallion Layers (Step 2) →
              </button>
            )}
          </div>
        </div>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="sb-btn-secondary"
            style={{ height: 32, fontSize: 12 }}
            disabled={busy !== ''}
            onClick={() =>
              run('usage', async () => {
                const res = await api.syncUsage(project.project_id);
                onReadinessChanged();
                return {
                  kind: 'ok',
                  text: `Usage synced: ${res.view_events} view event(s) across ${res.reports_with_views} report(s) in the last 28 days.`,
                };
              })
            }
          >
            <RefreshCw size={12} /> {busy === 'usage' ? 'Reading viewer activity…' : 'Sync Power BI Usage'}
          </button>
        </div>
      </div>

      {/* Semantic Status Banner (Success / Warning / Error) */}
      {banner && (
        <div
          className={`sb-avail-banner ${banner.kind}`}
          role="status"
          style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}
        >
          <span>{banner.text}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700 }}
          >
            ✕
          </button>
        </div>
      )}

      {summary && summary.total > 0 ? (
        <>
          <div className="sb-grid-kpi" style={{ gridTemplateColumns: 'repeat(4, 1fr)', marginBottom: 14 }}>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Green · Wave 1 (Migrate Now)</div>
              <div className="sb-kpi-value" style={{ color: 'var(--sb-success-text)' }}>{summary.green}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Amber · Wave 2 (Gold Needed)</div>
              <div className="sb-kpi-value" style={{ color: 'var(--sb-warn-text)' }}>{summary.amber}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Red · Wave 3+ (ETL First)</div>
              <div className="sb-kpi-value" style={{ color: 'var(--sb-danger-text)' }}>{summary.red}</div>
            </div>
            <div className="sb-kpi">
              <div className="sb-kpi-label">Migrated / Verified</div>
              <div className="sb-kpi-value">{summary.migrated} / {summary.verified}</div>
            </div>
          </div>

          {!portfolio.medallion_configured && summary.unknown > 0 && (
            <div className="sb-avail-banner warn" style={{ marginBottom: 14 }}>
              <strong>{summary.unknown} report(s) are unclassified.</strong> Configure Silver and Bronze locations in{' '}
              <strong>Step 2 → Medallion Layers</strong> and re-run the readiness scan to sort them into Wave 2 (Amber) vs. Wave 3+ (Red).
            </div>
          )}

          {/* Wave Breakdown Tables */}
          {portfolio.waves.map((wave) => (
            <div key={String(wave.wave)} style={{ marginBottom: 14 }}>
              <strong style={{ fontSize: 12.5 }}>{wave.label} ({wave.reports.length})</strong>
              {wave.reports.length > 0 && (
                <div className="sb-table-wrap" style={{ marginTop: 6 }}>
                  <table className="sb-table">
                    <thead>
                      <tr>
                        <th>Report</th>
                        <th>Verdict</th>
                        <th>Gaps &amp; Flags</th>
                        <th>Migration Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {wave.reports.map((report) => (
                        <tr key={report.report_id}>
                          <td style={{ fontWeight: 600 }}>{report.report_name}</td>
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

          {/* Wave 2 Amber Handoff Summary (External Agent Migrator IQ) */}
          {portfolio.amber_groups.length > 0 && (
            <div style={{ marginBottom: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 12.5 }}>
                  Wave 2 · Amber Gold-Layer Handoff ({portfolio.amber_groups.length} table(s) — base data found in Silver/Bronze)
                </strong>
                <button type="button" className="sb-btn-secondary" style={{ height: 28, fontSize: 11.5 }} onClick={downloadAmberHandoff}>
                  <Download size={12} /> Download Amber Handoff CSV
                </button>
              </div>
              <div className="sb-table-wrap" style={{ marginTop: 6 }}>
                <table className="sb-table">
                  <thead>
                    <tr>
                      <th>Missing Gold Table</th>
                      <th>Base Layer</th>
                      <th>Matched Base Table</th>
                      <th>Reports Unlocked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {portfolio.amber_groups.map((g) => (
                      <tr key={g.pbi_table}>
                        <td className="sb-mono" style={{ fontWeight: 600 }}>{g.pbi_table}</td>
                        <td><span className="sb-badge info">{g.base_layer || 'medallion'}</span></td>
                        <td className="sb-mono" style={{ fontSize: 11.5 }}>{g.base_table || '—'}</td>
                        <td>{g.reports.length}: {g.reports.join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {/*
               * In-app Agent Migrator IQ Propose / Approve / Apply / Rollback UI commented out
               * (Gold-layer optimization is executed in the separate Agent Migrator IQ tool).
               */}
            </div>
          )}

          {/* Wave 3+ Red ETL Checklist */}
          {portfolio.etl_checklist.length > 0 && (
            <div style={{ marginBottom: 6 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 12.5 }}>
                  Wave 3+ · Red ETL Checklist for Data Engineering ({portfolio.etl_checklist.length} source table(s))
                </strong>
                <button type="button" className="sb-btn-secondary" style={{ height: 28, fontSize: 11.5 }} onClick={downloadEtlChecklist}>
                  <Download size={12} /> Download ETL CSV
                </button>
              </div>
              <div className="sb-table-wrap" style={{ marginTop: 6 }}>
                <table className="sb-table">
                  <thead>
                    <tr>
                      <th>Source Table to Ingest</th>
                      <th>Columns Needed</th>
                      <th>Reports Unlocked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {portfolio.etl_checklist.map((row) => (
                      <tr key={row.pbi_table}>
                        <td className="sb-mono" style={{ fontWeight: 600, color: 'var(--sb-danger-text)' }}>{row.pbi_table}</td>
                        <td className="sb-mono" style={{ fontSize: 11.5 }}>{row.columns.join(', ')}</td>
                        <td>{row.reports.length}: {row.reports.join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="sb-empty" style={{ padding: 24 }}>
          Run <strong>Check Selected</strong> or <strong>Check All</strong> on the <strong>Reports &amp; Availability</strong> tab to classify every report into Green, Amber, or Red waves.
        </div>
      )}
    </div>
  );
};

import React, { useEffect, useState } from 'react';
import { CheckCircle2, Copy, Download, ExternalLink, Sparkles, Terminal, Upload, X } from 'lucide-react';
import { api } from '../api';
import type { GenieCliJob, SecurityChecksResponse, ValidationReportResponse } from '../types';

interface ValidationReportModalProps {
  runId: string;
  itemId: string;
  reportName: string;
  onClose: () => void;
}

export const ValidationReportModal: React.FC<ValidationReportModalProps> = ({
  runId,
  itemId,
  reportName,
  onClose,
}) => {
  const [report, setReport] = useState<ValidationReportResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [activeTab, setActiveTab] = useState<'overview' | 'visuals' | 'parity' | 'screens' | 'security'>('overview');
  const [polishJob, setPolishJob] = useState<(GenieCliJob & { attached_images?: string[] }) | null>(null);
  const [customPolishNotes, setCustomPolishNotes] = useState('');
  const [polishing, setPolishing] = useState(false);
  const [security, setSecurity] = useState<SecurityChecksResponse | null>(null);
  const [securityLoading, setSecurityLoading] = useState(false);
  const [signingOff, setSigningOff] = useState(false);
  const [fixing, setFixing] = useState(false);

  async function loadSecurity() {
    setSecurityLoading(true);
    try {
      setSecurity(await api.getSecurityChecks(runId, itemId));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to load security checks');
    } finally {
      setSecurityLoading(false);
    }
  }

  async function handleSignoff() {
    setSigningOff(true);
    try {
      await api.signoffSecurity(runId, itemId, 'RLS/OLS access policies verified');
      await loadSecurity();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Security sign-off failed');
    } finally {
      setSigningOff(false);
    }
  }

  useEffect(() => {
    if (activeTab === 'security' && !security && !securityLoading) loadSecurity();
  }, [activeTab]);
  const [fixResult, setFixResult] = useState<{ changes: string[]; not_applied: string[]; updated: boolean } | null>(null);

  async function handleApplyFidelityFixes() {
    setFixing(true);
    setError(null);
    try {
      const res = await api.applyFidelityFixes(runId, itemId);
      setFixResult(res);
      setReport(await api.getValidationReport(runId, itemId));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to apply formats and colours');
    } finally {
      setFixing(false);
    }
  }

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    api
      .getValidationReport(runId, itemId)
      .then((res) => {
        if (alive) {
          setReport(res);
          setPolishJob(res.polish_job || null);
        }
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof Error ? e.message : 'Failed to load validation report');
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [runId, itemId]);

  useEffect(() => {
    if (!polishJob || (polishJob.status !== 'queued' && polishJob.status !== 'running')) return;
    const timer = window.setInterval(() => {
      api
        .getItemPolishStatus(runId, itemId)
        .then((res) => {
          if (res.job) {
            setPolishJob(res.job);
            if (res.job.status === 'succeeded') {
              api.getValidationReport(runId, itemId).then(setReport).catch(() => {});
            }
          }
        })
        .catch(() => {});
    }, 2000);
    return () => window.clearInterval(timer);
  }, [polishJob?.status, runId, itemId]);

  async function handleRunGeniePolish() {
    setPolishing(true);
    setError(null);
    try {
      const res = await api.polishItemViaGenieCli(runId, itemId, customPolishNotes);
      setPolishJob(res.job);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to start Genie CLI polish job');
    } finally {
      setPolishing(false);
    }
  }

  async function handleTargetScreenshot(file: File) {
    setUploading(true);
    setError(null);
    try {
      const updated = await api.submitVisualQa(runId, itemId, file);
      setReport(updated);
      setActiveTab('screens');
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to upload screenshot');
    } finally {
      setUploading(false);
    }
  }

  function handlePaste(e: React.ClipboardEvent) {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i++) {
      if (items[i].type.startsWith('image/')) {
        const f = items[i].getAsFile();
        if (f) {
          handleTargetScreenshot(f);
          break;
        }
      }
    }
  }

  function exportHtmlReport() {
    if (!report) return;
    const esc = (s: unknown) =>
      String(s ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    const html = `<!doctype html><html><head><meta charset="utf-8"><title>Validation Report — ${esc(report.report_name)}</title>
<style>body{font-family:-apple-system,Segoe UI,sans-serif;max-width:960px;margin:28px auto;padding:0 16px;color:#161e33}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:16px 0}.kpi{border:1px solid #e6eaf2;border-radius:10px;padding:12px}
table{width:100%;border-collapse:collapse;margin:12px 0;font-size:13px}th,td{border:1px solid #e6eaf2;padding:8px;text-align:left}
th{background:#f7f8fd}.ok{color:#059669;font-weight:700}.warn{color:#b45309;font-weight:700}.err{color:#be123c;font-weight:700}</style></head>
<body><h1>Migration Validation Report — ${esc(report.report_name)}</h1>
<p>Dashboard ID: <code>${esc(report.target_dashboard_id || 'Not deployed')}</code> · Overall Accuracy: <strong>${report.overall_accuracy_score}%</strong></p>
<div class="grid">
<div class="kpi"><div>Pages</div><strong>${report.scores.pages}%</strong> (${report.pages.target_count}/${report.pages.source_count})</div>
<div class="kpi"><div>Visuals</div><strong>${report.scores.visuals}%</strong> (${report.visuals.target_count}/${report.visuals.source_count})</div>
<div class="kpi"><div>Filters</div><strong>${report.scores.filters}%</strong> (${report.filters.target_filter_count}/${report.filters.source_slicers.length})</div>
<div class="kpi"><div>Colors</div><strong>${report.scores.colors}%</strong></div>
<div class="kpi"><div>Data Parity</div><strong>${report.scores.data_parity}%</strong> (${report.parity.passed}/${report.parity.total_checks})</div>
</div>
<h2>Missing &amp; Substituted Visuals</h2>
<table><thead><tr><th>Page</th><th>Source Visual</th><th>Type</th><th>Status / Detail</th></tr></thead><tbody>
${report.visuals.missing.map((m) => `<tr><td>${esc(m.page)}</td><td>${esc(m.source_title)}</td><td>${esc(m.source_type)}</td><td class="err">Missing — ${esc(m.reason)}</td></tr>`).join('')}
${report.visuals.substituted.map((s) => `<tr><td>${esc(s.page)}</td><td>${esc(s.source_title)}</td><td>${esc(s.source_type)} → ${esc(s.target_type)}</td><td class="warn">${esc(s.reason)}</td></tr>`).join('')}
${report.visuals.missing.length === 0 && report.visuals.substituted.length === 0 ? '<tr><td colspan="4" class="ok">All source visuals matched cleanly.</td></tr>' : ''}
</tbody></table>
<h2>Numeric &amp; Filter Parity Checks</h2>
<table><thead><tr><th>Check</th><th>Status</th><th>Summary</th></tr></thead><tbody>
${report.parity.checks.map((c) => `<tr><td>${esc(c.check_code)} · ${esc(c.check_name)}</td><td class="${c.status === 'pass' ? 'ok' : c.status === 'fail' ? 'err' : 'warn'}">${esc(c.status)}</td><td>${esc(c.summary)}</td></tr>`).join('') || '<tr><td colspan="3">No parity checks executed yet.</td></tr>'}
</tbody></table></body></html>`;
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `validation_report_${report.report_name.replace(/[^a-zA-Z0-9]+/g, '_').toLowerCase()}.html`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const scoreColor = (pct: number) =>
    pct >= 85 ? 'var(--sb-success-text)' : pct >= 60 ? 'var(--sb-warn-text)' : 'var(--sb-danger-text)';

  return (
    <div className="sb-modal-backdrop" onClick={onClose} onPaste={handlePaste}>
      <div
        className="sb-modal"
        style={{ maxWidth: 960, maxHeight: '88vh', display: 'flex', flexDirection: 'column', padding: 0, overflow: 'hidden' }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          style={{
            padding: '16px 20px',
            borderBottom: '1px solid var(--sb-border)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 12,
            flexWrap: 'wrap',
          }}
        >
          <div>
            <div className="sb-section-tag">Post-Migration Accuracy &amp; Visual QA</div>
            <h3 className="sb-card-title" style={{ marginTop: 2 }}>
              Validation Report — {report?.report_name || reportName}
            </h3>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {report && (
              <span
                className={`sb-badge ${report.overall_accuracy_score >= 85 ? 'pass' : report.overall_accuracy_score >= 60 ? 'review' : 'fail'}`}
                style={{ fontSize: 12.5, padding: '4px 10px' }}
              >
                Overall Accuracy: {report.overall_accuracy_score}%
              </span>
            )}
            {report?.execution_mode && <span className="sb-badge info">Mode: {report.execution_mode.label}</span>}
            {report && (
              <button type="button" className="sb-btn-secondary" style={{ height: 30, fontSize: 12 }} onClick={exportHtmlReport}>
                <Download size={13} /> Export HTML
              </button>
            )}
            {report && (
              <a
                className="sb-btn-primary"
                style={{ height: 30, fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4, textDecoration: 'none' }}
                href={api.evidencePackUrl(runId, itemId)}
                download
              >
                <Download size={13} /> Evidence Pack (.zip)
              </a>
            )}
            <button type="button" className="sb-btn-secondary" style={{ height: 30, padding: '0 8px' }} onClick={onClose}>
              <X size={14} />
            </button>
          </div>
        </div>

        {/* Sub-Tabs */}
        <div style={{ padding: '10px 20px', borderBottom: '1px solid var(--sb-border)', background: 'var(--sb-surface-muted)' }}>
          <div className="sb-seg-tabs">
            <button type="button" className={`sb-seg-tab ${activeTab === 'overview' ? 'active' : ''}`} onClick={() => setActiveTab('overview')}>
              Scorecard &amp; Gaps
            </button>
            <button type="button" className={`sb-seg-tab ${activeTab === 'visuals' ? 'active' : ''}`} onClick={() => setActiveTab('visuals')}>
              Visuals &amp; Colors ({report ? report.visuals.source_count : 0})
            </button>
            <button type="button" className={`sb-seg-tab ${activeTab === 'parity' ? 'active' : ''}`} onClick={() => setActiveTab('parity')}>
              Data &amp; Filter Parity ({report ? report.parity.total_checks : 0})
            </button>
            <button type="button" className={`sb-seg-tab ${activeTab === 'screens' ? 'active' : ''}`} onClick={() => setActiveTab('screens')}>
              Screen Comparison &amp; AI QA
            </button>
            <button type="button" className={`sb-seg-tab ${activeTab === 'security' ? 'active' : ''}`} onClick={() => setActiveTab('security')}>
              Security &amp; RLS
            </button>
          </div>
        </div>

        {/* Body */}
        <div style={{ padding: '18px 20px', overflowY: 'auto', flex: 1 }}>
          {loading ? (
            <div className="sb-empty">Comparing Power BI visual spec against live Databricks Lakeview dashboard…</div>
          ) : error ? (
            <div className="sb-avail-banner err">{error}</div>
          ) : report ? (
            <>
              {!report.has_live_dashboard && (
                <div className="sb-avail-banner warn">
                  No live Databricks Lakeview dashboard is linked yet. Reconcile or deploy the dashboard first to compute live target accuracy.
                </div>
              )}

              {/* Score Strip */}
              <div className="sb-grid-kpi" style={{ gridTemplateColumns: 'repeat(5, 1fr)', marginBottom: 16 }}>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Pages</div>
                  <div className="sb-kpi-value" style={{ color: scoreColor(report.scores.pages) }}>{report.scores.pages}%</div>
                  <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                    {report.pages.target_count} / {report.pages.source_count} tabs
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Charts &amp; KPIs</div>
                  <div className="sb-kpi-value" style={{ color: scoreColor(report.scores.visuals) }}>{report.scores.visuals}%</div>
                  <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                    {report.visuals.matched.length} exact · {report.visuals.substituted.length} sub · {report.visuals.missing.length} miss
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Slicers / Filters</div>
                  <div className="sb-kpi-value" style={{ color: scoreColor(report.scores.filters) }}>{report.scores.filters}%</div>
                  <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                    {report.filters.target_filter_count} / {report.filters.source_slicers.length} filters
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Brand Colors</div>
                  <div className="sb-kpi-value" style={{ color: scoreColor(report.scores.colors) }}>{report.scores.colors}%</div>
                  <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                    {report.colors.matched.length} / {report.colors.source_palette.length} hex
                  </div>
                </div>
                <div className="sb-kpi">
                  <div className="sb-kpi-label">Data Parity</div>
                  <div className="sb-kpi-value" style={{ color: scoreColor(report.scores.data_parity) }}>{report.scores.data_parity}%</div>
                  <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>
                    {report.parity.passed} pass · {report.parity.failed} fail
                  </div>
                </div>
              </div>

              {activeTab === 'security' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {securityLoading && !security && <div className="sb-empty">Reading source roles, Unity Catalog grants and source drift…</div>}
                  {security && (
                    <>
                      <div className="sb-helper">
                        Checked schema(s): <span className="sb-mono">{security.schemas.join(', ')}</span>
                      </div>
                      {security.checks.map((c) => (
                        <div
                          key={c.code}
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            gap: 12,
                            padding: '10px 12px',
                            border: '1px solid var(--sb-border)',
                            borderRadius: 8,
                            background: c.code === 'SIGNOFF' ? 'var(--sb-surface-muted)' : undefined,
                          }}
                        >
                          <div>
                            <strong style={{ fontSize: 12.5 }}>{c.title}</strong>
                            <div className="sb-helper" style={{ marginTop: 2 }}>{c.detail}</div>
                          </div>
                          {c.code === 'SIGNOFF' && c.status !== 'pass' ? (
                            <button type="button" className="sb-btn-primary" style={{ height: 28, fontSize: 12 }} onClick={handleSignoff} disabled={signingOff}>
                              <CheckCircle2 size={12} /> {signingOff ? 'Signing off…' : 'Approve Security Check'}
                            </button>
                          ) : (
                            <span className={`sb-badge ${c.status === 'pass' ? 'pass' : c.status === 'fail' ? 'fail' : 'review'}`}>
                              {c.status === 'pass' ? 'Verified ✓' : c.status === 'fail' ? 'Action Required' : 'Review Required'}
                            </span>
                          )}
                        </div>
                      ))}
                      <div>
                        <button type="button" className="sb-btn-secondary" style={{ height: 28, fontSize: 12 }} onClick={loadSecurity} disabled={securityLoading}>
                          {securityLoading ? 'Re-checking…' : 'Re-check'}
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}

              {activeTab === 'overview' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                  {report.gap_notes.length === 0 ? (
                    <div className="sb-avail-banner ok">
                      <CheckCircle2 size={14} style={{ verticalAlign: 'middle', marginRight: 6 }} />
                      <strong>Zero structural gaps detected.</strong> All visible pages, visuals, filters, and brand colors are present in Databricks.
                    </div>
                  ) : (
                    <div className="sb-avail-banner warn">
                      <strong>Detected Gaps ({report.gap_notes.length}):</strong>
                      <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
                        {report.gap_notes.map((g, i) => (
                          <li key={i}>{g}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <div style={{ border: '1px solid var(--sb-border)', borderRadius: 10, padding: 14, background: 'var(--sb-surface-muted)' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 8, flexWrap: 'wrap' }}>
                      <span className="sb-label" style={{ margin: 0 }}>
                        <Sparkles size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />
                        1-Click Genie Code Visual &amp; Accuracy Polish
                      </span>
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        {report.target_dashboard_id && (
                          <button
                            type="button"
                            className="sb-btn-primary"
                            style={{ height: 28, fontSize: 11.5 }}
                            onClick={handleApplyFidelityFixes}
                            disabled={fixing}
                          >
                            <CheckCircle2 size={12} /> {fixing ? 'Applying formats & colours…' : 'Apply Power BI formats & colours'}
                          </button>
                        )}
                        {report.genie_cli?.installed && (
                          <button
                            type="button"
                            className="sb-btn-primary"
                            style={{ height: 28, fontSize: 11.5 }}
                            onClick={handleRunGeniePolish}
                            disabled={polishing || polishJob?.status === 'running' || polishJob?.status === 'queued'}
                          >
                            <Terminal size={12} />{' '}
                            {polishJob?.status === 'running' || polishJob?.status === 'queued'
                              ? 'Polishing in Genie CLI…'
                              : 'Polish Live Dashboard via Genie CLI'}
                          </button>
                        )}
                        {report.genie_polish_prompt && (
                          <button
                            type="button"
                            className="sb-btn-secondary"
                            style={{ height: 28, fontSize: 11.5 }}
                            onClick={() => {
                              const extra = customPolishNotes.trim();
                              navigator.clipboard?.writeText(
                                extra ? `${report.genie_polish_prompt}\n\nAdditional Operator Instructions:\n${extra}` : report.genie_polish_prompt
                              );
                              setCopied(true);
                              setTimeout(() => setCopied(false), 1800);
                            }}
                          >
                            <Copy size={12} /> {copied ? 'Copied ✓' : 'Copy Fix Prompt'}
                          </button>
                        )}
                        {!report.genie_cli?.installed && report.target_dashboard_url && (
                          <a
                            className="sb-btn-secondary"
                            style={{ height: 28, fontSize: 11.5, display: 'inline-flex', alignItems: 'center', gap: 4, textDecoration: 'none' }}
                            href={report.target_dashboard_url}
                            target="_blank"
                            rel="noreferrer"
                          >
                            <ExternalLink size={12} /> Open dashboard in Databricks
                          </a>
                        )}
                      </div>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)', marginBottom: 8 }}>
                      {report.genie_cli?.installed ? (
                        <>
                          Automatically attaches your source Power BI visual reference &amp; uploaded Databricks screenshot via{' '}
                          <code>genie exec -i</code> to fix theme colors, chronological month sorting, <code>%</code> formulas/labels, and grid widths.
                        </>
                      ) : (
                        <>
                          Copy the fix prompt, open the dashboard in Databricks, open Genie Code on it and paste. It lists every gap the audit
                          found, the Power BI reference for each page and visual, and the limits AI/BI cannot match.
                        </>
                      )}
                    </div>
                    {fixResult && (
                      <div style={{ fontSize: 12, marginBottom: 8 }}>
                        {fixResult.updated
                          ? `Applied ${fixResult.changes.length} format/colour fix(es) to the live dashboard (snapshot saved for rollback).`
                          : 'The live dashboard already has every format and colour the app can set.'}
                        {fixResult.not_applied.length > 0 && (
                          <ul style={{ margin: '4px 0 0 16px' }}>
                            {fixResult.not_applied.map((n) => (
                              <li key={n}>{n}</li>
                            ))}
                          </ul>
                        )}
                      </div>
                    )}
                    <input
                      className="sb-input"
                      style={{ height: 32, fontSize: 12, marginBottom: report.genie_polish_prompt || polishJob ? 10 : 0 }}
                      placeholder="Optional extra instructions (e.g., use dark charcoal canvas #3B3B3B, keep Region matrix side-by-side)…"
                      value={customPolishNotes}
                      onChange={(e) => setCustomPolishNotes(e.target.value)}
                    />
                    {report.genie_polish_prompt && (
                      <div className="sb-code-box" style={{ maxHeight: 130, overflowY: 'auto', marginBottom: polishJob ? 10 : 0 }}>
                        {report.genie_polish_prompt}
                      </div>
                    )}
                    {polishJob && (
                      <div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                          <span style={{ fontSize: 11.5, fontWeight: 600 }}>
                            Genie CLI Polish Output
                            {polishJob.attached_images && polishJob.attached_images.length > 0
                              ? ` · Images: ${polishJob.attached_images.join(', ')}`
                              : ''}
                          </span>
                          <span className={`sb-badge ${polishJob.status === 'succeeded' ? 'pass' : polishJob.status === 'failed' ? 'fail' : 'info'}`}>
                            {polishJob.status}
                          </span>
                        </div>
                        <div className="sb-code-box" style={{ maxHeight: 140, overflowY: 'auto' }}>
                          {polishJob.logs.join('\n')}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {activeTab === 'visuals' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                  {report.colors.source_palette.length > 0 && (
                    <div>
                      <div className="sb-label">Brand Color Palette Comparison</div>
                      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12 }}>
                        <div>
                          <span style={{ color: 'var(--sb-text-secondary)', marginRight: 6 }}>Power BI:</span>
                          {report.colors.source_palette.map((c) => (
                            <span
                              key={`s_${c}`}
                              title={c}
                              style={{ display: 'inline-block', width: 16, height: 16, borderRadius: 4, background: c, marginRight: 4, verticalAlign: 'middle', border: '1px solid var(--sb-border)' }}
                            />
                          ))}
                        </div>
                        <div>
                          <span style={{ color: 'var(--sb-text-secondary)', marginRight: 6 }}>Databricks:</span>
                          {report.colors.target_palette.length > 0
                            ? report.colors.target_palette.map((c) => (
                                <span
                                  key={`t_${c}`}
                                  title={c}
                                  style={{ display: 'inline-block', width: 16, height: 16, borderRadius: 4, background: c, marginRight: 4, verticalAlign: 'middle', border: '1px solid var(--sb-border)' }}
                                />
                              ))
                            : <span style={{ color: 'var(--sb-text-muted)' }}>Default Databricks theme</span>}
                        </div>
                      </div>
                    </div>
                  )}

                  <div className="sb-table-wrap">
                    <table className="sb-table">
                      <thead>
                        <tr>
                          <th>Page</th>
                          <th>Power BI Visual</th>
                          <th>Mapping</th>
                          <th>Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.visuals.missing.map((m, i) => (
                          <tr key={`m_${i}`}>
                            <td>{m.page}</td>
                            <td style={{ fontWeight: 600 }}>{m.source_title}</td>
                            <td className="sb-mono" style={{ fontSize: 11.5 }}>{m.source_type} → —</td>
                            <td><span className="sb-badge fail">Missing</span></td>
                          </tr>
                        ))}
                        {report.visuals.substituted.map((s, i) => (
                          <tr key={`s_${i}`}>
                            <td>{s.page}</td>
                            <td style={{ fontWeight: 600 }}>{s.source_title}</td>
                            <td className="sb-mono" style={{ fontSize: 11.5 }}>{s.source_type} → {s.target_type}</td>
                            <td><span className="sb-badge review" title={s.reason}>Substituted</span></td>
                          </tr>
                        ))}
                        {report.visuals.matched.map((m, i) => (
                          <tr key={`ok_${i}`}>
                            <td>{m.page}</td>
                            <td style={{ fontWeight: 600 }}>{m.source_title}</td>
                            <td className="sb-mono" style={{ fontSize: 11.5 }}>{m.source_type} → {m.target_type}</td>
                            <td><span className="sb-badge pass">Matched ✓</span></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {activeTab === 'parity' && (
                <div>
                  {report.parity.checks.length === 0 ? (
                    <div className="sb-empty">
                      No numeric parity checks recorded yet. Click <strong>Run Live Numeric Parity</strong> in Step 6 to validate KPI cards, charts, tables, and slicers.
                    </div>
                  ) : (
                    <div className="sb-table-wrap">
                      <table className="sb-table">
                        <thead>
                          <tr>
                            <th>Check</th>
                            <th>Status</th>
                            <th>Summary &amp; Row Diffs</th>
                          </tr>
                        </thead>
                        <tbody>
                          {report.parity.checks.map((c) => (
                            <tr key={c.evidence_id}>
                              <td>
                                <strong className="sb-mono">{c.check_code}</strong>
                                <div style={{ fontSize: 11, color: 'var(--sb-text-secondary)' }}>{c.check_name}</div>
                              </td>
                              <td><span className={`sb-badge ${c.status}`}>{c.status}</span></td>
                              <td>
                                <div style={{ fontSize: 12 }}>{c.summary}</div>
                                {c.diffs && c.diffs.length > 0 && (
                                  <div className="sb-mono" style={{ fontSize: 11, marginTop: 4, color: 'var(--sb-text-secondary)' }}>
                                    {c.diffs.slice(0, 6).map((d, di) => (
                                      <div key={di}>
                                        {d.measure}: PBI={d.pbi === null ? 'n/a' : Number(d.pbi).toLocaleString()} vs DBX={d.dbx === null ? 'n/a' : Number(d.dbx).toLocaleString()} ({d.status})
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}

              {activeTab === 'screens' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                    <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                      Upload or paste (<strong>Cmd+V / Ctrl+V</strong>) a screenshot of your live Databricks dashboard to compare side-by-side with Power BI.
                    </div>
                    <label className="sb-btn-primary" style={{ height: 30, fontSize: 12, cursor: 'pointer' }}>
                      <Upload size={13} /> {uploading ? 'Uploading & Analyzing…' : 'Upload Target Screenshot'}
                      <input
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        style={{ display: 'none' }}
                        disabled={uploading}
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          if (f) handleTargetScreenshot(f);
                          e.target.value = '';
                        }}
                      />
                    </label>
                  </div>

                  <div className="sb-grid-2">
                    <div>
                      <div className="sb-label">Source Power BI Visual Reference</div>
                      {report.source_pdf_url ? (
                        <iframe
                          src={report.source_pdf_url}
                          title="Source Power BI PDF"
                          style={{ width: '100%', height: 340, border: '1px solid var(--sb-border)', borderRadius: 8, background: '#fff' }}
                        />
                      ) : (
                        <div className="sb-empty" style={{ height: 340 }}>
                          No source PDF attached (attach in Step 5 to view side-by-side).
                        </div>
                      )}
                    </div>
                    <div>
                      <div className="sb-label">Migrated Databricks AI/BI Dashboard Screenshot</div>
                      {report.target_screenshot_url ? (
                        <img
                          src={`${report.target_screenshot_url}?t=${Date.now()}`}
                          alt="Target Databricks Dashboard"
                          style={{ width: '100%', height: 340, objectFit: 'contain', border: '1px solid var(--sb-border)', borderRadius: 8, background: '#fff' }}
                        />
                      ) : (
                        <div className="sb-empty" style={{ height: 340 }}>
                          Paste (Cmd+V) or click <strong>Upload Target Screenshot</strong> above to compare visually.
                        </div>
                      )}
                    </div>
                  </div>

                  {report.vision_qa && (
                    <div className="sb-avail-banner ok" style={{ color: 'var(--sb-text-primary)', background: 'var(--sb-surface-muted)' }}>
                      <div style={{ fontWeight: 700, marginBottom: 4 }}>
                        AI Visual QA Summary {report.vision_qa.visual_match_score !== undefined ? `(${report.vision_qa.visual_match_score}% match)` : ''}
                      </div>
                      <div style={{ fontSize: 12 }}>{report.vision_qa.summary}</div>
                      {(report.vision_qa.polish_actions || []).length > 0 && (
                        <ul style={{ margin: '6px 0 0 18px', padding: 0, fontSize: 12 }}>
                          {(report.vision_qa.polish_actions || []).map((a, idx) => (
                            <li key={idx}>{a}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}

                  {report.genie_cli?.installed && (
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, padding: '10px 14px', border: '1px solid var(--sb-border)', borderRadius: 8, background: 'var(--sb-surface-muted)', flexWrap: 'wrap' }}>
                      <div style={{ fontSize: 12, color: 'var(--sb-text-secondary)' }}>
                        <strong>Spot color, sort, or layout differences?</strong> Run a side-by-side visual polish directly via local <code>genie exec -i</code>.
                      </div>
                      <button
                        type="button"
                        className="sb-btn-primary"
                        style={{ height: 30, fontSize: 12 }}
                        onClick={() => {
                          setActiveTab('overview');
                          handleRunGeniePolish();
                        }}
                        disabled={polishing || polishJob?.status === 'running' || polishJob?.status === 'queued'}
                      >
                        <Terminal size={13} />{' '}
                        {polishJob?.status === 'running' || polishJob?.status === 'queued'
                          ? 'Polishing in Genie CLI…'
                          : 'Fix Differences via Genie CLI'}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
};


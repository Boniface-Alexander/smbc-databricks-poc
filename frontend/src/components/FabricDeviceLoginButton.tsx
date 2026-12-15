import React, { useEffect, useState } from 'react';
import { Check, Copy, ExternalLink, Loader2, LogIn, X } from 'lucide-react';
import { api } from '../api';
import type { PlatformAccount } from '../types';

interface Props {
  onAuthenticated: (acc: PlatformAccount) => Promise<void> | void;
}

export const FabricDeviceLoginButton: React.FC<Props> = ({ onAuthenticated }) => {
  const [flow, setFlow] = useState<{ flow_id: string; user_code: string; verification_uri: string } | null>(null);
  const [starting, setStarting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState('');

  async function handleStart() {
    setStarting(true);
    setError('');
    try {
      const res = await api.startFabricDeviceOAuth('organizations');
      setFlow(res);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to start Microsoft sign-in');
    } finally {
      setStarting(false);
    }
  }

  useEffect(() => {
    if (!flow?.flow_id) return;
    const timer = setInterval(async () => {
      try {
        const res = await api.pollFabricDeviceOAuth(flow.flow_id);
        if (res.status === 'succeeded' && res.account) {
          clearInterval(timer);
          setFlow(null);
          await onAuthenticated(res.account);
        } else if (res.status === 'failed') {
          clearInterval(timer);
          setError(res.error || 'Microsoft sign-in failed.');
          setFlow(null);
        }
      } catch {
        // Keep polling on transient error
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [flow?.flow_id]);

  function copyAndOpen() {
    if (!flow) return;
    navigator.clipboard?.writeText(flow.user_code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
    window.open(flow.verification_uri, '_blank', 'noopener,noreferrer');
  }

  return (
    <div style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'flex-end', gap: 8 }}>
      <button type="button" className="sb-btn-ms" disabled={starting} onClick={handleStart}>
        {starting ? <Loader2 size={14} className="sb-spin" /> : <LogIn size={14} />}
        Sign in with Microsoft
      </button>

      {error && <div style={{ fontSize: 11.5, color: 'var(--sb-danger-text)' }}>{error}</div>}

      {flow && (
        <div
          style={{
            width: 340,
            padding: 14,
            borderRadius: 10,
            background: 'var(--sb-surface)',
            border: '1px solid #93c5fd',
            boxShadow: '0 8px 24px rgba(15, 23, 42, 0.12)',
            fontSize: 12,
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: '#1d4ed8' }}>
              <Loader2 size={14} className="sb-spin" /> Complete Microsoft Fabric Sign-In
            </strong>
            <button
              type="button"
              onClick={() => setFlow(null)}
              style={{ border: 'none', background: 'none', cursor: 'pointer', color: 'var(--sb-text-muted)' }}
            >
              <X size={14} />
            </button>
          </div>
          <div style={{ marginBottom: 10, color: 'var(--sb-text-secondary)' }}>
            One-time device code:{' '}
            <span
              className="sb-mono"
              style={{
                padding: '2px 8px',
                borderRadius: 6,
                background: 'var(--sb-surface-muted)',
                fontWeight: 700,
                color: 'var(--sb-text-primary)',
              }}
            >
              {flow.user_code}
            </span>
          </div>
          <button type="button" className="sb-btn-primary" style={{ width: '100%', height: 34 }} onClick={copyAndOpen}>
            {copied ? <Check size={14} /> : <Copy size={14} />}
            {copied ? 'Code Copied — Opening Login...' : 'Copy Code & Open Microsoft Login'}
            <ExternalLink size={13} />
          </button>
        </div>
      )}
    </div>
  );
};


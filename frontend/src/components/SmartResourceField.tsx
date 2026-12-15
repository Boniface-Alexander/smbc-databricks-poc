import React, { useEffect, useState } from 'react';
import { Edit3, List, RefreshCw } from 'lucide-react';
import { api } from '../api';
import type { DiscoveredOption } from '../types';

const CUSTOM_SENTINEL = '__custom__';

interface SmartResourceFieldProps {
  label: string;
  pluginId: string;
  accountId: string;
  resourceKind: string;
  parentConfig?: Record<string, string>;
  value: string;
  onChange: (value: string, label?: string) => void;
  includeAllOption?: { value: string; label: string };
  placeholder?: string;
  disabled?: boolean;
}

export const SmartResourceField: React.FC<SmartResourceFieldProps> = ({
  label,
  pluginId,
  accountId,
  resourceKind,
  parentConfig = {},
  value,
  onChange,
  includeAllOption,
  placeholder,
  disabled = false,
}) => {
  const [options, setOptions] = useState<DiscoveredOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [warning, setWarning] = useState('');
  const [customMode, setCustomMode] = useState(false);

  const parentKey = JSON.stringify(parentConfig);

  async function load() {
    if (!pluginId || !resourceKind || disabled) return;
    setLoading(true);
    setWarning('');
    try {
      const res = await api.discoverResources(pluginId, {
        resource_kind: resourceKind,
        account_id: accountId,
        config: parentConfig,
      });
      setOptions(res.options || []);
      setWarning(res.message || '');
      if (!value && res.options.length > 0 && !includeAllOption) {
        onChange(res.options[0].value, res.options[0].label);
      }
    } catch (e: unknown) {
      setWarning(e instanceof Error ? e.message : 'Discovery failed');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, [pluginId, accountId, resourceKind, parentKey, disabled]);

  const merged: DiscoveredOption[] = [];
  if (includeAllOption) merged.push(includeAllOption);
  options.forEach((o) => {
    if (!merged.some((m) => m.value === o.value)) merged.push(o);
  });
  if (value && !merged.some((m) => m.value === value)) {
    merged.unshift({ value, label: value });
  }

  return (
    <div>
      <label className="sb-label">{label}</label>
      {!customMode ? (
        <div style={{ display: 'flex', gap: 8 }}>
          <select
            className="sb-select"
            disabled={disabled}
            value={value}
            onChange={(e) => {
              if (e.target.value === CUSTOM_SENTINEL) {
                setCustomMode(true);
              } else {
                const chosen = merged.find((m) => m.value === e.target.value);
                onChange(e.target.value, chosen?.label);
              }
            }}
          >
            <option value="">
              {loading ? `Discovering ${label}...` : `— Select ${label} (${merged.length}) —`}
            </option>
            {merged.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
            <option value={CUSTOM_SENTINEL}>+ Enter custom name / ID manually...</option>
          </select>
          <button
            type="button"
            className="sb-btn-secondary"
            style={{ height: 40, padding: '0 10px' }}
            disabled={loading || disabled}
            onClick={load}
            title={`Refresh ${label} from saved account`}
          >
            <RefreshCw size={14} className={loading ? 'sb-spin' : ''} />
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            className="sb-input sb-mono"
            value={value}
            placeholder={placeholder || `Enter ${label}...`}
            onChange={(e) => onChange(e.target.value, e.target.value)}
          />
          <button
            type="button"
            className="sb-btn-secondary"
            style={{ height: 40 }}
            onClick={() => setCustomMode(false)}
          >
            <List size={14} /> List
          </button>
        </div>
      )}

      {warning && !customMode && (
        <div
          style={{
            marginTop: 6,
            padding: '6px 10px',
            borderRadius: 6,
            background: 'var(--sb-warn-bg)',
            color: 'var(--sb-warn-text)',
            border: '1px solid var(--sb-warn-border)',
            fontSize: 11.5,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 8,
          }}
        >
          <span>{warning}</span>
          <button
            type="button"
            onClick={() => setCustomMode(true)}
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--sb-primary)',
              fontWeight: 600,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              fontSize: 11.5,
              flexShrink: 0,
            }}
          >
            <Edit3 size={12} /> Type manually
          </button>
        </div>
      )}
    </div>
  );
};


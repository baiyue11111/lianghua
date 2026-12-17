import {useState} from 'react';
import {Tag} from './ui';

export type GateStep = {
  id: string;
  name: string;
  phase: 'pre' | 'post' | string;
  status: 'pending' | 'running' | 'pass' | 'warn' | 'fail' | string;
  summary: string;
  details?: string[];
  duration_ms?: number | null;
};

const ICON_STYLE: Record<string, {bg: string; color: string; symbol: string}> = {
  pass: {bg: 'rgba(52,199,89,0.14)', color: '#1e8e3e', symbol: '✓'},
  warn: {bg: 'rgba(255,159,10,0.16)', color: '#b25e00', symbol: '!'},
  fail: {bg: 'rgba(255,59,48,0.14)', color: '#d70015', symbol: '✕'},
  running: {bg: 'rgba(0,113,227,0.14)', color: '#0071e3', symbol: '•'},
  pending: {bg: 'rgba(142,142,147,0.12)', color: '#8e8e93', symbol: '○'},
};

export function GatePipeline({steps, running = false, title = '门禁流水线'}: {
  steps: GateStep[];
  running?: boolean;
  title?: string;
}) {
  const [openId, setOpenId] = useState<string | null>(null);
  if (!steps.length) return null;

  const passed = steps.filter(s => s.status === 'pass').length;
  const failed = steps.filter(s => s.status === 'fail').length;
  const warned = steps.filter(s => s.status === 'warn').length;
  const done = steps.filter(s => s.status === 'pass' || s.status === 'warn' || s.status === 'fail').length;

  const badgeTone = running ? 'blue' : failed > 0 ? 'red' : warned > 0 ? 'amber' : 'green';
  const badgeText = running
    ? `执行中 ${done}/${steps.length}`
    : failed > 0
      ? `${passed}/${steps.length} 通过 · ${failed} 拦截`
      : warned > 0
        ? `${passed}/${steps.length} 通过 · ${warned} 提示`
        : `${passed}/${steps.length} 全部通过`;

  return (
    <div style={{
      border: '1px solid var(--line, #e8e8ed)',
      borderRadius: 12,
      background: 'var(--surface-subtle, rgba(245,245,247,0.65))',
      padding: '12px 14px',
    }}>
      <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8}}>
        <span style={{fontSize: 12, fontWeight: 600, letterSpacing: '-0.01em'}}>{title}</span>
        <Tag tone={badgeTone}>{badgeText}</Tag>
      </div>
      <div style={{display: 'flex', flexDirection: 'column', gap: 4}}>
        {steps.map(step => {
          const style = ICON_STYLE[step.status] ?? ICON_STYLE.pending;
          const hasDetails = !!(step.details && step.details.length > 0);
          const expanded = openId === step.id;
          return (
            <div key={step.id} style={{
              borderRadius: 8,
              background: expanded ? 'var(--card, #fff)' : 'transparent',
              transition: 'background 0.15s ease',
            }}>
              <button
                type="button"
                onClick={() => hasDetails && setOpenId(expanded ? null : step.id)}
                style={{
                  width: '100%', display: 'flex', alignItems: 'center', gap: 8,
                  padding: '6px 8px', border: 'none', background: 'transparent',
                  cursor: hasDetails ? 'pointer' : 'default', textAlign: 'left',
                  fontSize: 12, color: 'inherit',
                }}>
                <span style={{
                  width: 18, height: 18, borderRadius: 999, flexShrink: 0,
                  display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                  background: style.bg, color: style.color, fontSize: 11, fontWeight: 700,
                }}>{style.symbol}</span>
                <span style={{fontWeight: 500, whiteSpace: 'nowrap'}}>{step.name}</span>
                <span className="faint" style={{fontSize: 10, padding: '1px 5px', borderRadius: 4, background: 'rgba(142,142,147,0.1)'}}>
                  {step.phase === 'pre' ? '回测前' : '回测后'}
                </span>
                <span className="muted" style={{
                  marginLeft: 'auto', fontSize: 11, overflow: 'hidden',
                  textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '52%',
                }}>{step.summary}</span>
                {step.duration_ms != null && (
                  <span className="faint num" style={{fontSize: 10, flexShrink: 0}}>
                    {step.duration_ms < 1000 ? `${Math.round(step.duration_ms)}ms` : `${(step.duration_ms / 1000).toFixed(1)}s`}
                  </span>
                )}
              </button>
              {expanded && hasDetails && (
                <ul style={{
                  margin: '0 0 8px 34px', padding: '0 10px 0 14px',
                  fontSize: 11, lineHeight: 1.65, color: 'var(--muted, #6e6e73)',
                }}>
                  {step.details!.map((line, i) => <li key={i}>{line}</li>)}
                </ul>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

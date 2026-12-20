import {useId} from 'react';
import {Card, Tag} from './ui';

export type GateStep = {
  id: string;
  name: string;
  phase: 'pre' | 'post' | string;
  status: 'pending' | 'running' | 'pass' | 'warn' | 'fail' | string;
  summary: string;
  details?: string[];
  duration_ms?: number | null;
};

const labels: Record<string, string> = {
  pass: '通过', warn: '提示', fail: '拦截', running: '执行中', pending: '待执行',
};

export function GatePipeline({steps, running = false, title = '门禁流水线'}: {
  steps: GateStep[];
  running?: boolean;
  title?: string;
}) {
  const group = useId();
  if (!steps.length) return null;
  const passed = steps.filter(s => s.status === 'pass').length;
  const failed = steps.filter(s => s.status === 'fail').length;
  const warned = steps.filter(s => s.status === 'warn').length;
  const done = passed + failed + warned;
  const tone = failed ? 'red' : warned ? 'amber' : running || done < steps.length ? 'blue' : 'green';
  const badge = running ? `执行中 ${done}/${steps.length}` :
    [`${passed}/${steps.length} 通过`, failed && `${failed} 拦截`, warned && `${warned} 提示`].filter(Boolean).join(' · ');

  return <Card title={title} extra={<Tag tone={tone}>{badge}</Tag>}>
    <ul className="gates">
      {steps.map(step => {
        const status = step.status;
        const header = <span className="gate-line">
          <Tag tone={status === 'fail' ? 'red' : status === 'warn' ? 'amber' : status === 'pass' ? 'green' : undefined}>
            {labels[status] ?? status}
          </Tag>
          <strong>{step.name}</strong>
          <span className="muted num">{step.phase === 'pre' ? '回测前' : '回测后'}</span>
          {step.duration_ms != null && <span className="muted num">
            {step.duration_ms < 1000 ? `${Math.round(step.duration_ms)}ms` : `${(step.duration_ms / 1000).toFixed(1)}s`}
          </span>}
        </span>;
        return <li key={step.id}>
          {step.details?.length ? <details name={group}>
            <summary>{header}</summary>
            {step.details.map((line, i) => <p key={i}>{line}</p>)}
          </details> : header}
          <div className="muted">{step.summary}</div>
        </li>;
      })}
    </ul>
  </Card>;
}

import {useState} from 'react';
import type {ReactNode} from 'react';
import type {Source} from '@display/research/port';
import {useOperation} from '../interaction/model';
import {useConsole} from './console';
import type {ConsoleModule, ConsoleState} from './console';
import {DEFAULT_LIST, go} from '../app/router';
import {errorMessage, number, text} from '../shared/format';
import {Card, KV, Lamp, Notice, PageHead, Tag} from './ui';
import {firstError, summary} from './summary';

const MARKET = '沪深';

function freshness(at: number | undefined): string {
  if (!at) return '等待状态推送';
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - at));
  // This clock measures the stream, not the data behind each card. Saying
  // "just updated" every second hid a stalled read entirely, so name what it
  // actually measures and call out a stream that has gone quiet.
  if (seconds < 5) return '状态流正常';
  if (seconds < 30) return `${seconds} 秒前收到状态`;
  return `状态流已中断 ${seconds} 秒`;
}

// A log needs the time of day, not just the date: two events on the same day
// must still read in order. Keep the ISO string intact for `<time datetime>`.
function stamp(value: string | null): string {
  if (!value) return '--:--:--';
  const match = /T(\d{2}:\d{2}:\d{2})/.exec(value);
  const date = value.slice(5, 10);
  return match ? `${date} ${match[1]}` : value.slice(0, 19);
}

function factValue(value: string | number | null): string {
  if (value === null || value === undefined) return '—';
  // The console sends counts as numbers and instants as strings. Treating a
  // number as an epoch here would turn "1202 attempts" into 1970.
  if (typeof value === 'number' && Number.isFinite(value)) return number(value, 0);
  return text(value) ?? '—';
}

const DRILLDOWN: Record<string, () => void> = {
  collection: () => go({name: 'market'}),
  paper: () => go({name: 'paper'}),
  research: () => go({name: 'strategies', list: DEFAULT_LIST}),
  radar: () => go({name: 'radarTarget', target: 'daily'}),
  runtime: () => go({name: 'settings', tab: 'service'}),
};

/** Top-level system health verdict derived strictly from the single SSE snapshot. */
function HealthVerdict({modules}: {modules: ConsoleModule[]}) {
  const subs = modules.filter(item => item.key !== 'service');
  const errors = subs.filter(item => item.level === 'error');
  const warns = subs.filter(item => item.level === 'warn');
  const alerts = [...errors, ...warns];
  const tone = errors.length > 0 ? 'error' : warns.length > 0 ? 'warn' : 'ok';
  const headline = errors.length > 0
    ? `系统存在 ${errors.length} 项异常${warns.length > 0 ? ` · ${warns.length} 项注意` : ''}`
    : warns.length > 0
      ? `系统有 ${warns.length} 项需要注意`
      : `全系统运行正常 · ${subs.length}/${subs.length} 个子系统健康`;
  return <div className={`console-verdict ${tone}`} role="status" aria-label="系统健康总览">
    <div className="console-verdict-head">
      <Lamp level={tone} />
      <strong>{headline}</strong>
    </div>
    {alerts.length > 0 && <div className="console-verdict-list">
      {alerts.map(item => {
        const open = DRILLDOWN[item.key];
        return <div className={`console-verdict-item ${item.level}`} key={item.key}>
          <span className="console-verdict-mod">{item.label}</span>
          <span className="console-verdict-msg">{item.summary}</span>
          {open && <button className="btn sm" type="button" onClick={open}>查看</button>}
        </div>;
      })}
    </div>}
  </div>;
}

/** One log feed for the whole console. Events are history, not card property. */
function LogPanel({events}: {events: ConsoleModule['events']}) {
  // No visible title: the page already says this is the control room, and a
  // single log region has nothing to distinguish it from. The ARIA name stays
  // for assistive tech; the scroll container stays inside the card.
  return <Card className="log-rail-card">
    <div className="module-events log-rail" role="log" aria-label="系统日志">
      {events.length === 0 ? <div className="muted">暂无已完成事件</div> : events.map((event, index) =>
        <div className="event-row" key={`${event.at}-${index}`}>
          <time className="event-time" dateTime={event.at ?? undefined}>{stamp(event.at)}</time>
          <span className={`event-dot ${event.level}`} aria-hidden="true" />
          <span className={`event-line ${event.level}`} title={event.detail}>{event.detail}</span>
        </div>)}
    </div>
  </Card>;
}

function ModuleCard({item, onRefresh, busy, controls}: {
  item: ConsoleModule;
  onRefresh: () => void;
  busy: boolean;
  controls?: ReactNode;
}) {
  const open = DRILLDOWN[item.key];
  // Work in flight is a task reading, never a log entry. A healthy but idle
  // card stays still; only a live task or the stream itself breathes.
  const active = (item.tasks?.length ?? 0) > 0;
  const queued = !active && item.facts.some(fact => fact.label === '排队等待'
    && Number.parseInt(String(fact.value), 10) > 0);
  return <Card title={item.label}
    extra={<span className="inline">
      {open && <button className="btn sm" type="button" aria-label={`进入${item.label}`}
        onClick={open}>进入</button>}
      <button className="btn sm" type="button" disabled={busy}
        aria-label={`刷新${item.label}`} onClick={onRefresh}>刷新</button>
    </span>}>
    <div className="module-summary"><Lamp level={item.level} active={active} queued={queued} /> {item.summary}</div>
    {controls}
    {item.facts.length > 0 && <div className="module-facts">
      {item.facts.map(fact => <div key={fact.label}
        className={`module-fact${fact.detail ? ' has-detail' : ''}`}
        title={fact.detail}
        tabIndex={fact.detail ? 0 : undefined}
        aria-label={fact.detail ? `${fact.label} ${factValue(fact.value)}，${fact.detail}` : undefined}>
        <span className="lb">{fact.label}</span>
        {/* A changed key remounts just this value, so the one-shot highlight
            marks a new fact rather than repainting every fact every second. */}
        <span key={`${fact.label}:${fact.value}`} className="num">{factValue(fact.value)}</span>
      </div>)}
    </div>}
    {item.tasks && item.tasks.length > 0 && <div className="module-tasks">
      {item.tasks.map(task => {
        const measured = task.total > 0;
        const ratio = measured ? Math.min(1, task.done / task.total) : 0;
        const pct = Math.round(ratio * 100);
        // Rounding to whole percent turns 0.5% into 0% and makes a live job
        // look stopped. Keep one decimal while the ratio is under one percent.
        const pctLabel = measured
          ? ratio > 0 && ratio < 0.01 ? `${(ratio * 100).toFixed(1)}%` : `${pct}%`
          : '';
        return <div className="task-row" key={task.label}>
          <div className="task-head">
            <span className="task-label" title={task.id ? `${task.label} · ${task.id}` : task.label}>{task.label}</span>
            <span className="task-count">
              {task.phase === 'publish' ? '写入 · ' : task.phase === 'fetch' ? '采集 · ' : ''}
              {measured ? `${task.done}/${task.total} · ${pctLabel}` : '进行中'}
              {!!task.records && <span className="task-written"> · 已处理 {task.records.toLocaleString()} 行</span>}
            </span>
          </div>
          {/* One reading, one bar. total=0 is indeterminate: omit aria-valuenow
              rather than claiming a false 0% for work we cannot measure. A tiny
              but real ratio still gets a visible stop; CSS owns the floor. */}
          <div className={`task-track${measured ? '' : ' indeterminate'}`}
            role="progressbar" aria-label={`${task.label} 采集进度`}
            aria-valuemin={0} aria-valuemax={measured ? task.total : undefined}
            aria-valuenow={measured ? task.done : undefined}
            aria-valuetext={measured ? `已处理 ${task.done}，共 ${task.total}，${pctLabel}` : undefined}>
            <span style={measured ? {width: `max(6px, ${pct}%)`} : undefined} />
          </div>
        </div>;
      })}
    </div>}
  </Card>;
}

type Issue = {id: string; 问题: string; 可修复: boolean; 动作: string};

function Command({label, operation, data, disabled}: {
  label: string; operation: string; data: object; disabled?: boolean;
}) {
  const request = useOperation('apple:data:' + operation, operation, data, true, false);
  const pending = request.status === 'pending';
  return <div className="grid">
    <button type="button" className="btn sm" disabled={disabled || pending}
      onClick={() => void request.invoke()}>{label}{pending && '…'}</button>
    {request.error && <Notice tone="error">{errorMessage(request.error)}</Notice>}
    {request.matched && <div role="status"><Tag>已响应</Tag>
      <KV items={summary(request.value, 5)} /></div>}
  </div>;
}

function Diagnostics({busy}: {busy: boolean}) {
  const [sourceId, setSourceId] = useState('');
  const [codes, setCodes] = useState('');
  const [selector, setSelector] = useState('沪深:status');
  const [command, setCommand] = useState('status');
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const sources = useOperation<Source[]>('apple:data:sources', 'collection.sources');
  const [checking, setChecking] = useState(false);
  const check = useOperation<{items: Issue[]}>('apple:data:check', 'data.check', {}, checking);
  const source = sources.value?.find(row => row.id === sourceId);
  const range = command === 'range';
  return <fieldset className="adv-body grid" disabled={busy}>
    <select className="input" aria-label="数据源" value={sourceId} onChange={e => setSourceId(e.target.value)}>
      <option value="">{sources.status === 'pending' ? '正在读取数据源…' : '选择数据源'}</option>
      {sources.value?.map(row => <option key={row.id} value={row.id}>{row.name} · {row.id}</option>)}
    </select>
    {sources.error && <Notice tone="error">{errorMessage(sources.error)}</Notice>}
    {source && <>
      <input className="input" aria-label="证券代码列表" placeholder="证券代码，逗号分隔"
        value={codes} onChange={e => setCodes(e.target.value)} />
      <div className="ops-grid" key={source.id}>
        <Command label="来源抽查" operation="collection.inspect"
          data={{source_id: source.id, codes: codes.split(/[\s,，]+/).filter(Boolean)}} />
        <Command label="查询任务" operation="collection.job" disabled={!source.job?.job_id} data={{id: source.job?.job_id}} />
        <Command label="读取快照" operation="collection.snapshot" data={{id: source.id, offset: 0}} />
        <Command label="审核证据" operation="collection.evidence" data={{id: source.id, index: 0}} />
        <Command label="同步来源" operation="collection.sync" data={{id: source.id, input: {}}} />
        <Command label="开启每 5 分钟调度" operation="collection.schedule"
          data={{id: source.id, enabled: true, interval_seconds: 300, input: {}}} />
      </div>
    </>}
    <div className="ops-grid">
      <button className="btn sm" type="button" disabled={check.status === 'pending'}
        onClick={() => checking ? void check.invoke() : setChecking(true)}>{check.status === 'pending' ? '体检中…' : '数据体检'}</button>
      <Command label="试合并" operation="collection.merge" data={{dryRun: true}} />
    </div>
    {check.error && <Notice tone="error">{errorMessage(check.error)}</Notice>}
    {check.value?.items.length === 0 && <div role="status">未发现异常</div>}
    {check.value?.items.map(item => <div key={item.id} className="inline">{item.问题}
      {item.可修复 && <Command label={item.动作} operation="collection.repair" data={{id: item.id}} />}
    </div>)}
    <div className="ops-grid">
      <select className="input" aria-label="采集命令" value={command} onChange={e => setCommand(e.target.value)}>
        <option value="status">状态</option><option value="latest">续采</option>
        <option value="range">区间</option><option value="check">检查</option>
      </select>
      <Command label="执行采集命令" operation="collection.run" disabled={range && (!start || !end || start > end)}
        data={{market: MARKET, command, ...(range && {start, end})}} />
      {range && <>
        <input className="input" type="date" aria-label="采集起始日期" value={start} onChange={e => setStart(e.target.value)} />
        <input className="input" type="date" aria-label="采集截止日期" value={end} onChange={e => setEnd(e.target.value)} />
      </>}
      <input className="input" aria-label="CLI 选择器" value={selector} onChange={e => setSelector(e.target.value)} />
      <Command label="CLI 采集" operation="cli.collect" disabled={!selector.trim()} data={{selector: selector.trim()}} />
    </div>
  </fieldset>;
}

export default function Data() {
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);

  // Source details belong to the diagnostic controls.
  const consoleState = useConsole();
  const refresh = useOperation<ConsoleState>('apple:system:refresh', 'system.console', {}, true, false);

  // Commands remain discrete writes. Nothing here is auto-invoked.
  const setAuto = useOperation('apple:data:setauto', 'collection.set_automatic', {}, true, false);
  const startJob = useOperation('apple:data:start', 'collection.start', {}, true, false);
  const stopJob = useOperation('apple:data:stop', 'collection.stop', {}, true, false);
  const stream = consoleState.value;
  const state = refresh.value && (!stream || refresh.value.at > stream.at) ? refresh.value : stream;
  const busy = [refresh, setAuto, startJob, stopJob].some(item => item.status === 'pending');
  const error = firstError(refresh.error, setAuto.error, startJob.error, stopJob.error);
  const collection = state?.modules.find(item => item.key === 'collection');
  // History lives once, in the right-hand rail. Cards keep current readings.
  const logs = state?.modules.find(item => item.key === 'service')?.events ?? [];
  const facts = collection?.facts ?? [];
  const running = factValue(facts.find(fact => fact.label === '状态')?.value ?? null) === '运行中';
  const autoEnabled = facts.find(fact => fact.label === '自动续采')?.value === '已开启';
  // A switch belongs to the subsystem it changes, not to a second control panel.
  const controlsFor = (item: ConsoleModule) => item.key === 'collection' ? <div className="inline console-controls">
    <label className="check"><input type="checkbox" role="switch" aria-label="自动采集"
      checked={autoEnabled} disabled={busy}
      onChange={event => void setAuto.invoke({market: MARKET, enabled: event.target.checked})} />自动续采</label>
    <button className="btn sm" type="button" disabled={busy || running}
      onClick={() => void startJob.invoke({mode: 'auto'})}>启动采集</button>
    {running && <button className="btn sm" type="button" disabled={busy}
      onClick={() => void stopJob.invoke()}>停止</button>}
  </div> : undefined;

  return <>
    <PageHead title="中控台"
      actions={<span className="inline stream-status">
        <span className={`stream-dot ${consoleState.status}`} aria-hidden="true" />
        <span className="faint" style={{fontSize: 12}}
          title="这里显示的是状态推送的时间，各模块数据时间见日志行">
          {consoleState.status === 'retrying' ? '重连中' : stream ? freshness(stream.at) : '连接中'}
        </span>
      </span>} />

    {error && <Notice tone="error">{errorMessage(error)}</Notice>}
    {state && <HealthVerdict modules={state.modules} />}

    <div className="console-layout">
      <div className="console-cards">
        {state ? state.modules.map(item => <ModuleCard key={item.key} item={item}
          busy={busy} controls={controlsFor(item)}
          onRefresh={() => void refresh.invoke({})} />) :
          <Card title="连接中"><div className="muted" style={{padding: '24px 0'}}>
            {consoleState.status === 'retrying' ? '状态连接中断，正在重连…' : '正在连接状态流…'}
          </div></Card>}
      </div>
      <LogPanel events={logs} />
    </div>

    <details className="adv console-adv" onToggle={event => setDiagnosticsOpen(event.currentTarget.open)}>
      <summary>诊断与采集命令（开发入口）</summary>
      {diagnosticsOpen && <Diagnostics busy={busy} />}
    </details>
  </>;
}

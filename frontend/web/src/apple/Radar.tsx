import {useEffect, useState} from 'react';
import {useOperation} from '../interaction/model';
import {go, href} from '../app/router';
import {errorMessage, missing, number} from '../shared/format';
import {Card, DataTable, Empty, Lamp, Notice, PageHead, Tag} from './ui';

type LampLevel = 'ok' | 'warn' | 'error' | 'idle';

/** One row returned by an operation, enough for every criterion's columns. */
interface Row {
  date?: string;
  at?: string;
  code: string;
  name: string;
  amount: number | null;
  baseline: number | null;
  ratio: number | null;
  samples?: number;
  status?: string;
  active_count?: number;
  /** radar.intraday: share of the day's amount in one residual window. */
  residual_share?: number;
  /** The 5-minute turnover line behind the verdict, and the burst window. */
  series?: {at: string; amount: number; close: number | null}[];
  window?: [number, number];
}

interface Result {
  /** radar.intraday: the day actually screened. */
  date?: string;
  as_of: string | null;
  /** How far the data actually reaches — independent of any signal. */
  watermark: string | null;
  /** signal = found · clear = scanned with nothing · unavailable = not scanned. */
  state?: 'signal' | 'clear' | 'unavailable';
  items: Row[];
  available?: boolean;
  /** radar.intraday: cross-section breadth and the screen verdict. */
  signal?: boolean;
  burst_count?: number;
  scored_count?: number;
  min_breadth?: number;
  error?: string;
}

interface ReadLike {status: string; value?: Result; error?: string}

/**
 * National-team entry is one conclusion read through three variables. They
 * are evidence, not three independent radars: the card gives a single verdict
 * and each variable explains how much it supports that verdict. Each read has
 * its own target so one unloading effect cannot reset another's slot.
 */
type VarId = 'flow' | 'intraday' | 'scan';

interface Criterion {
  id: VarId;
  label: string;
  summary: (read: ReadLike) => string;
}

const yi = (value: unknown): string => typeof value === 'number' && Number.isFinite(value)
  ? `${number(value / 1e8, 2)} 亿` : missing;

/** Format ISO timestamps in Beijing time so UTC quote stamps (e.g. 07:35Z) show as 15:35. */
const stamp = (at: string | null | undefined): string => {
  if (!at) return '—';
  const parsed = new Date(at);
  if (Number.isNaN(parsed.getTime())) return at.replace('T', ' ').slice(0, 16);
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }).formatToParts(parsed);
  const pick = (type: string) => parts.find(p => p.type === type)?.value ?? '';
  return `${pick('year')}-${pick('month')}-${pick('day')} ${pick('hour')}:${pick('minute')}`;
};

/** Baostock minute bars stamp time as YYYYMMDDHHMMSSmmm. */
const minuteClock = (at: string | undefined): string => {
  const value = at ?? '';
  return /^\d{12}/.test(value) ? `${value.slice(8, 10)}:${value.slice(10, 12)}` : value.slice(11);
};

/**
 * The burst verdict is a number; the line is the evidence a reader can check.
 * The shaded band is the window the detector scored and the dashed line is the
 * session average, so an actual step-change is visible against ordinary flow.
 */
function IntradayLine({item}: {item: Row}) {
  const series = item.series ?? [];
  if (series.length < 2) return null;
  const width = 680, height = 170, left = 10, right = 10, top = 12, bottom = 24;
  const amounts = series.map(point => point.amount);
  const peak = Math.max(...amounts, 1);
  const mean = amounts.reduce((sum, value) => sum + value, 0) / amounts.length;
  const x = (index: number) => left + (width - left - right) * index / (series.length - 1);
  const y = (value: number) => top + (height - top - bottom) * (1 - value / peak);
  const points = series.map((point, index) => `${x(index).toFixed(1)},${y(point.amount).toFixed(1)}`).join(' ');
  const closes = series.map(point => point.close).filter((value): value is number => value != null);
  const low = closes.length ? Math.min(...closes) : 0;
  const high = closes.length ? Math.max(...closes) : 1;
  const priceY = (value: number) => top + (height - top - bottom)
    * (1 - (value - low) / Math.max(high - low, 1e-9));
  const pricePoints = series.map((point, index) => point.close == null ? ''
    : `${x(index).toFixed(1)},${priceY(point.close).toFixed(1)}`).filter(Boolean).join(' ');
  const [from, to] = item.window ?? [0, 0];
  const bandFrom = x(Math.max(0, from));
  const bandTo = x(Math.min(series.length - 1, to));
  const clock = (index: number) => minuteClock(series[Math.max(0, Math.min(series.length - 1, index))]?.at);
  return <div style={{margin: '4px 0 14px'}}>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" style={{width: '100%', height: 'auto', display: 'block'}}
      aria-label={`${item.code} 当日 5 分钟成交额，${clock(from)} 至 ${clock(to)} 异常集中`}>
      <rect x={bandFrom} y={top} width={Math.max(2, bandTo - bandFrom)} height={height - top - bottom}
        fill="currentColor" opacity={0.09} />
      <line x1={left} x2={width - right} y1={y(mean)} y2={y(mean)}
        stroke="currentColor" strokeDasharray="4 4" opacity={0.35} />
      {pricePoints && <polyline points={pricePoints} fill="none" stroke="currentColor"
        strokeWidth={1} opacity={0.42} />}
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth={2}
        strokeLinejoin="round" strokeLinecap="round" />
      {series.map((point, index) => index >= from && index < to
        ? <circle key={index} cx={x(index)} cy={y(point.amount)} r={2.6} fill="currentColor" /> : null)}
      <text x={left} y={height - 5} fontSize={11} opacity={0.6}>{clock(0)}</text>
      <text x={bandFrom} y={height - 5} fontSize={11} textAnchor="middle">{clock(from)}</text>
      <text x={width - right} y={height - 5} fontSize={11} textAnchor="end" opacity={0.6}>{clock(series.length - 1)}</text>
    </svg>
    <div className="muted" style={{fontSize: 11}}>
      峰值 {yi(peak)} · 全天均值 {yi(mean)} · 阴影 = 异常集中 {clock(from)}–{clock(to)} · 粗线成交额 / 细线价格 / 虚线均值
    </div>
  </div>;
}

const isSurge = (read: ReadLike): boolean =>
  !!read.value && (read.value.items ?? []).some(row => row.status === 'surge');

const CRITERIA: Criterion[] = [
  {
    id: 'flow',
    label: '日线同步放量',
    summary: read => {
      if (read.status === 'pending') return '正在核对日线水位…';
      if (read.error) return '读取失败';
      const value = read.value;
      if (!value) return '等待读取';
      if (value.state === 'unavailable') return '数据未入库，尚未扫描';
      if (value.state === 'signal') {
        const day = value.items[0]?.date ?? value.as_of;
        if (!day) return '缺少信号日期';
        const same = value.items.filter(row => row.date === day);
        const head = `${day} · ${same[0]?.active_count ?? same.length} 只 · ${yi(same.reduce((sum, row) => sum + (row.amount ?? 0), 0))}`;
        const scanned = value.watermark;
        return scanned && scanned > day ? `${head} · 日线截至 ${scanned.slice(5)}` : head;
      }
      return `已扫描至 ${value.watermark ?? '—'} · 无同步放量`;
    },
  },
  {
    id: 'intraday',
    label: '分时集中成交',
    summary: burstSummary,
  },
  {
    id: 'scan',
    label: '盘中放量',
    summary: read => {
      if (read.status === 'pending') return '正在核对盘中报价…';
      if (read.error) return '读取失败';
      const value = read.value;
      if (!value) return '等待读取';
      const surge = (value.items ?? []).filter(row => row.status === 'surge').length;
      return surge ? `${surge} 只放量 / 共 ${value.items.length} 只`
        : `${value.items.length} 只监测中 · 快照 ${stamp(value.as_of)}`;
    },
  },
];

/** One row of the daily verdict timeline (radar.daily). */
interface DayFund {
  code: string;
  name: string;
  amount: number;
  baseline: number;
  ratio: number;
  year_pct: number | null;
  active: boolean;
}
interface DayVerdict {
  date: string;
  verdict: 'signal' | 'clear';
  reason: string;
  funds: DayFund[];
  active_count: number;
  scored: number;
  total_amount: number;
}
interface DailyResult {
  state?: 'signal' | 'clear' | 'unavailable';
  watermark: string | null;
  as_of: string | null;
  days: DayVerdict[];
  available?: boolean;
  min_breadth?: number;
}

/** Unified sub-metric inside any merged macro/market radar card. */
interface MacroMetric {
  key: string;
  label: string;
  unit?: string;
  source?: string | null;
  as_of: string | null;
  expected_as_of?: string | null;
  lagging?: boolean;
  level: number | null;
  change: number | null;
  pct: number | null;
  regime: string;
  state: 'signal' | 'clear' | 'unavailable';
  days: {date: string; close: number; pct: number}[];
  available: boolean;
}

interface MacroEvent {
  title: string;
  event?: string;
  outcome?: string;
  prob: number | null;
  change_24h: number | null;
  volume_24h: number | null;
  url?: string | null;
}

interface MacroCardData {
  id: string;
  title: string;
  hint: string;
  state: 'signal' | 'warn' | 'clear' | 'unavailable';
  summary: string;
  note: string;
  as_of: string | null;
  expected_as_of?: string | null;
  lagging?: boolean;
  checked_at?: string | null;
  metrics: MacroMetric[];
  events: MacroEvent[];
}

interface BoardResult {
  cards: MacroCardData[];
  ids: string[];
}

const MACRO_CARDS: {id: string; title: string; hint: string}[] = [
  {id: 'global_stress', title: '全球波动与信用压力', hint: 'VIX · MOVE · HY OAS'},
  {id: 'fed_liquidity', title: '美联储与全球流动性', hint: '净流动性 · 利率 · 曲线 · 美元'},
  {id: 'polymarket', title: '宏观事件赔率', hint: 'Polymarket Gamma'},
  {id: 'china_pulse', title: '国内政策与 A 股温度', hint: 'A股宽度 · 拥挤度 · 新闻联播'},
];
const MACRO_IDS = new Set(MACRO_CARDS.map(item => item.id));

/**
 * One line chart, two sizes: a word-sized sparkline for the summary card and
 * a full-width trend for the detail page. Same data, same geometry, so the
 * shape a reader glances at is the shape they then study — no second chart
 * engine, no axes on the sparkline (Tufte: erase everything that isn't data).
 */
function TrendLine({days, value, field, format = v => number(v, 2), large = false, highlight}: {
  days: {date: string}[];
  value: (day: {date: string}) => number;
  field: string;
  format?: (value: number) => string;
  large?: boolean;
  highlight?: (day: {date: string}) => boolean;
}) {
  const [hover, setHover] = useState<number | null>(null);
  if (days.length < 2) return null;
  const values = days.map(value);
  const low = Math.min(...values), high = Math.max(...values);
  const peak = values.indexOf(high);
  const span = Math.max(high - low, 1e-9);
  const w = large ? 680 : 100, h = large ? 180 : 22;
  const pad = large ? 14 : 1;
  const x = (index: number) => pad + (w - pad * 2) * index / (days.length - 1);
  const y = (v: number) => large
    ? pad + (h - pad * 2 - 16) * (1 - (v - low) / span)
    : 20 - 18 * (v - low) / span;
  const points = days.map((day, index) => `${x(index).toFixed(1)},${y(value(day)).toFixed(1)}`).join(' ');
  const active = large && hover != null ? hover : null;

  // Hold the pointer anywhere in the plot and snap to the nearest x — the
  // reader should not have to hit a 3px dot. Crosshair, highlighted point and
  // the value bubble are one unit aimed at the same observation.
  const onMove = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!large) return;
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = (event.clientX - box.left) / box.width;
    const index = Math.round(ratio * (days.length - 1));
    setHover(Math.max(0, Math.min(days.length - 1, index)));
  };

  return <div className={`trend${large ? ' trend-lg' : ''}`}>
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img"
      aria-label={`近 ${days.length} 个交易日 ${field} 走势，峰值 ${format(high)}`}
      onMouseMove={onMove} onMouseLeave={() => setHover(null)}
      style={{width: '100%', height: large ? h : 22, display: 'block'}}>
      {large && <>
        <line x1={pad} x2={w - pad} y1={y(high)} y2={y(high)} className="trend-guide" />
        <line x1={pad} x2={w - pad} y1={y(low)} y2={y(low)} className="trend-guide" />
      </>}
      <polyline points={points} fill="none" stroke="currentColor"
        strokeWidth={large ? 2.2 : 1.2} strokeLinejoin="round" strokeLinecap="round"
        vectorEffect="non-scaling-stroke" />
      {large && highlight && days.map((day, index) => highlight(day)
        ? <circle key={index} cx={x(index)} cy={y(value(day))} r={3.5} className="trend-peak" /> : null)}
      {large && <circle cx={x(peak)} cy={y(high)} r={4.5} className="trend-peak" />}
      {active != null && <>
        <line x1={x(active)} x2={x(active)} y1={pad} y2={h - 18} className="trend-cross" />
        <circle cx={x(active)} cy={y(value(days[active]))} r={5} className="trend-dot" />
      </>}
      {large && <text x={pad} y={h - 3} className="trend-axis">{days[0].date.slice(5)}</text>}
      {large && <text x={w - pad} y={h - 3} className="trend-axis" textAnchor="end">
        {days[days.length - 1].date.slice(5)}</text>}
    </svg>
    {active != null && <div className="trend-tip" style={{
      left: `${100 * x(active) / w}%`,
      transform: `translateX(${active < days.length / 2 ? '0' : '-100%'})`,
    }}>
      <time dateTime={days[active].date}>{days[active].date}</time>
      <b>{format(value(days[active]))}</b>
      {highlight?.(days[active]) && <span className="trend-tip-flag">近一年高位</span>}
    </div>}
  </div>;
}

function lampOf(read: ReadLike, signal: boolean): {level: LampLevel; active: boolean} {
  if (read.status === 'pending') return {level: 'ok', active: true};
  if (read.error || !read.value) return {level: 'error', active: false};
  if (read.value.state === 'unavailable') return {level: 'warn', active: false};
  return {level: signal ? 'ok' : 'idle', active: false};
}

function useBursts(day: string, enabled = true) {
  // Daily volume is independent of concentration. Always scan the full basket.
  return useOperation<Result>(`apple:radar:intraday:${day}`, 'radar.intraday',
    {day}, Boolean(day) && enabled, true, {fresh: 60_000});
}

function burstSummary(read: ReadLike) {
  const v = read.value;
  if (read.status === 'pending') return '分时扫描中…';
  if (read.error) return '分时扫描失败';
  if (!v) return '分时未扫描';
  if (v.state === 'unavailable') return `${v.date} · 分时数据不足`;
  return `${v.date} · ${v.burst_count}/${v.scored_count} 只集中成交 · ${v.signal ? '达到分时门槛' : '未达分时门槛'}`;
}

function BurstCell({day}: {day: string}) {
  const read = useBursts(day, false);
  const v = read.value;
  if (read.status === 'pending' || read.error || !v || v.state === 'unavailable')
    return <span>{burstSummary(read)}</span>;
  return <Tag tone={v.signal ? 'red' : undefined}>{v.burst_count}/{v.scored_count}</Tag>;
}

function judge(flow: ReadLike, intraday: ReadLike, scan: ReadLike): {level: LampLevel; active: boolean; text: string} {
  if (intraday.value?.signal && !intraday.error && intraday.status !== 'pending')
    return {level: 'ok', active: false, text: `${intraday.value.date} · 多只宽基出现分时集中成交`};
  if (flow.status === 'pending' || intraday.status === 'pending')
    return {level: 'ok', active: true, text: '正在核对日线与分时…'};
  if (flow.error || intraday.error)
    return {level: 'error', active: false, text: errorMessage(flow.error || intraday.error || '')};
  if (flow.value?.state === 'signal' && flow.value.as_of === flow.value.watermark)
    return {level: 'warn', active: false, text: `${flow.value.as_of} · 宽基日线同步放量`};
  if (isSurge(scan))
    return {level: 'warn', active: false, text: '盘中报价放量，尚不能确认资金来源'};
  if (!flow.value?.watermark || intraday.value?.state !== 'clear')
    return {level: 'warn', active: false, text: '数据尚未齐备，尚不能判定'};
  return {level: 'idle', active: false, text: `${flow.value.watermark} · 日线与分时均未达门槛`};
}

export function RadarOverview() {
  const [forceEpoch, setForceEpoch] = useState(0);
  const flow = useOperation<Result>('apple:radar:flow', 'radar.flow', {});
  const intraday = useBursts(flow.value?.watermark ?? '');
  const scan = useOperation<Result>('apple:radar:scan', 'radar.scan', {});
  const reads: Record<VarId, ReadLike> = {flow, intraday, scan};
  const verdict = judge(flow, intraday, scan);
  const busy = flow.status === 'pending' || intraday.status === 'pending' || scan.status === 'pending';

  const refreshAll = () => {
    void flow.invoke();
    if (flow.value?.watermark) void intraday.invoke();
    void scan.invoke();
    setForceEpoch(n => n + 1);
  };

  return <section data-od-id="radar-page">
    <PageHead eyebrow="Signal" title="雷达"
      subtitle="按决策域合并的 5 组信号雷达：国家队入场、全球波动与信用、美联储流动性、Polymarket 赔率、国内政策与 A 股温度。"
      actions={<button className="btn" type="button" disabled={busy} onClick={refreshAll}>刷新</button>} />
    <div className="radar-cards">
      <Card title={<a className="card-link" href={href({name: 'radarTarget', target: 'daily'})}>国家队入场</a>}
        hint="3 项判据">
        <div className="module-summary" role="status">
          <Lamp level={verdict.level} active={verdict.active} />
          <span>{verdict.text}</span>
        </div>
        <div className="module-facts">
          {CRITERIA.map(item => {
            const read = reads[item.id];
            const lamp = lampOf(read, item.id === 'scan' ? isSurge(read) : read.value?.state === 'signal');
            return <div className="module-fact" key={item.id}>
              <Lamp level={lamp.level} active={lamp.active} />
              <span className="lb">{item.label}</span>
              <span className="num">{item.summary(read)}</span>
            </div>;
          })}
        </div>
      </Card>
      {MACRO_CARDS.map(spec => <MacroCardSlot key={spec.id} spec={spec} forceEpoch={forceEpoch} />)}
    </div>
  </section>;
}

/** Each merged macro radar loads independently so one slow/blocked feed never hides the other cards. */
function MacroCardSlot({spec, forceEpoch}: {
  spec: {id: string; title: string; hint: string};
  forceEpoch: number;
}) {
  const [req, setReq] = useState<{id: string; force?: boolean}>({id: spec.id});
  const res = useOperation<BoardResult>(`apple:radar:board:${spec.id}`, 'radar.board', req);
  useEffect(() => {
    if (forceEpoch === 0) return;
    if (req.force) void res.invoke({id: spec.id, force: true});
    else setReq({id: spec.id, force: true});
  }, [forceEpoch]);
  const card = res.value?.cards?.[0];
  if (card) return <MacroCard card={card} />;
  const pending = res.status === 'pending';
  return <Card title={<a className="card-link" href={href({name: 'radarTarget', target: spec.id})}>{spec.title}</a>}
    hint={spec.hint}>
    <div className="module-summary" role="status">
      <Lamp level={pending ? 'ok' : res.error ? 'error' : 'warn'} active={pending} />
      <span>{pending ? `正在读取${spec.title}…`
        : res.error ? errorMessage(res.error) : '等待读取'}</span>
    </div>
  </Card>;
}

const macroLamp = (card: MacroCardData): LampLevel =>
  card.state === 'signal' ? 'error' : card.state === 'warn' || card.state === 'unavailable' || card.lagging ? 'warn' : 'idle';

const fmtMetric = (m: MacroMetric): string => {
  if (!m.available || m.level == null) return '不可用';
  const val = `${number(m.level, m.unit === '万亿美元' || m.unit === '万亿' ? 2 : 2)}${m.unit ? ` ${m.unit}` : ''}`;
  const pct = m.pct != null ? ` · ${(m.pct * 100).toFixed(0)}%分位` : '';
  const lag = m.lagging && m.as_of ? ` (${m.as_of.slice(5)})` : '';
  return `${val}${pct}${lag}`;
};

/** One universal card for every merged macro/market radar (VIX+MOVE+HY, Fed, Polymarket, China Pulse). */
function MacroCard({card}: {card: MacroCardData}) {
  const lead = card.metrics.find(m => m.available && m.days.length >= 2);
  const lagNote = card.lagging && card.expected_as_of ? ` · 待更新至 ${card.expected_as_of.slice(5)}` : '';
  return <Card title={<a className="card-link" href={href({name: 'radarTarget', target: card.id})}>{card.title}</a>}
    hint={card.hint}>
    <div className="module-summary" role="status">
      <Lamp level={macroLamp(card)} />
      <span>{card.summary}{lagNote}</span>
    </div>
    {lead && <div className="radar-vix-line">
      <b className="radar-vix-num">{number(lead.level ?? 0, 2)}</b>
      <div className="radar-vix-delta">
        <div className="muted">{lead.label}{lead.unit ? ` (${lead.unit})` : ''}</div>
        <div>{lead.change == null ? missing
          : <Tag tone={lead.state === 'signal' ? 'red' : undefined}>
              {lead.change >= 0 ? '+' : ''}{number(lead.change, 2)} · {lead.regime}</Tag>}</div>
      </div>
      <div className="radar-vix-spark">
        <TrendLine days={lead.days} value={d => (d as MacroMetric['days'][number]).close} field={lead.label} />
      </div>
    </div>}
    {card.metrics.length > 0 && <div className="module-facts">
      {card.metrics.map(m => <div className="module-fact" key={m.key}>
        <Lamp level={!m.available ? 'warn' : m.state === 'signal' ? 'error' : 'idle'} />
        <span className="lb">{m.label}</span>
        <span className="num">{fmtMetric(m)}</span>
      </div>)}
    </div>}
    {card.events.length > 0 && <div className="module-facts">
      {card.events.slice(0, 4).map((ev, idx) => <div className="module-fact" key={idx}>
        <Lamp level={Math.abs(ev.change_24h ?? 0) >= 0.08 ? 'error' : 'idle'} />
        <span className="lb" title={ev.title}>{ev.title.slice(0, 34)}</span>
        <span className="num">{ev.prob != null
          ? `${(ev.prob * 100).toFixed(0)}%${ev.change_24h != null ? ` (${ev.change_24h >= 0 ? '+' : ''}${(ev.change_24h * 100).toFixed(1)}%)` : ''}`
          : (ev.outcome ?? missing)}</span>
      </div>)}
    </div>}
    <details className="radar-note">
      <summary>怎么读</summary>
      <p>{card.note}</p>
    </details>
  </Card>;
}

/** Universal detail page for any merged macro/market radar. */
function MacroDetail({id}: {id: string}) {
  const [req, setReq] = useState<{id: string; force?: boolean}>({id});
  useEffect(() => { setReq({id}); }, [id]);
  const res = useOperation<BoardResult>(`apple:radar:board:${id}`, 'radar.board', req);
  const card = res.value?.cards?.[0];
  const pending = res.status === 'pending';

  return <section data-od-id="radar-page">
    <PageHead eyebrow="Signal" title={card?.title ?? '宏观雷达'}
      subtitle={card?.note ?? '正在读取合并指标明细与 40 日趋势…'}
      actions={<>
        <button className="btn sm" type="button" onClick={() => go({name: 'radar'})}>返回雷达</button>
        <button className="btn" type="button" disabled={pending}
          onClick={() => { if (req.force) void res.invoke({id, force: true}); else setReq({id, force: true}); }}>刷新</button>
      </>} />
    <div className="module-summary" role="status">
      <Lamp level={pending ? 'ok' : res.error || !card ? 'error' : macroLamp(card)} active={pending} />
      <span>{pending ? '正在读取最新指标…'
        : res.error ? errorMessage(res.error)
          : !card ? '等待读取'
            : `${card.summary}${card.checked_at ? ` · 复核 ${stamp(card.checked_at)}` : ''}`}</span>
    </div>
    {card?.metrics.map(m => <Card key={m.key}
      title={`${m.label}${m.level != null ? ` · ${number(m.level, 2)}${m.unit ? ` ${m.unit}` : ''}` : ''}`}
      hint={`${m.source ?? '—'} · 截至 ${m.as_of ?? '—'}${m.pct != null ? ` · 近一年 ${(m.pct * 100).toFixed(0)}% 分位` : ''}`}>
      {!m.available ? <Empty busy={pending}>该子指标数据源暂不可用</Empty>
        : <>
            <TrendLine large days={m.days} value={d => (d as MacroMetric['days'][number]).close}
              field={m.label} highlight={d => (d as MacroMetric['days'][number]).pct >= 0.85} />
            <div className="inline" style={{gap: 20, marginTop: 10, fontSize: 12}}>
              <span className="muted">状态 <Tag tone={m.state === 'signal' ? 'red' : undefined}>{m.regime}</Tag></span>
              <span className="muted">区间最高 <b>{number(Math.max(...m.days.map(d => d.close)), 2)}</b></span>
              <span className="muted">区间最低 <b>{number(Math.min(...m.days.map(d => d.close)), 2)}</b></span>
              {m.lagging && m.expected_as_of && <span className="muted">上游待更新至 {m.expected_as_of}</span>}
            </div>
          </>}
    </Card>)}
    {card && card.events.length > 0 && <Card title={id === 'polymarket' ? '高流动性宏观合约' : '政策主题脉搏'}
      hint={card.hint} flush>
      <DataTable<MacroEvent>
        columns={id === 'polymarket' ? [
          {label: '事件合约', render: row => row.url
            ? <a href={row.url} target="_blank" rel="noreferrer">{row.title}</a> : row.title},
          {label: '隐含概率', align: 'right', render: row => row.prob == null ? missing : <b>{number(row.prob * 100, 1)}%</b>},
          {label: '24h 变化', align: 'right', render: row => row.change_24h == null ? missing
            : <Tag tone={Math.abs(row.change_24h) >= 0.08 ? 'red' : undefined}>
                {row.change_24h >= 0 ? '+' : ''}{number(row.change_24h * 100, 1)}%</Tag>},
          {label: '24h 成交 ($)', align: 'right', render: row => row.volume_24h == null ? missing : number(row.volume_24h, 0)},
        ] : [
          {label: '政策主题与要闻', render: row => row.url
            ? <a href={row.url} target="_blank" rel="noreferrer">{row.title}</a> : row.title},
          {label: '期次', render: row => row.event ?? missing},
          {label: '频次', align: 'right', render: row => row.outcome ?? missing},
        ]}
        rows={card.events}
        empty="暂无事件" />
    </Card>}
  </section>;
}

// Scan the recent sessions in order, without opening parallel provider sessions.
function RecentScans({days}: {days: DayVerdict[]}) {
  const [index, setIndex] = useState(0);
  const day = days[index]?.date ?? '';
  const read = useBursts(day);
  useEffect(() => {
    if (day && read.status !== 'pending' && (read.value || read.error))
      setIndex(index + 1);
  }, [day, index, read.status, read.value, read.error]);
  return null;
}

export function RadarDetail({id}: {id?: string}) {
  // The date lives in the URL. Clicking a row navigates to a real page, so the
  // answer lands at the top of the viewport instead of under forty table rows.
  const day = /^\d{4}-\d{2}-\d{2}$/.test(id ?? '') ? id! : '';
  const result = useOperation<DailyResult>('apple:radar:daily', 'radar.daily', {days: 40});
  const pending = result.status === 'pending';
  const days = result.value?.days ?? [];
  const chosen = days.find(item => item.date === day);
  const intraday = useBursts(day, Boolean(chosen));
  const abnormal = chosen?.funds.filter(fund => fund.active) ?? [];

  return <section data-od-id="radar-page">
    <PageHead eyebrow="Signal" title="国家队入场"
      subtitle="日线同步放量与分时集中成交"
      actions={<>
        <button className="btn sm" type="button" onClick={() => go({name: 'radar'})}>返回雷达</button>
        <button className="btn sm" type="button"
          onClick={() => go({name: 'radarTarget', target: 'daily'})}>全部日期</button>
        <button className="btn" type="button" disabled={pending} onClick={() => void result.invoke()}>刷新</button>
      </>} />
    <div className="module-summary" role="status">
      <Lamp level={pending ? 'ok' : result.error || !result.value ? 'error'
        : result.value.state === 'signal' ? 'ok' : 'idle'} active={pending} />
      <span>{pending ? '正在核对每日结论…'
        : result.error ? errorMessage(result.error)
          : !result.value ? '等待读取'
            : result.value.state === 'signal'
              ? `已扫描至 ${result.value.watermark ?? '—'} · 最近日线同步放量 ${result.value.as_of ?? '—'}`
              : `已扫描至 ${result.value.watermark ?? '—'} · 期间无同步放量疑点`}</span>
    </div>
    {result.value && result.value.available === false && <Notice>数据尚未入库，无法给出每日结论。</Notice>}

    {chosen && <Card title={`${chosen.date} · 宽基 ETF`}>
      <div className="module-summary" role="status">
        <Tag tone={intraday.value?.signal ? 'red' : undefined}>{burstSummary(intraday)}</Tag>
        <span>日线 · {chosen.reason}</span>
      </div>
      <div className="muted" style={{fontSize: 12, margin: '12px 0 6px'}}>
        哪些 ETF 明显异常（{abnormal.length} 只）· 成交额相对近一年所处位置
      </div>
      <DataTable<DayFund>
        columns={[
          {label: '基金', render: row => <span title={row.code}>{row.name} · {row.code}</span>},
          {label: '成交额', align: 'right', render: row => yi(row.amount)},
          {label: '20日中位', align: 'right', render: row => yi(row.baseline)},
          {label: '放大', align: 'right', render: row => <Tag tone={row.ratio >= 2 ? 'red' : 'amber'}>{number(row.ratio, 1)}×</Tag>},
          {label: '近一年分位', align: 'right', render: row => row.year_pct == null ? missing
            : <Tag tone={row.year_pct >= 0.95 ? 'red' : undefined}>{number(row.year_pct * 100, 0)}%</Tag>},
        ]}
        rows={abnormal.length ? abnormal : chosen.funds}
        empty="当日无可比对基金" />

      <div className="inline" style={{margin: '16px 0 6px', gap: 8}}>
        <span className="muted" style={{fontSize: 12}}>行情线：5 分钟成交额，阴影为异常集中窗口</span>
        <button className="btn sm" type="button" disabled={intraday.status === 'pending'}
          onClick={() => void intraday.invoke()}>重新扫描分时</button>
      </div>
      {(intraday.value?.items ?? []).map(item =>
        <div key={item.code} style={{marginTop: 10}}>
          <div style={{fontSize: 13}}>
            <b>{item.code}</b> · {minuteClock(item.at)} 起异常集中
            {item.residual_share != null && <Tag tone="red">+{number(item.residual_share * 100, 1)}%</Tag>}
          </div>
          <IntradayLine item={item} />
        </div>)}
    </Card>}

    {/* Stacked list/detail shows one pane at a time: a chosen day is the
        detail pane, so the list would only repeat what the reader just left.
        It stays as the fallback when the date in the URL isn't in the window. */}
    {!chosen && <Card title="逐日观察" hint="近 5 个交易日自动扫描分时" flush>
      <RecentScans key={days[0]?.date} days={days.slice(0, 5)} />
      {!result.value ? <Empty busy={pending}>{result.error ? '结论读取失败' : '等待读取每日结论'}</Empty>
        : <DataTable<DayVerdict>
            columns={[
              {label: '日期', render: row => <time dateTime={row.date}>{row.date}</time>},
              {label: '分时集中', render: row => <BurstCell day={row.date} />},
              {label: '日线放量', align: 'right', render: row => <Tag tone={row.verdict === 'signal' ? 'red' : undefined}>{row.active_count}/{row.scored}</Tag>},
              {label: '放量 ETF 成交额', align: 'right', render: row => yi(row.total_amount)},
            ]}
            rows={days}
            empty="近期没有可判定的交易日"
            onRow={row => go({name: 'radarTarget', target: row.date})} />}
    </Card>}
  </section>;
}

export default function Radar({id}: {id?: string}) {
  if (!id) return <RadarOverview />;
  if (id === 'vix') return <MacroDetail id="global_stress" />;
  if (MACRO_IDS.has(id)) return <MacroDetail id={id} />;
  return <RadarDetail id={id} />;
}

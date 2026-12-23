import {useEffect, useMemo, useState} from 'react';
import Chart from '../shared/chart';
import type {BenchmarkSeries} from '@display/research/port';
import {useOperation} from '../interaction/model';
import {amount, day, missing, percent} from '../shared/format';
import {go} from '../app/router';
import {Card, Empty, Lamp, Notice, PageHead, Segmented, Tag} from './ui';

const openSymbol = (symbol: string) => go({name: 'market', code: symbol});

function SymbolLink({symbol, name}: {symbol: string; name?: string | null}) {
  return (
    <button
      type="button"
      className="rowbtn"
      title={`查看 ${symbol} 行情`}
      onClick={e => {e.stopPropagation(); openSymbol(symbol);}}
      style={{display: 'inline-flex', alignItems: 'center', gap: 6, padding: 0}}
    >
      {name ? <>
        <span style={{fontWeight: 550}}>{name}</span>
        <span className="mono faint">{symbol}</span>
      </> : <span className="mono">{symbol}</span>}
    </button>
  );
}

interface PaperTrade {
  symbol: string;
  side: string;
  shares: number;
  price: number;
  gross_amount: number;
  quote_at?: string;
  received_at?: string;
  commission?: number;
  stamp_duty?: number;
  transfer_fee?: number;
  reason?: string;
}
interface PaperOrder {symbol: string; side: string; shares: number; reason?: string}
type WorkingOrder = PaperOrder & {limit: number; reserved_cash?: string};
const orderState: Record<string, string> = {working: "已受理", partially_filled: "部分成交", insufficient_book_depth: "等待更多挂量", limit_not_marketable: "等待限价", no_fresh_opposite_quote: "等待对手报价", day_expired: "收盘到期"};
interface PaperTarget {
  source_id?: string;
  as_of?: string;
  weights?: Record<string, number>;
  reasons?: Record<string, string>;
}
interface PaperPlan {
  as_of: string;
  next_session: string;
  orders: PaperOrder[];
  decisions?: {symbol: string; status: string; reason: string}[];
  target?: PaperTarget | null;
  created_at?: string;
  events?: {at: string; symbol: string; reason: string; shares: number}[];
  waiting_since?: string;
  incidents?: {at: string; error: string}[];
  submission?: {at: string; reserved_cash?: string; orders: WorkingOrder[]; cancelled: PaperOrder[]; observations?: Record<string, {received_at: string; quote: {data_at: string}}>};
}
interface PaperSession {
  pending?: WorkingOrder[];
  at: string;
  executed_at: string;
  source?: string;
  cash: number;
  positions: Record<string, number>;
  cost_basis?: Record<string, number>;
  trades?: PaperTrade[];
  cancelled?: PaperOrder[];
  executed_plan?: PaperPlan;
  open_marks?: Record<string, number>;
}
interface PaperLiveMark {
  name?: string;
  shares: number;
  cost: number;
  open: number;
  previous_close: number;
  price: number;
  market_value: number;
  pnl: number;
  pnl_pct: number | null;
  change_pct: number | null;
  data_at?: string;
}
interface PaperLive {
  at: string;
  quote_at?: string;
  phase?: 'trading' | 'lunch' | 'post_close';
  cash: number;
  market_value: number;
  equity: number;
  positions: Record<string, number>;
  change: number;
  change_pct: number | null;
  since_start_pct: number | null;
  marks?: Record<string, PaperLiveMark>;
}
interface BacktestComparison {pnl: number; delta: number; delta_bps: number; fills: number; quantity?: number; price?: number; fees?: number}
interface PaperRow {
  backtest?: BacktestComparison;
  source?: string;
  at: string;
  equity: number;
  cash?: number;
  units?: number;
  nav?: number;
  positions?: Record<string, number>;
  cost_basis?: Record<string, number>;
  closing_marks?: Record<string, number>;
  trades?: PaperTrade[];
  executed_plan?: PaperPlan;
  cancelled?: PaperOrder[];
}
interface SymbolMeta {code: string; name?: string | null; price?: number | null}
interface CashflowEntry {
  at: string;
  amount: number;
  nav_before?: number;
  units_delta?: number;
  note?: string;
  recorded_at?: string;
}
interface GraduationInfo {
  stage: 'incubating' | 'graduated' | 'disqualified' | 'paused';
  ready: boolean;
  disqualified: boolean;
  progress: number;
  rebalance_days: number;
  configured_rebalance_days: number;
  observed_rebalance_days: number | null;
  frequency_label: string;
  days: number;
  min_days: number;
  rebalances: number;
  min_rebalances: number;
  total_return: number | null;
  max_drawdown: number | null;
  mdd_limit: number;
  sharpe: number | null;
  avg_drift_bps: number | null;
  drift_samples: number;
  gates: {duration: boolean; fidelity: boolean; risk: boolean; performance: boolean};
  blockers: string[];
}
interface PromotionProposal {
  arena_id: string;
  label: string;
  strategy: string | null;
  config: string | null;
  proposed_at: string;
  reason: string;
  graduation: GraduationInfo;
}
interface ArenaItem {
  arena_id: string;
  ledger_id: string;
  label: string;
  arena_status: string;
  status?: string;
  strategy: string | null;
  config: string | null;
  paper_start: string | null;
  days: number;
  initial_cash: number | null;
  today: {at: string; equity: number; cash?: number; positions?: Record<string, number>; trades?: PaperTrade[]; nav?: number} | null;
  live?: PaperLive | null;
  change_pct: number | null;
  since_start_pct: number | null;
  plan?: PaperPlan | null;
  graduation: GraduationInfo;
  curve: {at: string; equity: number; nav: number}[];
  backtest_meta?: {oos_sharpe?: number; oos_max_drawdown?: number; oos_return?: number; wfe?: number} | null;
}
interface PaperWorkspace {
  selected_ledger: string;
  live: Omit<PaperReport, 'rows' | 'workspace' | 'job'> & {live?: PaperLive | null};
  arenas: ArenaItem[];
  pending_promotion: PromotionProposal | null;
}
interface PaperReport {
  job?: {status: string; error?: string};
  ledger_id?: string | null;
  mode?: 'live' | 'arena' | 'paper';
  arena_id?: string | null;
  label?: string | null;
  status?: string;
  idle_policy?: string | null;
  strategy_started_at?: string | null;
  promoted_from?: string | null;
  pending_promotion?: PromotionProposal | null;
  graduation?: GraduationInfo | null;
  units?: number | null;
  nav?: number | null;
  twr_pct?: number | null;
  net_invested?: number | null;
  total_pnl?: number | null;
  cashflows?: CashflowEntry[];
  workspace?: PaperWorkspace | null;
  config: string | null;
  strategy: string | null;
  paper_start: string | null;
  initial_cash: number | null;
  baseline: number | null;
  rows: PaperRow[];
  plan: PaperPlan | null;
  session?: PaperSession | null;
  live?: PaperLive | null;
  symbols?: Record<string, SymbolMeta>;
  today: {at: string; equity: number; cash?: number; positions?: Record<string, number>; cost_basis?: Record<string, number>; closing_marks?: Record<string, number>; trades?: PaperTrade[]; nav?: number} | null;
  previous: {at: string; equity: number; nav?: number} | null;
  change: number | null;
  change_pct: number | null;
  since_start_pct: number | null;
  days: number;
}

type BlotterTab = 'execution' | 'orders' | 'positions' | 'ledger';
type LogFilter = 'all' | 'trades' | 'plans';
type ViewMode = 'live' | 'arena';
type ChartAnchor = 'account' | 'strategy';

const BENCHMARKS: {id: string; name: string; color: string}[] = [
  {id: 'nasdaq_composite', name: '纳斯达克', color: '#8154a8'},
  {id: 'hs300', name: '沪深300', color: '#0071e3'},
  {id: 'sse_composite', name: '上证', color: '#c58b12'},
  {id: 'chinext', name: '创业板', color: '#16875d'},
];

const ARENA_COLORS = ['#1d1d1f', '#0071e3', '#16875d', '#d95d1e', '#b83280', '#0d8a96', '#7a5c12', '#5b5ce6'];
const STAGE_META: Record<GraduationInfo['stage'], {label: string; tone?: 'green' | 'blue' | 'amber' | 'red'}> = {
  graduated: {label: '已毕业', tone: 'green'},
  incubating: {label: '孵化中', tone: 'blue'},
  paused: {label: '已暂停', tone: 'amber'},
  disqualified: {label: '已熔断', tone: 'red'},
};

const MUTED = '#64646b';
const LOG_PREVIEW_ITEMS = 6;
const LOG_PAGE_DAYS = 30;
const LEDGER_PAGE_ROWS = 60;

function normalized(points: {at: string; equity: number; nav?: number}[]) {
  const first = points[0];
  if (!first) return [];
  if (first.nav && first.nav > 0 && points.every(p => p.nav && p.nav > 0)) {
    const baseNav = first.nav;
    return points.map(row => (row.nav! / baseNav));
  }
  const base = first.equity;
  return points.map(row => (base ? row.equity / base : 1));
}

function money(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return '¥' + value.toLocaleString('zh-CN', {maximumFractionDigits: digits});
}

function reserved(value?: string): string {
  const formatted = amount(value);
  return formatted === missing ? missing : '¥' + formatted;
}

function signedMoney(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}¥${Math.abs(value).toLocaleString('zh-CN', {maximumFractionDigits: 0})}`;
}

function signedPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return `${sign}${percent(value)}`;
}

function formatStamp(raw: string | undefined): string {
  if (!raw) return '—';
  return raw.replace('T', ' ').slice(0, 19);
}

function planSummary(plan: PaperPlan): {buys: number; sells: number; text: string} {
  let buys = 0;
  let sells = 0;
  for (const order of plan.orders) {
    if (order.side.toLowerCase() === 'buy') buys++;
    else sells++;
  }
  if (!plan.orders.length) return {buys: 0, sells: 0, text: '什么都不做'};
  if (buys && sells) return {buys, sells, text: `买 ${buys} · 卖 ${sells}`};
  return buys ? {buys, sells: 0, text: `买 ${buys} 只`} : {buys: 0, sells, text: `卖 ${sells} 只`};
}

function tradeSummary(trades: PaperTrade[]): string {
  let buys = 0;
  let sells = 0;
  for (const t of trades) {
    if (t.side.toLowerCase() === 'buy') buys++;
    else sells++;
  }
  if (!trades.length) return '持仓观望';
  if (buys && sells) return `买 ${buys} · 卖 ${sells}`;
  return buys ? `买入 ${buys} 只` : `卖出 ${sells} 只`;
}

function targetExposure(plan: PaperPlan | null): number | null {
  const weights = plan?.target?.weights;
  if (!weights) return null;
  const entries = Object.values(weights);
  if (!entries.length) return 0;
  return entries.reduce((sum, w) => sum + (Number.isFinite(w) ? w : 0), 0);
}

function PlanTimelineBlock({
  plan,
  badge,
  accent,
  expanded,
  onToggleExpand,
  symbols,
}: {
  plan: PaperPlan;
  badge: string;
  accent?: boolean;
  expanded: boolean;
  onToggleExpand: () => void;
  symbols?: Record<string, SymbolMeta> | null;
}) {
  const at = formatStamp(plan.created_at ?? plan.as_of);
  const summary = planSummary(plan);
  const orders = plan.orders;
  const decisions = plan.decisions ?? [];
  const totalOrders = orders.length;
  const shownOrders = expanded ? orders : orders.slice(0, LOG_PREVIEW_ITEMS);
  const hiddenCount = totalOrders - shownOrders.length;
  const nm = (sym: string) => symbols?.[sym]?.name || null;

  return <div className={`paper-log-entry${accent ? ' is-pending' : ''}`}>
    <div className="paper-log-head">
      <div className="paper-log-title">
        <Tag tone={accent ? 'blue' : undefined}>{badge}</Tag>
        <span className="paper-log-session">适用交易日 <b className="mono">{plan.next_session}</b></span>
      </div>
      <time className="paper-log-time mono">{at}</time>
    </div>
    <div className="paper-log-items">
      {plan.waiting_since && <div><time>{formatStamp(plan.waiting_since)}</time> · 等待连续交易报价</div>}
      {plan.events?.map((e,i) => <div key={i}>{formatStamp(e.at)} · <SymbolLink symbol={e.symbol} name={nm(e.symbol)} /> · {orderState[e.reason] ?? e.reason} · 余 {e.shares} 股</div>)}
      {plan.incidents?.map((incident, i) => <div key={i}><time>{formatStamp(incident.at)}</time> · 执行异常 · {incident.error}</div>)}
      {plan.submission && <div>
        <time>{formatStamp(plan.submission.at)}</time> · 提交 {plan.submission.orders.length} 笔 · 当时冻结 {reserved(plan.submission.reserved_cash)}
        {plan.submission.orders.map((o, i) => <div key={i}><SymbolLink symbol={o.symbol} name={nm(o.symbol)} /> · {o.side === 'buy' ? '限价买入' : '限价卖出'} {o.shares} 股 · ¥{o.limit}</div>)}
        {plan.submission.cancelled.map((o, i) => <div key={i}><SymbolLink symbol={o.symbol} name={nm(o.symbol)} /> · 未受理 · {o.reason}</div>)}
      </div>}
      {shownOrders.map((o, i) => {
        const isBuy = o.side.toLowerCase() === 'buy';
        return <div className="paper-log-line" key={`${o.symbol}-${i}`}>
          <Tag tone={isBuy ? 'red' : 'green'}>{isBuy ? '准备买入' : '准备卖出'}</Tag>
          <span className="paper-sym"><SymbolLink symbol={o.symbol} name={nm(o.symbol)} /></span>
          <span className="num">{o.shares.toLocaleString('zh-CN')} 股</span>
          {o.reason && <span className="faint paper-reason">{o.reason}</span>}
        </div>;
      })}
      {decisions.map(d => <div className="paper-log-line" key={`dec-${d.symbol}`}>
        <Tag tone={d.status === 'skipped' ? 'amber' : undefined}>{d.status === 'skipped' ? '跳过' : '保持持仓'}</Tag>
        <span className="paper-sym"><SymbolLink symbol={d.symbol} name={nm(d.symbol)} /></span>
        <span className="muted paper-reason">{d.reason}</span>
      </div>)}
      {!totalOrders && !decisions.length && <div className="paper-log-empty">什么都不做 · 无委托</div>}
    </div>
    {totalOrders > LOG_PREVIEW_ITEMS && <button type="button" className="link paper-log-more" onClick={onToggleExpand}>
      {expanded ? '收起委托明细' : `展开全部 ${totalOrders} 条委托（还有 ${hiddenCount} 条 · ${summary.text}）`}
    </button>}
  </div>;
}

function ExecutionReport({plan, cancelled, trades, complete, comparison, pending}: {
  pending: WorkingOrder[]; plan: PaperPlan; cancelled: PaperOrder[]; trades: PaperTrade[]; complete: boolean; comparison?: BacktestComparison;
}) {
  const submission = plan.submission;
  const quotes = Object.values(submission?.observations ?? {});
  const delay = (samples: number[]) => {
    const valid = samples.filter(n => Number.isFinite(n) && n >= 0);
    return valid.length ? `${(Math.min(...valid) / 1000).toFixed(2)}–${(Math.max(...valid) / 1000).toFixed(2)} 秒` : '暂无样本';
  };
  const count = (reason: string) => cancelled.filter(o => o.reason === reason).length;
  const results = [
    ['同单回测', comparison ? `回测成交 ${comparison.fills} 笔 · 回测盈亏 ¥${comparison.pnl.toFixed(2)} · 模拟盈亏 ¥${(comparison.pnl + comparison.delta).toFixed(2)} · 模拟减回测 ¥${comparison.delta.toFixed(2)}（${comparison.delta_bps.toFixed(2)} 基点）` : '暂无同日起始账户与委托的收盘对照'],
    ...(comparison?.quantity !== undefined && comparison.price !== undefined && comparison.fees !== undefined
      ? [['差额来源', `成交数量 ¥${comparison.quantity.toFixed(2)} · 成交价格 ¥${comparison.price.toFixed(2)} · 费用 ¥${comparison.fees.toFixed(2)}`]] : []),
    ['盘口撮合', `${trades.length} 笔成交 · ${pending.length} 笔挂单 · ${count('day_expired')} 笔到期 · ${count('insufficient_book_depth')} 笔因挂量不足撤余单`],
    ...pending.map(o => [o.symbol, `${o.side === 'buy' ? '买' : '卖'} · 限价 ¥${o.limit} · 余 ${o.shares} 股 · ${o.side === 'buy' ? '冻结 ' + reserved(o.reserved_cash) : '冻结 ' + o.shares + ' 股'} · ${orderState[o.reason ?? ''] ?? o.reason ?? '已受理'}`]),
    ['延迟', `提交至新报价 ${delay(quotes.map(o => Date.parse(o.quote.data_at) - Date.parse(submission!.at)))} · 报价至程序收到 ${delay(quotes.map(o => Date.parse(o.received_at) - Date.parse(o.quote.data_at)))} · 券商回报未测`],
    ['停牌／涨跌停', `停牌或零量 ${count('suspended_or_zero_volume')} 笔 · 超出委托限价 ${count('limit_not_marketable')} 笔 · 交易所停牌及封板状态未核实`],
    ['资金占用', submission ? `提交时冻结 ${reserved(submission.reserved_cash)} · 余额不足 ${count('insufficient_cash')} 笔` : '尚无冻结记录'],
    ['盘中异常', `采样超时 ${count('quote_timeout')} 笔 · 缺有效对手报价 ${count('no_fresh_opposite_quote')} 笔 · 错过执行 ${count('execution_window_missed')} 笔 · 异常日志 ${plan.incidents?.length ?? 0} 条`],
  ];
  return <table className="tbl paper-tbl"><thead><tr><th>执行诊断</th><th>{plan.next_session} · {complete ? '已执行完毕' : '执行中'}</th></tr></thead>
    <tbody>{results.map(([label, value], i) => <tr key={i}><th scope="row">{label}</th><td style={{whiteSpace:'normal'}}>{value}</td></tr>)}</tbody></table>;
}

function useBenchmark(id: string, start?: string, end?: string) {
  return useOperation<BenchmarkSeries>(`apple:paper:${id}`, 'research.benchmark',
    {id, start, end}, !!start && !!end && start !== end, true, {fresh: 300_000}).value;
}

export default function Paper() {
  const [viewModeOverride, setViewMode] = useState<ViewMode | null>(null);
  const [selectedArenaId, setSelectedArenaId] = useState<string | null>(null);
  const [chartAnchor, setChartAnchor] = useState<ChartAnchor>('account');
  const [showCashflow, setShowCashflow] = useState(false);
  const [cfAmount, setCfAmount] = useState('');
  const [cfNote, setCfNote] = useState('');
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<{tone: 'info' | 'error'; text: string} | null>(null);

  const ledgerInput = useMemo(
    () => (viewModeOverride === 'arena' && selectedArenaId ? {ledger_id: `arena:${selectedArenaId}`} : {}),
    [viewModeOverride, selectedArenaId],
  );
  const reportKey = viewModeOverride === 'arena' && selectedArenaId ? `apple:paper:arena:${selectedArenaId}` : 'apple:paper';
  const report = useOperation<PaperReport>(reportKey, 'paper.report', ledgerInput, true, true, {fresh: 30_000});
  const selectOp = useOperation<Record<string, unknown>>('apple:paper:select', 'paper.select', {}, false);
  const reconcileOp = useOperation<{reason?: string; arenas_enrolled?: string[]}>('apple:paper:reconcile', 'paper.reconcile', {}, false);
  const advanceOp = useOperation<PaperReport>('apple:paper:advance', 'paper.advance', {}, false);
  const {invoke: refresh} = report;

  const [tabOverride, setTabOverride] = useState<BlotterTab | null>(null);
  const [logFilter, setLogFilter] = useState<LogFilter>('all');
  const [query, setQuery] = useState('');
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});
  const [visibleDays, setVisibleDays] = useState(LOG_PAGE_DAYS);
  const [visibleLedger, setVisibleLedger] = useState(LEDGER_PAGE_ROWS);

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try { if (!document.hidden) await refresh(); }
      finally { if (active) timer = setTimeout(poll, 30_000); }
    };
    timer = setTimeout(poll, 30_000);
    return () => { active = false; clearTimeout(timer); };
  }, [refresh]);

  const value = report.value;
  const workspace = value?.workspace ?? null;
  const hasDualTrack = Boolean(workspace);
  const viewMode: ViewMode = viewModeOverride ?? (workspace?.selected_ledger?.startsWith('arena:') ? 'arena' : 'live');
  const arenas = useMemo(() => workspace?.arenas ?? [], [workspace]);
  const pendingPromotion = workspace?.pending_promotion ?? value?.pending_promotion ?? null;
  const activeArenaId = selectedArenaId ?? (workspace?.selected_ledger?.startsWith('arena:') ? workspace.selected_ledger.slice(6) : arenas[0]?.arena_id ?? null);

  // Auto-select the first arena when entering Arena view without an explicit selection
  useEffect(() => {
    if (viewMode === 'arena' && arenas.length > 0 && (!selectedArenaId || !arenas.some(a => a.arena_id === selectedArenaId))) {
      setSelectedArenaId(arenas[0].arena_id);
    }
  }, [viewMode, arenas, selectedArenaId]);

  const isStandbyLive = hasDualTrack && viewMode === 'live' && !value?.strategy && value?.status === 'standby';

  const allRows = useMemo(() => value?.rows ?? [], [value]);
  const strategyStart = value?.strategy_started_at ?? null;
  const rows = useMemo(() => {
    if (viewMode === 'live' && chartAnchor === 'strategy' && strategyStart) {
      const sliced = allRows.filter(r => r.at >= strategyStart);
      if (sliced.length > 0) return sliced;
    }
    return allRows;
  }, [allRows, viewMode, chartAnchor, strategyStart]);
  const hasRows = allRows.length > 0;
  const session = value?.session ?? null;
  const live = value?.live ?? null;
  const plan = value?.plan ?? null;

  const chartPoints = useMemo(() => {
    const pts: {at: string; equity: number; nav?: number}[] = rows.map(r => ({at: r.at, equity: r.equity, nav: r.nav}));
    if (live && rows.length > 0 && live.at > rows[rows.length - 1].at) {
      const u = value?.units;
      pts.push({at: live.at, equity: live.equity, nav: u && u > 0 ? live.equity / u : undefined});
    }
    return pts;
  }, [rows, live, value?.units]);

  const start = rows.length > 0 ? rows[0].at : undefined;
  const end = rows.length > 0 ? rows[rows.length - 1].at : undefined;

  // Arena multi-strategy horse-race date span
  const arenaSpan = useMemo(() => {
    let minD: string | undefined;
    let maxD: string | undefined;
    for (const a of arenas) {
      if (a.curve.length) {
        const s = a.curve[0].at;
        const e = a.curve[a.curve.length - 1].at;
        if (!minD || s < minD) minD = s;
        if (!maxD || e > maxD) maxD = e;
      }
    }
    return {start: minD, end: maxD};
  }, [arenas]);

  const nasdaq = useBenchmark(BENCHMARKS[0].id, start, end);
  const hs300 = useBenchmark(BENCHMARKS[1].id, start, end);
  const sse = useBenchmark(BENCHMARKS[2].id, start, end);
  const chinext = useBenchmark(BENCHMARKS[3].id, start, end);
  const arenaNasdaq = useBenchmark(BENCHMARKS[0].id, viewMode === 'arena' ? arenaSpan.start : undefined, viewMode === 'arena' ? arenaSpan.end : undefined);

  const arenaCompareOption = useMemo(() => {
    if (viewMode !== 'arena' || !arenas.length) return null;
    const dateSet = new Set<string>();
    for (const a of arenas) {
      for (const p of a.curve) dateSet.add(day(p.at));
    }
    const dates = Array.from(dateSet).sort();
    if (!dates.length) return null;
    const byDate = new Map(dates.map((d, i) => [d, i]));
    const lines: Record<string, unknown>[] = [];
    arenas.forEach((arena, idx) => {
      if (!arena.curve.length) return;
      const baseNav = arena.curve[0].nav || 1;
      const vals: (number | null)[] = new Array(dates.length).fill(null);
      for (const p of arena.curve) {
        const slot = byDate.get(day(p.at));
        if (slot !== undefined) vals[slot] = p.nav / baseNav;
      }
      const color = ARENA_COLORS[idx % ARENA_COLORS.length];
      const isSelected = arena.arena_id === activeArenaId;
      lines.push({
        name: arena.label,
        type: 'line',
        data: vals,
        showSymbol: dates.length <= 6,
        symbolSize: isSelected ? 6 : 4,
        connectNulls: true,
        lineStyle: {width: isSelected ? 2.5 : 1.5, color, opacity: isSelected ? 1 : 0.72},
        itemStyle: {color},
        z: isSelected ? 6 : 4,
      });
    });
    const ndqPts = arenaNasdaq?.points ?? [];
    if (ndqPts.length) {
      const base = ndqPts[0].close;
      const vals: (number | null)[] = new Array(dates.length).fill(null);
      for (const p of ndqPts) {
        const slot = byDate.get(day(p.at));
        if (slot !== undefined && base) vals[slot] = p.close / base;
      }
      lines.push({
        name: '纳斯达克',
        type: 'line',
        data: vals,
        showSymbol: dates.length <= 6,
        symbolSize: 4,
        connectNulls: true,
        lineStyle: {width: 1.3, type: 'dashed', color: '#8154a8'},
        itemStyle: {color: '#8154a8'},
        z: 2,
      });
    }
    return {
      backgroundColor: 'transparent', animation: false,
      grid: {left: 52, right: 12, top: 32, bottom: 22},
      legend: {type: 'scroll', top: 0, left: 0, right: 0, itemWidth: 10, itemHeight: 2, textStyle: {color: '#6e6e73', fontSize: 11}},
      tooltip: {
        trigger: 'axis' as const, backgroundColor: 'rgba(255,255,255,0.94)', borderColor: '#e8e8ed',
        textStyle: {color: '#1d1d1f', fontSize: 12},
        extraCssText: 'box-shadow:0 8px 24px rgba(0,0,0,0.08);border-radius:10px;backdrop-filter:blur(12px);',
        valueFormatter: (raw: unknown) => (typeof raw === 'number' ? `${(raw * 100 - 100).toFixed(2)}%` : '—'),
      },
      xAxis: {type: 'category' as const, data: dates, axisLine: {lineStyle: {color: '#e8e8ed'}}, axisTick: {show: false}, axisLabel: {color: MUTED, fontSize: 10}},
      yAxis: {scale: true, axisLine: {show: false}, axisTick: {show: false}, splitLine: {lineStyle: {color: '#f0f0f4', type: 'dashed'}}, axisLabel: {color: MUTED, fontSize: 10, formatter: (raw: number) => percent(raw - 1)}},
      series: lines,
    };
  }, [viewMode, arenas, activeArenaId, arenaNasdaq]);

  async function runAction(tag: string, fn: () => Promise<void>, okText?: string) {
    setActionBusy(tag);
    setActionMsg(null);
    try {
      await fn();
      await refresh();
      if (okText) setActionMsg({tone: 'info', text: okText});
    } catch (err) {
      setActionMsg({tone: 'error', text: err instanceof Error ? err.message : String(err)});
    } finally {
      setActionBusy(null);
    }
  }

  async function handleCashflowSubmit(e: React.FormEvent) {
    e.preventDefault();
    const num = Number(cfAmount);
    if (!Number.isFinite(num) || Math.abs(num) < 1) {
      setActionMsg({tone: 'error', text: '请输入非零金额（正数转入，负数取出）'});
      return;
    }
    await runAction('cashflow', async () => {
      await selectOp.invoke({action: 'cashflow', amount: num, note: cfNote.trim()});
      setCfAmount('');
      setCfNote('');
      setShowCashflow(false);
    }, `已记录${num > 0 ? '转入' : '取出'} ¥${Math.abs(num).toLocaleString('zh-CN')}（按当前净值折算份额，TWR 净值无跳变）`);
  }
  const option = useMemo(() => {
    const series = [nasdaq, hs300, sse, chinext];
    if (!chartPoints.length) return null;
    const dates = chartPoints.map(row => day(row.at));
    const lines: Record<string, unknown>[] = [{
      name: '方法', type: 'line', data: normalized(chartPoints), showSymbol: chartPoints.length <= 5,
      symbolSize: 5,
      lineStyle: {width: 2.2, color: '#1d1d1f'}, itemStyle: {color: '#1d1d1f'},
      areaStyle: {
        color: {
          type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
          colorStops: [{offset: 0, color: 'rgba(29,29,31,0.07)'}, {offset: 1, color: 'rgba(29,29,31,0)'}],
        },
      },
      z: 5,
    }];
    const byDate = new Map(dates.map((date, index) => [date, index]));
    for (const [index, item] of BENCHMARKS.entries()) {
      const points = series[index]?.points ?? [];
      if (!points.length) continue;
      const base = points[0].close;
      const values: (number | null)[] = new Array(dates.length).fill(null);
      for (const point of points) {
        const slot = byDate.get(day(point.at));
        if (slot !== undefined && base) values[slot] = point.close / base;
      }
      lines.push({
        name: item.name, type: 'line', data: values, showSymbol: chartPoints.length <= 5, symbolSize: 4, connectNulls: true,
        lineStyle: {width: 1.25, color: item.color}, itemStyle: {color: item.color}, z: 3,
      });
    }
    return {
      backgroundColor: 'transparent', animation: false,
      grid: {left: 56, right: 14, top: 36, bottom: 26},
      legend: {type: 'scroll', top: 0, left: 0, right: 0, itemWidth: 10, itemHeight: 2, textStyle: {color: '#6e6e73', fontSize: 11}},
      tooltip: {
        trigger: 'axis' as const, backgroundColor: 'rgba(255,255,255,0.94)', borderColor: '#e8e8ed',
        textStyle: {color: '#1d1d1f', fontSize: 12},
        extraCssText: 'box-shadow:0 8px 24px rgba(0,0,0,0.08);border-radius:10px;backdrop-filter:blur(12px);',
        valueFormatter: (raw: unknown) => (typeof raw === 'number' ? `${(raw * 100 - 100).toFixed(2)}%` : '—'),
      },
      xAxis: {type: 'category' as const, data: dates, axisLine: {lineStyle: {color: '#e8e8ed'}},
        axisTick: {show: false}, axisLabel: {color: MUTED, fontSize: 10}},
      yAxis: {scale: true, axisLine: {show: false}, axisTick: {show: false},
        splitLine: {lineStyle: {color: '#f0f0f4', type: 'dashed'}}, axisLabel: {color: MUTED, fontSize: 10,
          formatter: (raw: number) => percent(raw - 1)}},
      series: lines,
    };
  }, [chartPoints, nasdaq, hs300, sse, chinext]);

  const activePositions = live?.positions ?? session?.positions ?? value?.today?.positions;
  const cash = live?.cash ?? session?.cash ?? value?.today?.cash ?? null;
  const equity = live?.equity ?? value?.today?.equity ?? null;
  const change = live ? live.change : (value?.change ?? null);
  const changePct = live ? live.change_pct : (value?.change_pct ?? null);
  const sinceStartPct = live ? live.since_start_pct : (value?.since_start_pct ?? null);
  const pnlTone = change === null || change === 0 ? undefined : change > 0 ? 'up' : 'down';
  const totalTone = sinceStartPct === null || sinceStartPct === 0 ? undefined : sinceStartPct > 0 ? 'up' : 'down';
  const asOf = end ? day(end) : null;
  const liveMarks = live?.marks ?? null;
  const symbols = value?.symbols ?? null;
  const nameOf = (sym: string) => liveMarks?.[sym]?.name || symbols?.[sym]?.name || null;

  const latestRow = allRows[allRows.length - 1];
  const costBasis = useMemo(() => {
    const out: Record<string, number> = {};
    for (const r of allRows) {
      for (const t of r.trades ?? []) {
        if (t.side.toLowerCase() === 'buy' && Number.isFinite(t.price) && t.price > 0) out[t.symbol] = t.price;
      }
    }
    for (const [k, v] of Object.entries(latestRow?.cost_basis ?? value?.today?.cost_basis ?? {})) {
      if (Number.isFinite(v) && v > 0) out[k] = v;
    }
    for (const [k, v] of Object.entries(session?.cost_basis ?? {})) {
      if (Number.isFinite(v) && v > 0) out[k] = v;
    }
    return out;
  }, [allRows, latestRow, value?.today?.cost_basis, session?.cost_basis]);
  const closingMarks = latestRow?.closing_marks ?? value?.today?.closing_marks ?? null;

  const held = useMemo(() => {
    const entries = Object.entries(activePositions ?? {}).filter(([, shares]) => shares > 0);
    if (liveMarks) {
      return entries.sort((a, b) => (liveMarks[b[0]]?.pnl ?? 0) - (liveMarks[a[0]]?.pnl ?? 0) || a[0].localeCompare(b[0]));
    }
    return entries.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [activePositions, liveMarks]);

  const latest = session ?? rows[rows.length - 1];
  const pendingExecution = plan && (plan.submission || plan.waiting_since || plan.incidents?.length) ? plan : null;
  const executionPlan = pendingExecution ?? (latest?.source === 'sina_best_quote' || latest?.source === 'no_execution' ? latest.executed_plan : null);
  const tab: BlotterTab = tabOverride ?? (executionPlan ? 'execution' : session && held.length > 0 && !plan?.orders.length ? 'positions' : 'orders');

  const exposure = equity && cash !== null && equity > 0 ? Math.max(0, Math.min(1, (equity - cash) / equity)) : null;
  const planWeights = plan?.target?.weights ?? null;
  const nextExposure = useMemo(() => targetExposure(plan), [plan]);
  const nextSummary = plan ? planSummary(plan) : null;
  const sessionTrades = session?.trades ?? [];
  const sessionCancelled = session?.cancelled ?? [];

  const orderBySymbol = useMemo(() => {
    const map = new Map<string, PaperOrder>();
    for (const o of plan?.orders ?? []) map.set(o.symbol, o);
    return map;
  }, [plan]);

  const reversedRows = useMemo(() => {
    const list: {row: PaperRow; prevEquity: number | null; dayDelta: number | null; dayPct: number | null}[] = [];
    for (let i = allRows.length - 1; i >= 0; i--) {
      const row = allRows[i];
      const prev = i > 0 ? allRows[i - 1].equity : null;
      const dayDelta = prev !== null ? row.equity - prev : null;
      const dayPct = prev !== null && prev > 0 ? (row.equity - prev) / prev : null;
      list.push({row, prevEquity: prev, dayDelta, dayPct});
    }
    return list;
  }, [allRows]);

  const trimmedQuery = query.trim().toLowerCase();
  const filteredOrders = useMemo(() => {
    const list = plan?.orders ?? [];
    if (!trimmedQuery) return list;
    return list.filter(o => {
      const nm = (symbols?.[o.symbol]?.name ?? '').toLowerCase();
      return o.symbol.toLowerCase().includes(trimmedQuery) || nm.includes(trimmedQuery) || (o.reason ?? '').toLowerCase().includes(trimmedQuery);
    });
  }, [plan, symbols, trimmedQuery]);

  const filteredHeld = useMemo(() => {
    if (!trimmedQuery) return held;
    return held.filter(([sym]) => {
      const nm = (liveMarks?.[sym]?.name ?? symbols?.[sym]?.name ?? '').toLowerCase();
      return sym.toLowerCase().includes(trimmedQuery) || nm.includes(trimmedQuery);
    });
  }, [held, liveMarks, symbols, trimmedQuery]);

  const filteredLogDays = useMemo(() => {
    if (logFilter === 'trades') {
      return reversedRows.filter(({row}) => (row.trades?.length ?? 0) > 0 || (row.cancelled?.length ?? 0) > 0);
    }
    if (logFilter === 'plans') {
      return reversedRows.filter(({row}) => Boolean(row.executed_plan));
    }
    return reversedRows;
  }, [reversedRows, logFilter]);

  const toggleExpand = (key: string) => setExpandedKeys(prev => ({...prev, [key]: !prev[key]}));

  const strategyLabel = value?.label || (value?.strategy ? value.strategy.split('.').pop() : value?.config?.replace(/\.json$/i, ''));
  const metaParts = [
    value?.paper_start ? `${day(value.paper_start)} 开户` : null,
    hasRows ? `已运行 ${allRows.length} 个交易日` : null,
  ].filter(Boolean);

  const jobStatus = value?.job?.status;
  const phaseLabel = live?.phase === 'lunch' ? '午间休市' : live?.phase === 'post_close' ? '已收盘待终算' : '盘中实时';
  const quoteClock = live?.quote_at ? formatStamp(live.quote_at).slice(11, 19) : null;
  const showSearch = (tab === 'orders' && (plan?.orders.length ?? 0) > 8) || (tab === 'positions' && held.length > 8);
  const selectedArena = viewMode === 'arena' ? arenas.find(a => a.arena_id === activeArenaId) ?? null : null;

  return <div className={`paper-shell${hasDualTrack && viewMode === 'arena' ? ' is-arena' : ''}`} data-od-id="paper-page">
    <PageHead
      title={hasDualTrack ? (viewMode === 'live' ? '真正实盘' : '模拟实盘') : '模拟实盘'}
      subtitle={isStandbyLive ? (
        <>纯现金待命 · 唯一实盘席位 · 等待首位模拟策略按频率毕业后切入{metaParts.length ? ` · ${metaParts.join(' · ')}` : ''}</>
      ) : (strategyLabel || metaParts.length) ? <>
        {value?.strategy ? (
          <button type="button" className="link" onClick={() => go({name: 'strategy', key: value.strategy!})}>
            {strategyLabel} ›
          </button>
        ) : strategyLabel}
        {value?.graduation && <> · <Tag tone={STAGE_META[value.graduation.stage].tone}>{value.graduation.frequency_label} · {STAGE_META[value.graduation.stage].label}</Tag></>}
        {strategyLabel && metaParts.length > 0 && ' · '}
        {metaParts.join(' · ')}
      </> : null}
      actions={<>
        {hasDualTrack && (
          <Segmented
            label="账户模式切换"
            value={viewMode}
            onChange={next => { setViewMode(next); setTabOverride(null); setActionMsg(null); }}
            options={[
              {value: 'live', label: pendingPromotion ? '真正实盘 · 待批' : '真正实盘'},
              {value: 'arena', label: `模拟实盘 (${arenas.length})`},
            ]}
          />
        )}
        {live && <span className="paper-job-pill"><Lamp level="ok" active={live.phase === 'trading'}/>{phaseLabel}{quoteClock ? ` · ${quoteClock}` : ''}</span>}
        {jobStatus === 'running' && <span className="paper-job-pill"><Lamp level="ok" active/>正在更新账户与决策</span>}
        {jobStatus === 'failed' && <Tag tone="red">决策更新失败</Tag>}
        {asOf && !live && <span className="faint num" style={{fontSize: 12}}>最新结算 {asOf}</span>}
        {hasDualTrack && viewMode === 'arena' && (
          <button
            type="button"
            className="btn sm"
            disabled={actionBusy !== null}
            onClick={() => void runAction('reconcile', async () => {
              await reconcileOp.invoke({dry_run: false});
              await advanceOp.invoke({config: 'auto'});
            }, '已完成健康策略体检与入场，并启动全部并行模拟盘推进')}
          >{actionBusy === 'reconcile' ? '体检中…' : '自动体检与推进'}</button>
        )}
        <button type="button" className="btn sm" disabled={report.status === 'pending'} onClick={() => void refresh()}>刷新</button>
      </>}
    />

    {actionMsg && <Notice tone={actionMsg.tone === 'error' ? 'error' : undefined}>{actionMsg.text}</Notice>}
    {value?.job?.status === 'failed' && <Notice tone="error">决策更新失败 · {value.job.error}</Notice>}

    {/* Pending Graduation Promotion Approval Banner (Live view) */}
    {hasDualTrack && viewMode === 'live' && pendingPromotion && (
      <div className="card paper-promo-banner" role="region" aria-label="策略毕业晋升审批">
        <div className="paper-promo-body">
          <div className="paper-promo-title">
            <Tag tone="green">模拟盘已毕业 · 待确认切入实盘</Tag>
            <b>{pendingPromotion.label}</b>
            <span className="muted num">
              {pendingPromotion.graduation.frequency_label} · {pendingPromotion.graduation.days}/{pendingPromotion.graduation.min_days} 日 · {pendingPromotion.graduation.rebalances}/{pendingPromotion.graduation.min_rebalances} 次调仓
            </span>
          </div>
          <div className="muted" style={{fontSize: 12, marginTop: 4}}>{pendingPromotion.reason}</div>
        </div>
        <div className="inline">
          <button
            type="button"
            className="btn sm primary"
            disabled={actionBusy !== null}
            onClick={() => void runAction('promote', async () => {
              await selectOp.invoke({action: 'promote_confirm', arena_id: pendingPromotion.arena_id});
            }, `已将 ${pendingPromotion.label} 正式切入真正实盘`)}
          >{actionBusy === 'promote' ? '切入中…' : '确认切入真正实盘'}</button>
          <button
            type="button"
            className="btn sm"
            disabled={actionBusy !== null}
            onClick={() => void runAction('dismiss', async () => {
              await selectOp.invoke({action: 'promote_dismiss'});
            }, '已暂缓本次晋升审批')}
          >暂不切换</button>
        </div>
      </div>
    )}

    {/* Parallel Paper Arena Horse-Race Overview Strip */}
    {hasDualTrack && viewMode === 'arena' && (
      <section className="paper-arena-overview" aria-label="并行模拟实盘总览">
        <Card className="paper-arena-chart" title="并行策略净值赛马" hint={arenaSpan.start ? `${day(arenaSpan.start)} 起 · 全部达标策略同步模拟` : '等待首次推进'}>
          <div className="paper-arena-chart-body">
            {arenaCompareOption ? <Chart option={arenaCompareOption} height="100%"/> : <Empty>尚无多日曲线，次日收盘后自动绘制。</Empty>}
          </div>
        </Card>

        <Card className="paper-arena-list" flush title={`孵化池 (${arenas.length})`} extra={<span className="faint" style={{fontSize: 11}}>点击行查看该策略明细 · 观察期按调仓频率自动计算</span>}>
          <div className="paper-scroll">
            {!arenas.length ? <Empty>暂无模拟策略，点击右上角「自动体检与推进」自动发现并入场。</Empty> : (
              <table className="tbl paper-tbl">
                <thead><tr>
                  <th>策略</th>
                  <th className="right">累计收益</th>
                  <th className="right">最大回撤</th>
                  <th className="right">滑点偏差</th>
                  <th>频率与毕业进度</th>
                  <th className="right">状态</th>
                </tr></thead>
                <tbody>
                  {arenas.map((arena, idx) => {
                    const g = arena.graduation;
                    const activeRow = arena.arena_id === activeArenaId;
                    const ret = arena.live?.since_start_pct ?? g.total_return ?? arena.since_start_pct;
                    const retTone = ret === null || ret === 0 ? '' : ret > 0 ? ' up' : ' down';
                    const sm = STAGE_META[g.stage] ?? {label: g.stage};
                    return <tr
                      key={arena.arena_id}
                      className={activeRow ? 'paper-arena-row is-selected' : 'paper-arena-row'}
                      onClick={() => { setSelectedArenaId(arena.arena_id); setTabOverride(null); }}
                    >
                      <td>
                        <div className="paper-arena-name">
                          <span className="paper-arena-dot" style={{background: ARENA_COLORS[idx % ARENA_COLORS.length]}}/>
                          <span style={{fontWeight: activeRow ? 620 : 520}}>{arena.label}</span>
                        </div>
                        <div className="faint" style={{fontSize: 11, paddingLeft: 14}}>
                          {g.frequency_label}（{g.rebalance_days}日）
                          {arena.backtest_meta?.oos_sharpe ? ` · 回测夏普 ${arena.backtest_meta.oos_sharpe.toFixed(2)}` : ''}
                        </div>
                      </td>
                      <td className={`right num${retTone}`}>{ret !== null ? signedPct(ret) : '—'}</td>
                      <td className="right num muted">{g.max_drawdown !== null ? percent(g.max_drawdown) : '—'}</td>
                      <td className="right num muted">{g.avg_drift_bps !== null ? `${g.avg_drift_bps.toFixed(1)} bp` : '—'}</td>
                      <td>
                        <div className="paper-grad-cell">
                          <div className="paper-grad-text num">
                            <span>{g.days}/{g.min_days} 日 · {g.rebalances}/{g.min_rebalances} 调仓</span>
                            <span className="faint">{Math.round(g.progress * 100)}%</span>
                          </div>
                          <span className="paper-grad-bar" aria-hidden="true"><span style={{width: `${Math.max(4, Math.round(g.progress * 100))}%`}}/></span>
                        </div>
                      </td>
                      <td className="right" onClick={e => e.stopPropagation()}>
                        <div className="inline" style={{justifyContent: 'flex-end', gap: 6}}>
                          <Tag tone={sm.tone}>{sm.label}</Tag>
                          {g.ready ? (
                            <button
                              type="button"
                              className="btn sm primary"
                              disabled={actionBusy !== null}
                              onClick={() => void runAction(`promote:${arena.arena_id}`, async () => {
                                await selectOp.invoke({action: 'promote_confirm', arena_id: arena.arena_id});
                                setViewMode('live');
                              }, `已将 ${arena.label} 正式切入真正实盘`)}
                            >切入实盘</button>
                          ) : arena.arena_status !== 'disqualified' && (
                            <button
                              type="button"
                              className="link"
                              style={{fontSize: 11}}
                              disabled={actionBusy !== null}
                              onClick={() => void runAction(`toggle:${arena.arena_id}`, async () => {
                                const nextStatus = arena.arena_status === 'active' ? 'paused' : 'active';
                                await selectOp.invoke({action: 'arena_toggle', arena_id: arena.arena_id, status: nextStatus});
                              })}
                            >{arena.arena_status === 'active' ? '暂停' : '恢复'}</button>
                          )}
                        </div>
                      </td>
                    </tr>;
                  })}
                </tbody>
              </table>
            )}
          </div>
        </Card>
      </section>
    )}

    {/* Real Live Cashflow Drawer (Unitized TWR NAV) */}
    {hasDualTrack && viewMode === 'live' && showCashflow && (
      <form className="card paper-cf-bar" onSubmit={e => void handleCashflowSubmit(e)}>
        <div className="inline" style={{flexWrap: 'wrap', gap: 8}}>
          <b style={{fontSize: 13}}>实盘出入金登记</b>
          <span className="faint" style={{fontSize: 12}}>按当前净值折算份额（TWR 份额法），净值曲线零跳变，永远与纳指公平可比</span>
        </div>
        <div className="inline" style={{gap: 8, marginTop: 8, flexWrap: 'wrap'}}>
          <input
            type="number"
            step="100"
            className="input"
            style={{width: 170}}
            placeholder="金额（正数转入 / 负数取出）"
            value={cfAmount}
            onChange={e => setCfAmount(e.target.value)}
            required
          />
          <input
            type="text"
            className="input"
            style={{width: 200}}
            placeholder="备注（如：月度追加资金）"
            value={cfNote}
            onChange={e => setCfNote(e.target.value)}
          />
          <button type="submit" className="btn sm primary" disabled={actionBusy !== null}>确认登记</button>
          <button type="button" className="btn sm" onClick={() => setShowCashflow(false)}>取消</button>
        </div>
      </form>
    )}

    {report.error && <Card title="账本读取失败" extra={<button type="button" className="btn sm" onClick={() => void refresh()}>重试</button>}>
      <Empty>{report.error}</Empty>
    </Card>}
    {!value && !report.error && <Card title="模拟账户"><Empty busy>正在读取账本</Empty></Card>}
    {value && !hasRows && !report.error && <Card title="账本还是空的">
      <Empty>{hasDualTrack && viewMode === 'arena' && selectedArena ? `${selectedArena.label} 已加入孵化池，下次盘后自动开立首日并生成明日委托。` : '运行一次 lianghua --paper 冻结配置.json 写入第一天。'}</Empty>
    </Card>}

    {hasRows && <>
      {/* Top KPI summary bar: fixed height, instant visual hierarchy */}
      <section className="paper-kpis" aria-label="账户概览">
        <div className="card paper-kpi">
          <div className="paper-kpi-head">
            <span className="paper-kpi-label">{isStandbyLive ? `${asOf} · 实盘状态` : live ? `${live.at} · 盘中盈亏` : `${asOf} · 当日盈亏`}</span>
            {isStandbyLive
              ? <Tag>待命</Tag>
              : changePct !== null && <Tag tone={pnlTone === 'up' ? 'red' : pnlTone === 'down' ? 'green' : undefined}>{signedPct(changePct)}</Tag>}
          </div>
          <div className={`paper-kpi-val num${pnlTone ? ' ' + pnlTone : ''}`}>{isStandbyLive ? '纯现金待命' : signedMoney(change)}</div>
          <div className="paper-kpi-foot">
            {isStandbyLive ? '未毕业前空仓，诚实记录机会成本'
              : live && value?.today ? `较 ${asOf} 收盘 ${money(value.today.equity)}`
              : value?.previous ? `较 ${day(value.previous.at)} ${money(value.previous.equity)}` : '开户首日'}
          </div>
        </div>

        <div className="card paper-kpi">
          <div className="paper-kpi-head">
            <span className="paper-kpi-label">{live ? '实时总权益' : (hasDualTrack && viewMode === 'live' ? '实盘总资产' : '总权益')}</span>
            {value?.nav ? <Tag tone={totalTone === 'up' ? 'red' : totalTone === 'down' ? 'green' : undefined}>净值 {value.nav.toFixed(4)} ({signedPct(sinceStartPct)})</Tag>
              : sinceStartPct !== null && <Tag tone={totalTone === 'up' ? 'red' : totalTone === 'down' ? 'green' : undefined}>累计 {signedPct(sinceStartPct)}</Tag>}
          </div>
          <div className="paper-kpi-val num">{money(equity)}</div>
          <div className="paper-kpi-foot">
            {value?.net_invested && value.cashflows?.length
              ? `净投入 ${money(value.net_invested)} · 盈亏 ${signedMoney(value.total_pnl)}`
              : value?.initial_cash ? `初始资金 ${money(value.initial_cash)}` : `已运行 ${allRows.length} 日`}
          </div>
        </div>

        <div className="card paper-kpi">
          <div className="paper-kpi-head">
            <span className="paper-kpi-label">持仓与现金</span>
            {hasDualTrack && viewMode === 'live'
              ? <button type="button" className="link" style={{fontSize: 11}} onClick={() => setShowCashflow(v => !v)}>出入金</button>
              : exposure !== null && <span className="faint num" style={{fontSize: 11}}>仓位 {percent(exposure)}</span>}
          </div>
          <div className="paper-kpi-val num">持仓 {held.length} 只</div>
          <div className="paper-kpi-foot">
            <span>现金 {money(cash)}</span>
            {exposure !== null && <span className="paper-bar" aria-hidden="true"><span style={{width: `${Math.round(exposure * 100)}%`}}/></span>}
          </div>
        </div>

        <div className="card paper-kpi">
          <div className="paper-kpi-head">
            <span className="paper-kpi-label">{isStandbyLive ? '模拟孵化池' : session && !plan ? '今日委托结果' : '下日委托'}</span>
            <span className="faint mono" style={{fontSize: 11}}>{isStandbyLive ? `${arenas.length} 策略并行` : session && !plan ? session.at : (plan?.next_session ?? '')}</span>
          </div>
          <div className="paper-kpi-val num">
            {isStandbyLive ? (pendingPromotion ? '1 个待审批' : `${arenas.filter(a => a.arena_status === 'active').length} 策略在跑`)
              : session && !plan ? tradeSummary(sessionTrades)
              : !plan ? '等待策略决策' : nextSummary!.text}
          </div>
          <div className="paper-kpi-foot">
            {isStandbyLive ? (
              <button type="button" className="link" style={{fontSize: 11}} onClick={() => setViewMode('arena')}>查看并行赛马与毕业进度 ›</button>
            ) : session && !plan ? `委托已处理 · 15:00 收盘后终算`
              : !plan ? '收盘后自动生成'
              : nextExposure !== null ? `目标敞口 ${percent(nextExposure)} · ${plan.orders.length} 笔`
              : plan.orders.length ? `共 ${plan.orders.length} 笔委托` : '空仓观望 · 无委托'}
          </div>
        </div>
      </section>

      {/* Main bounded two-column cockpit: left chart+blotter, right timeline rail */}
      <div className="paper-grid">
        <div className="paper-left">
          <Card
            className="paper-chart-card"
            title={hasDualTrack && viewMode === 'live' ? '实盘净值 vs 基准' : '方法 vs 基准'}
            hint={chartPoints.length > 1 ? `TWR 累计收益率 · ${day(chartPoints[0].at)} 起${live ? '（含盘中实时）' : ''}` : undefined}
            extra={hasDualTrack && viewMode === 'live' && strategyStart ? (
              <Segmented
                label="对比锚点"
                value={chartAnchor}
                onChange={setChartAnchor}
                options={[
                  {value: 'account', label: '自开户日起'},
                  {value: 'strategy', label: '自策略上场起'},
                ]}
              />
            ) : undefined}
          >
            <div className="paper-chart-body">
              {chartPoints.length > 1 && option
                ? <Chart option={option} height="100%"/>
                : <Empty>第二个交易日起才有曲线。</Empty>}
            </div>
          </Card>

          <Card
            className="paper-blotter-card"
            flush
            title="账户明细"
            extra={<div className="inline">
              {showSearch && <input
                type="search"
                className="input paper-search"
                value={query}
                onChange={e => setQuery(e.target.value)}
                placeholder="筛选代码或名称…"
                aria-label="筛选证券代码或名称"
              />}
              <Segmented
                label="账户明细视图"
                value={tab}
                onChange={next => { setTabOverride(next); setQuery(''); }}
                options={[
                  {value: 'execution', label: '执行诊断'},
                  {value: 'orders', label: `下日委托 (${plan?.orders.length ?? 0})`},
                  {value: 'positions', label: `当前持仓 (${held.length})`},
                  {value: 'ledger', label: `历史净值 (${allRows.length})`},
                ]}
              />
            </div>}
          >
            <div className="paper-scroll">
              {tab === 'execution' && (executionPlan
                ? <ExecutionReport plan={executionPlan} trades={pendingExecution ? [] : latest?.trades ?? []}
                    cancelled={pendingExecution ? pendingExecution.submission?.cancelled ?? [] : latest?.cancelled ?? []}
                    comparison={!pendingExecution && !session ? allRows[allRows.length - 1]?.backtest : undefined}
                    pending={session?.pending ?? pendingExecution?.submission?.orders ?? []} complete={!pendingExecution && !session?.pending?.length} />
                : <Empty>暂无盘口执行记录</Empty>)}
              {tab === 'orders' && (
                isStandbyLive ? <Empty>真正实盘当前处于纯现金待命期 · 暂无委托（待首位模拟策略按频率毕业并确认后开始下单）</Empty>
                  : session && !plan ? <Empty>{`${session.at} 盘中委托已处理 · 15:00 收盘后生成下一交易日计划`}</Empty>
                  : !plan ? <Empty>等待策略决策</Empty>
                  : !plan.orders.length && !(plan.decisions?.length)
                    ? <Empty>适用交易日 {plan.next_session} · 什么都不做 · 无委托</Empty>
                    : <table className="tbl paper-tbl">
                        <thead><tr>
                          <th>方向</th>
                          <th>代码</th>
                          <th className="right">委托股数</th>
                          {planWeights && <th className="right">目标权重</th>}
                          <th>依据</th>
                        </tr></thead>
                        <tbody>
                          {filteredOrders.map((o, i) => {
                            const isBuy = o.side.toLowerCase() === 'buy';
                            const w = planWeights?.[o.symbol];
                            return <tr key={`${o.symbol}-${i}`} style={{cursor: 'pointer'}} onClick={() => openSymbol(o.symbol)}>
                              <td><Tag tone={isBuy ? 'red' : 'green'}>{isBuy ? '准备买入' : '准备卖出'}</Tag></td>
                              <td><SymbolLink symbol={o.symbol} name={nameOf(o.symbol)} /></td>
                              <td className="right num">{o.shares.toLocaleString('zh-CN')} 股</td>
                              {planWeights && <td className="right num muted">{w !== undefined ? percent(w) : '—'}</td>}
                              <td className="muted">{o.reason ?? '—'}</td>
                            </tr>;
                          })}
                          {plan.decisions?.map(d => <tr key={`d-${d.symbol}`} style={{cursor: 'pointer'}} onClick={() => openSymbol(d.symbol)}>
                            <td><Tag tone={d.status === 'skipped' ? 'amber' : undefined}>{d.status === 'skipped' ? '跳过' : '保持持仓'}</Tag></td>
                            <td><SymbolLink symbol={d.symbol} name={nameOf(d.symbol)} /></td>
                            <td className="right num faint">—</td>
                            {planWeights && <td className="right num faint">—</td>}
                            <td className="muted">{d.reason}</td>
                          </tr>)}
                          {!filteredOrders.length && !(plan.decisions?.length) && <tr>
                            <td colSpan={planWeights ? 5 : 4} className="muted" style={{textAlign: 'center', padding: 20}}>无匹配委托</td>
                          </tr>}
                        </tbody>
                      </table>
              )}

              {tab === 'positions' && (
                !held.length ? <Empty>当前空仓 · 现金 {money(cash)}</Empty>
                  : liveMarks
                    ? <table className="tbl paper-tbl">
                        <thead><tr>
                          <th>证券</th>
                          <th className="right">持仓</th>
                          <th className="right">成本价</th>
                          <th className="right">最新价</th>
                          <th className="right">市值</th>
                          <th className="right">实时盈亏</th>
                        </tr></thead>
                        <tbody>
                          {filteredHeld.map(([symbol, shares]) => {
                            const m = liveMarks[symbol];
                            const tone = !m || m.pnl === 0 ? '' : m.pnl > 0 ? ' up' : ' down';
                            return <tr key={symbol} style={{cursor: 'pointer'}} onClick={() => openSymbol(symbol)}>
                              <td><SymbolLink symbol={symbol} name={m?.name || symbols?.[symbol]?.name} /></td>
                              <td className="right num">{shares.toLocaleString('zh-CN')} 股</td>
                              <td className="right num muted">{m ? `¥${m.cost.toFixed(2)}` : '—'}</td>
                              <td className="right num">{m ? `¥${m.price.toFixed(2)}` : '—'}</td>
                              <td className="right num muted">{m ? money(m.market_value) : '—'}</td>
                              <td className={`right num${tone}`}>
                                {m ? `${signedMoney(m.pnl)} (${signedPct(m.pnl_pct)})` : '—'}
                              </td>
                            </tr>;
                          })}
                          {!filteredHeld.length && <tr>
                            <td colSpan={6} className="muted" style={{textAlign: 'center', padding: 20}}>无匹配持仓</td>
                          </tr>}
                        </tbody>
                      </table>
                    : <table className="tbl paper-tbl">
                        <thead><tr>
                          <th>代码</th>
                          <th>名称</th>
                          <th className="right">买入价</th>
                          <th className="right">收盘价</th>
                          <th className="right">持仓盈亏</th>
                          <th className="right">持仓股数</th>
                          {planWeights && <th className="right">目标权重</th>}
                          <th className="right">下日计划</th>
                        </tr></thead>
                        <tbody>
                          {filteredHeld.map(([symbol, shares]) => {
                            const nextOrder = orderBySymbol.get(symbol);
                            const w = planWeights?.[symbol];
                            const nm = nameOf(symbol);
                            const buyPx = costBasis[symbol];
                            const closePx = closingMarks?.[symbol] ?? symbols?.[symbol]?.price ?? null;
                            const pnlPct = buyPx && closePx && buyPx > 0 ? closePx / buyPx - 1 : null;
                            const pnlCls = pnlPct === null || Math.abs(pnlPct) < 1e-6 ? ' muted' : pnlPct > 0 ? ' up' : ' down';
                            return <tr key={symbol} style={{cursor: 'pointer'}} onClick={() => openSymbol(symbol)}>
                              <td><SymbolLink symbol={symbol} /></td>
                              <td style={{fontWeight: 550}}>{nm || <span className="faint">—</span>}</td>
                              <td className="right num muted">{buyPx ? `¥${buyPx.toFixed(2)}` : '—'}</td>
                              <td className="right num">{closePx ? `¥${closePx.toFixed(2)}` : '—'}</td>
                              <td className={`right num${pnlCls}`}>{pnlPct !== null ? signedPct(pnlPct) : '—'}</td>
                              <td className="right num">{shares.toLocaleString('zh-CN')} 股</td>
                              {planWeights && <td className="right num muted">{w !== undefined ? percent(w) : '—'}</td>}
                              <td className="right">
                                {nextOrder
                                  ? <Tag tone={nextOrder.side.toLowerCase() === 'buy' ? 'red' : 'green'}>
                                      {nextOrder.side.toLowerCase() === 'buy' ? '加仓' : '卖出'} {nextOrder.shares.toLocaleString('zh-CN')}
                                    </Tag>
                                  : <span className="faint">持有</span>}
                              </td>
                            </tr>;
                          })}
                          {!filteredHeld.length && <tr>
                            <td colSpan={planWeights ? 8 : 7} className="muted" style={{textAlign: 'center', padding: 20}}>无匹配持仓</td>
                          </tr>}
                        </tbody>
                      </table>
              )}

              {tab === 'ledger' && (
                <>
                  <table className="tbl paper-tbl">
                    <thead><tr>
                      <th>交易日</th>
                      <th className="right">总权益</th>
                      <th className="right">当日涨跌</th>
                      <th className="right">现金</th>
                      <th className="right">持仓</th>
                      <th className="right">成交</th>
                    </tr></thead>
                    <tbody>
                      {live && hasRows && live.at > rows[rows.length - 1].at && <tr className="paper-live-row">
                        <td><span className="mono">{live.at}</span> <Tag tone="green">盘中</Tag></td>
                        <td className="right num">{money(live.equity)}</td>
                        <td className={`right num${pnlTone ? ' ' + pnlTone : ''}`}>{signedPct(live.change_pct)}</td>
                        <td className="right num muted">{money(live.cash)}</td>
                        <td className="right num muted">{Object.keys(live.positions).length} 只</td>
                        <td className="right num muted">{sessionTrades.length ? `${sessionTrades.length} 笔` : '—'}</td>
                      </tr>}
                      {reversedRows.slice(0, visibleLedger).map(({row, dayDelta, dayPct}) => {
                        const tone = dayDelta === null || dayDelta === 0 ? '' : dayDelta > 0 ? ' up' : ' down';
                        const posCount = Object.keys(row.positions ?? {}).length;
                        const tradeCount = row.trades?.length ?? 0;
                        return <tr key={row.at}>
                          <td className="mono">{row.at}</td>
                          <td className="right num">{money(row.equity)}</td>
                          <td className={`right num${tone}`}>{dayPct === null ? '—' : signedPct(dayPct)}</td>
                          <td className="right num muted">{money(row.cash)}</td>
                          <td className="right num muted">{posCount} 只</td>
                          <td className="right num muted">{tradeCount ? `${tradeCount} 笔` : '—'}</td>
                        </tr>;
                      })}
                    </tbody>
                  </table>
                  {reversedRows.length > visibleLedger && <div className="paper-load-more">
                    <button type="button" className="btn sm" onClick={() => setVisibleLedger(n => n + LEDGER_PAGE_ROWS)}>
                      {`加载更早净值（还有 ${reversedRows.length - visibleLedger} 天）`}
                    </button>
                  </div>}
                </>
              )}
            </div>
          </Card>
        </div>

        {/* Right full-height timeline rail: bounded scroll, never stretches page */}
        <Card
          className="paper-log-card"
          flush
          title="决策日志"
          extra={<Segmented
            label="日志筛选"
            value={logFilter}
            onChange={setLogFilter}
            options={[
              {value: 'all', label: '全部'},
              {value: 'trades', label: '成交'},
              {value: 'plans', label: '计划'},
            ]}
          />}
        >
          <div className="paper-log-body" role="log" aria-label="决策与成交日志">
            {session && (
              <article className="paper-log-entry is-live">
                <div className="paper-log-head">
                  <div className="paper-log-title">
                    <Tag tone="green">{sessionTrades.length ? '盘中已成交' : '无成交'}</Tag>
                    <time className="mono paper-log-day">{session.at}</time>
                  </div>
                  <div className="paper-log-eq num">
                    <span>{money(live?.equity ?? session.cash)}</span>
                    {live && live.change_pct !== null && <span className={`paper-log-pct${pnlTone ? ' ' + pnlTone : ''}`}>{signedPct(live.change_pct)}</span>}
                  </div>
                </div>
                {logFilter !== 'plans' && <div className="paper-log-items">
                  {(expandedKeys['live-trades'] ? sessionTrades : sessionTrades.slice(0, LOG_PREVIEW_ITEMS)).map((t, i) => {
                    const isBuy = t.side.toLowerCase() === 'buy';
                    return <div className="paper-log-line" key={`lt-${i}`}>
                      <Tag tone={isBuy ? 'red' : 'green'}>{isBuy ? '买入' : '卖出'}</Tag>
                      <span className="paper-sym"><SymbolLink symbol={t.symbol} name={nameOf(t.symbol)} /></span>
                      <span className="num">{t.shares.toLocaleString('zh-CN')} 股 × ¥{t.price}</span>{t.quote_at && <time>盘口 {formatStamp(t.quote_at)}</time>}
                      <span className="muted num">成交额 ¥{t.gross_amount.toLocaleString('zh-CN', {maximumFractionDigits: 0})}</span>
                    </div>;
                  })}
                  {sessionTrades.length > LOG_PREVIEW_ITEMS && <button type="button" className="link paper-log-more" onClick={() => toggleExpand('live-trades')}>
                    {expandedKeys['live-trades'] ? '收起成交明细' : `展开全部 ${sessionTrades.length} 笔成交`}
                  </button>}
                  {sessionCancelled.map((o, i) => <div className="paper-log-line" key={`lcx-${i}`}>
                    <Tag tone="amber">{o.side === 'buy' ? '撤销买单' : '撤销卖单'}</Tag>
                    <span className="paper-sym"><SymbolLink symbol={o.symbol} name={nameOf(o.symbol)} /></span>
                    <span className="num">剩余 {o.shares.toLocaleString('zh-CN')} 股</span>
                    {o.reason && <span className="faint paper-reason">{o.reason}</span>}
                  </div>)}
                  {!sessionTrades.length && <div className="paper-log-empty">本次无成交 · 实时盯市中</div>}
                </div>}
                {session.executed_plan && logFilter !== 'trades' && (
                  <details className="paper-log-sub">
                    <summary>已执行计划 · 适用 {session.executed_plan.next_session} · {planSummary(session.executed_plan).text}</summary>
                    <div className="paper-log-exec">
                      <PlanTimelineBlock
                        plan={session.executed_plan}
                        badge="已执行"
                        expanded={!!expandedKeys['live-plan']}
                        onToggleExpand={() => toggleExpand('live-plan')}
                        symbols={symbols}
                      />
                    </div>
                  </details>
                )}
              </article>
            )}

            {(logFilter === 'all' || logFilter === 'plans') && (
              plan
                ? <PlanTimelineBlock
                    plan={plan}
                    badge="待执行"
                    accent
                    expanded={!!expandedKeys['pending']}
                    onToggleExpand={() => toggleExpand('pending')}
                    symbols={symbols}
                  />
                : !session && <div className="paper-log-entry is-pending">
                    <div className="paper-log-empty">{isStandbyLive ? '纯现金待命 · 等待首位模拟策略毕业审批' : '等待策略决策'}</div>
                  </div>
            )}

            {filteredLogDays.slice(0, visibleDays).map(({row, dayDelta, dayPct}, index) => {
              const trades = row.trades ?? [];
              const cancelled = row.cancelled ?? [];
              const tradeKey = `t:${row.at}`;
              const tradeExpanded = !!expandedKeys[tradeKey];
              const shownTrades = tradeExpanded ? trades : trades.slice(0, LOG_PREVIEW_ITEMS);
              const execKey = `p:${row.at}`;
              const tone = dayDelta === null || dayDelta === 0 ? '' : dayDelta > 0 ? ' up' : ' down';

              return <article className="paper-log-entry" key={row.at}>
                <div className="paper-log-head">
                  <div className="paper-log-title">
                    <time className="mono paper-log-day">{row.at}</time>
                    <span className="muted">账户结算{row.source === "standby_cash" ? " · 纯现金待命" : row.source === "sina_best_quote" ? " · 盘口模拟" : row.source === "no_execution" ? " · 未执行" : row.trades?.length ? " · 历史成交模型" : ""}</span>
                  </div>
                  <div className="paper-log-eq num">
                    <span>{money(row.equity)}</span>
                    {dayPct !== null && <span className={`paper-log-pct${tone}`}>{signedPct(dayPct)}</span>}
                  </div>
                </div>

                {logFilter !== 'plans' && <div className="paper-log-items">
                  {shownTrades.map((t, i) => {
                    const isBuy = t.side.toLowerCase() === 'buy';
                    return <div className="paper-log-line" key={`tr-${i}`}>
                      <Tag tone={isBuy ? 'red' : 'green'}>{isBuy ? '买入' : '卖出'}</Tag>
                      <span className="paper-sym"><SymbolLink symbol={t.symbol} name={nameOf(t.symbol)} /></span>
                      <span className="num">{t.shares.toLocaleString('zh-CN')} 股 × ¥{t.price}</span>{t.quote_at && <time>盘口 {formatStamp(t.quote_at)}</time>}
                      <span className="muted num">成交额 ¥{t.gross_amount.toLocaleString('zh-CN')}</span>
                    </div>;
                  })}
                  {trades.length > LOG_PREVIEW_ITEMS && <button type="button" className="link paper-log-more" onClick={() => toggleExpand(tradeKey)}>
                    {tradeExpanded ? '收起成交明细' : `展开全部 ${trades.length} 笔成交`}
                  </button>}
                  {cancelled.map((o, i) => <div className="paper-log-line" key={`cx-${i}`}>
                    <Tag tone="amber">{o.side === 'buy' ? '撤销买单' : '撤销卖单'}</Tag>
                    <span className="paper-sym"><SymbolLink symbol={o.symbol} name={nameOf(o.symbol)} /></span>
                    <span className="num">剩余 {o.shares.toLocaleString('zh-CN')} 股</span>
                    {o.reason && <span className="faint paper-reason">{o.reason}</span>}
                  </div>)}
                  {!trades.length && <div className="paper-log-empty">没有成交</div>}
                </div>}

                {row.executed_plan && logFilter !== 'trades' && (
                  index === 0 || logFilter === 'plans'
                    ? <div className="paper-log-exec">
                        <PlanTimelineBlock
                          plan={row.executed_plan}
                          badge="已执行计划"
                          expanded={!!expandedKeys[execKey]}
                          onToggleExpand={() => toggleExpand(execKey)}
                          symbols={symbols}
                        />
                      </div>
                    : <details className="paper-log-sub">
                        <summary>已执行计划 · 适用 {row.executed_plan.next_session} · {planSummary(row.executed_plan).text}</summary>
                        <div className="paper-log-exec">
                          <PlanTimelineBlock
                            plan={row.executed_plan}
                            badge="已执行"
                            expanded={!!expandedKeys[execKey]}
                            onToggleExpand={() => toggleExpand(execKey)}
                            symbols={symbols}
                          />
                        </div>
                      </details>
                )}
              </article>;
            })}

            {!filteredLogDays.length && !session && logFilter === 'trades' && <Empty>暂无成交或撤单记录</Empty>}

            {filteredLogDays.length > visibleDays && <div className="paper-load-more">
              <button type="button" className="btn sm" onClick={() => setVisibleDays(n => n + LOG_PAGE_DAYS)}>
                {`加载更早记录（还有 ${filteredLogDays.length - visibleDays} 天）`}
              </button>
            </div>}
          </div>
        </Card>
      </div>
    </>}
  </div>;
}

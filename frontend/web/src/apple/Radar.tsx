import {useMemo, useState} from 'react';
import type {EChartsCoreOption} from 'echarts/core';
import Chart from '../shared/chart';
import {useOperation} from '../interaction/model';
import {go, href} from '../app/router';
import {errorMessage, missing, number} from '../shared/format';
import {Card, DataTable, Empty, Lamp, Notice, PageHead, Tag} from './ui';

type LampLevel = 'ok' | 'warn' | 'error' | 'idle';

const UP_COLOR = '#d93025';
const UP_SOFT = 'rgba(217,48,37,0.34)';
const DOWN_COLOR = '#16875d';
const DOWN_SOFT = 'rgba(22,135,93,0.34)';

interface JudgmentFactor {
  label: string;
  score: number;
  detail: string;
}

interface Judgment {
  direction: 'entry' | 'exit' | 'neutral';
  waveform?: 'impulse' | 'plateau' | 'normal';
  entry_confidence: number;
  exit_confidence: number;
  neutral_confidence: number;
  confidence: number;
  verdict_label: string;
  basis: string;
  summary: string;
  factors?: JudgmentFactor[];
}

interface ShareDelta {
  date: string;
  prev_date?: string | null;
  total_yi: number;
  delta_1d_yi: number | null;
  delta_5d_yi: number | null;
  est_rmb_1d_yi?: number | null;
  funds_count?: number;
  by_code_delta_yi?: Record<string, number>;
}

interface SeriesPoint {
  at: string;
  amount: number;
  open?: number | null;
  close: number | null;
  vwap?: number | null;
  sign?: number;
}

/** One row returned by radar.flow / radar.intraday / radar.scan. */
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
  residual_share?: number;
  flow_direction?: 'entry' | 'exit' | 'neutral';
  flow_score?: number;
  window_return?: number | null;
  day_return?: number | null;
  bvc_window?: number;
  series?: SeriesPoint[];
  window?: [number, number];
}

interface Result {
  date?: string;
  as_of: string | null;
  watermark: string | null;
  state?: 'signal' | 'clear' | 'unavailable';
  items: Row[];
  preview?: Row;
  available?: boolean;
  signal?: boolean;
  burst_count?: number;
  scored_count?: number;
  min_breadth?: number;
  total_count?: number;
  surge_count?: number;
  shares?: ShareDelta;
  judgment?: Judgment;
  error?: string;
}

interface ReadLike {status: string; value?: Result; error?: string}

type VarId = 'flow' | 'intraday' | 'scan';

interface Criterion {
  id: VarId;
  label: string;
  summary: (read: ReadLike) => string;
}

interface DayFund {
  code: string;
  name: string;
  amount: number;
  baseline: number;
  ratio: number;
  year_pct: number | null;
  active: boolean;
  close?: number | null;
  return_pct?: number | null;
  intraday_return?: number | null;
  clv?: number | null;
  sign?: number;
}

interface DayVerdict {
  date: string;
  verdict: 'signal' | 'clear';
  reason: string;
  funds: DayFund[];
  active_count: number;
  scored: number;
  total_amount: number;
  total_all_amount?: number;
  baseline_all_amount?: number;
  basket_return?: number | null;
  basket_ratio?: number | null;
  sign?: number;
  waveform?: 'impulse' | 'plateau' | 'normal';
  guard_baseline?: number;
  waveform_info?: {waveform: string; plateau_days: number; cv_10d: number; plateau_ratio: number; elev_10d: number};
  judgment?: Judgment;
}

interface DailyResult {
  state?: 'signal' | 'clear' | 'unavailable';
  watermark: string | null;
  as_of: string | null;
  days: DayVerdict[];
  available?: boolean;
  min_breadth?: number;
}

interface MacroPoint {
  date: string;
  close: number;
  pct: number;
  sign?: number;
  adv_pct?: number;
}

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
  chart?: 'line' | 'volume_bar';
  days: MacroPoint[];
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

interface BoardResult {cards: MacroCardData[]; ids: string[]}

const MACRO_CARDS: {id: string; title: string; hint: string}[] = [
  {id: 'global_stress', title: '全球波动与信用压力', hint: 'VIX · MOVE · HY OAS'},
  {id: 'fed_liquidity', title: '美联储与全球流动性', hint: '净流动性 · 利率 · 曲线 · 美元'},
  {id: 'polymarket', title: '宏观事件赔率', hint: 'Polymarket Gamma'},
  {id: 'china_pulse', title: '国内政策与 A 股温度', hint: 'A股宽度 · 成交额 · 新闻联播'},
];
const MACRO_IDS = new Set(MACRO_CARDS.map(item => item.id));

const yi = (value: unknown): string => typeof value === 'number' && Number.isFinite(value)
  ? `${number(value / 1e8, 2)} 亿` : missing;

const pctText = (value: number | null | undefined): string =>
  value == null || !Number.isFinite(value) ? missing : `${value >= 0 ? '+' : ''}${number(value * 100, 2)}%`;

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

const minuteClock = (at: string | undefined): string => {
  const value = at ?? '';
  return /^\d{12}/.test(value) ? `${value.slice(8, 10)}:${value.slice(10, 12)}` : value.slice(11);
};

/** Official ECharts red/green volume+price option for 5-minute intraday tape. */
function intradayVolumeOption(item: Row): EChartsCoreOption {
  const series = item.series ?? [];
  const clocks = series.map(p => minuteClock(p.at));
  const [from, to] = item.window ?? [-1, -1];
  const isBurst = item.status === 'surge' && from >= 0 && to > from;
  const meanAmt = series.length
    ? series.reduce((sum, p) => sum + p.amount, 0) / series.length / 1e8 : 0;
  const burstTint = item.flow_direction === 'exit' ? 'rgba(22,135,93,0.10)' : 'rgba(217,48,37,0.10)';
  const bandFrom = clocks[Math.max(0, Math.min(clocks.length - 1, from))];
  const bandTo = clocks[Math.max(0, Math.min(clocks.length - 1, to - 1))];
  const hasVwap = series.some(p => p.vwap != null);

  return {
    animation: false,
    backgroundColor: 'transparent',
    axisPointer: {link: [{xAxisIndex: 'all'}]},
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#fff',
      borderColor: '#e8e8ed',
      textStyle: {color: '#1d1d1f', fontSize: 12},
      formatter: (raw: unknown) => {
        const list = Array.isArray(raw) ? raw : [];
        const idx = typeof (list[0] as {dataIndex?: number})?.dataIndex === 'number'
          ? (list[0] as {dataIndex: number}).dataIndex : -1;
        const p = series[idx];
        if (!p) return '';
        const prev = idx > 0 ? series[idx - 1]?.close : p.open;
        const chg = prev && p.close != null ? (p.close - prev) / prev : null;
        const tag = (p.sign ?? 1) >= 0 ? `<span style="color:${UP_COLOR}">红柱</span>` : `<span style="color:${DOWN_COLOR}">绿柱</span>`;
        return [
          `<b>${clocks[idx]}</b> ${tag}`,
          p.close != null ? `价格：<b>${number(p.close, 4)}</b>${chg != null ? ` (${pctText(chg)})` : ''}` : '',
          p.vwap != null ? `分时均价：${number(p.vwap, 4)}` : '',
          `5分钟成交额：<b>${yi(p.amount)}</b>`,
        ].filter(Boolean).join('<br/>');
      },
    },
    grid: [
      {left: 52, right: 14, top: 10, height: '44%'},
      {left: 52, right: 14, top: '61%', height: '29%'},
    ],
    xAxis: [0, 1].map(g => ({
      type: 'category' as const,
      data: clocks,
      gridIndex: g,
      axisLine: {lineStyle: {color: '#e8e8ed'}},
      axisTick: {show: false},
      axisLabel: g === 0 ? {show: false} : {color: '#63636b', fontSize: 10, interval: 7},
    })),
    yAxis: [
      {
        scale: true, gridIndex: 0, splitNumber: 3,
        axisLine: {show: false}, axisTick: {show: false},
        splitLine: {lineStyle: {color: '#f2f2f5'}},
        axisLabel: {color: '#63636b', fontSize: 10},
      },
      {
        scale: false, gridIndex: 1, splitNumber: 2,
        axisLine: {show: false}, axisTick: {show: false},
        splitLine: {show: false},
        axisLabel: {color: '#63636b', fontSize: 10, formatter: (v: number) => `${number(v, 1)}亿`},
      },
    ],
    series: [
      {
        name: '价格', type: 'line', xAxisIndex: 0, yAxisIndex: 0, showSymbol: false,
        data: series.map(p => p.close),
        lineStyle: {color: '#1d1d1f', width: 1.6},
        markArea: isBurst ? {silent: true, itemStyle: {color: burstTint}, data: [[{xAxis: bandFrom}, {xAxis: bandTo}]]} : undefined,
      },
      ...(hasVwap ? [{
        name: '均价', type: 'line' as const, xAxisIndex: 0, yAxisIndex: 0, showSymbol: false,
        data: series.map(p => p.vwap ?? null),
        lineStyle: {color: '#c58b12', width: 1.1, type: 'dashed' as const},
      }] : []),
      {
        name: '5分钟成交额', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 10,
        data: series.map((p, idx) => {
          const up = (p.sign ?? 1) >= 0;
          const inWin = isBurst && idx >= from && idx < to;
          return {
            value: Number((p.amount / 1e8).toFixed(4)),
            itemStyle: {color: up ? (inWin || !isBurst ? UP_COLOR : UP_SOFT) : (inWin || !isBurst ? DOWN_COLOR : DOWN_SOFT), borderRadius: [2, 2, 0, 0]},
          };
        }),
        markLine: meanAmt > 0 ? {
          silent: true, symbol: 'none',
          lineStyle: {color: '#86868b', type: 'dashed', width: 1},
          label: {show: false},
          data: [{yAxis: Number(meanAmt.toFixed(4))}],
        } : undefined,
      },
    ],
  };
}

/** Official ECharts 40-day red/green turnover bar chart for broad-based ETF basket. */
function dailyVolumeOption(chronological: DayVerdict[]): EChartsCoreOption {
  const dates = chronological.map(d => d.date.slice(5));
  // Detect contiguous rectangular plateau spans for visual boxcar shading.
  const plateauAreas: [{xAxis: string}, {xAxis: string}][] = [];
  let startIdx: number | null = null;
  for (let i = 0; i < chronological.length; i++) {
    if (chronological[i].waveform === 'plateau') {
      if (startIdx == null) startIdx = i;
    } else if (startIdx != null) {
      plateauAreas.push([{xAxis: dates[startIdx]}, {xAxis: dates[i - 1]}]);
      startIdx = null;
    }
  }
  if (startIdx != null) plateauAreas.push([{xAxis: dates[startIdx]}, {xAxis: dates[chronological.length - 1]}]);

  return {
    animation: false,
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#fff',
      borderColor: '#e8e8ed',
      textStyle: {color: '#1d1d1f', fontSize: 12},
      formatter: (raw: unknown) => {
        const list = Array.isArray(raw) ? raw : [];
        const idx = typeof (list[0] as {dataIndex?: number})?.dataIndex === 'number'
          ? (list[0] as {dataIndex: number}).dataIndex : -1;
        const d = chronological[idx];
        if (!d) return '';
        const amt = d.total_all_amount ?? d.total_amount;
        const j = d.judgment;
        const wf = d.waveform_info;
        const wfLabel = d.waveform === 'plateau'
          ? `<span style="color:${DOWN_COLOR}">矩形平台（连续 ${wf?.plateau_days ?? 0} 日 · CV ${number(wf?.cv_10d ?? 0, 2)}）</span>`
          : d.waveform === 'impulse'
            ? `<span style="color:${UP_COLOR}">尖峰脉冲</span>`
            : '常态';
        return [
          `<b>${d.date}</b> · ${wfLabel}`,
          `宽基总成交额：<b>${yi(amt)}</b>${d.basket_ratio != null ? ` (${number(d.basket_ratio, 2)}×)` : ''} · ${d.active_count}/${d.scored} 只放量`,
          d.basket_return != null ? `篮子涨跌：<b style="color:${d.basket_return >= 0 ? UP_COLOR : DOWN_COLOR}">${pctText(d.basket_return)}</b>` : '',
          j ? `进场 <b style="color:${UP_COLOR}">${j.entry_confidence}%</b> · 离场 <b style="color:${DOWN_COLOR}">${j.exit_confidence}%</b>` : '',
          j ? `<span style="color:#5c5c62">${j.verdict_label}</span>` : '',
        ].filter(Boolean).join('<br/>');
      },
    },
    grid: {left: 52, right: 14, top: 14, bottom: 26},
    xAxis: {
      type: 'category', data: dates,
      axisLine: {lineStyle: {color: '#e8e8ed'}}, axisTick: {show: false},
      axisLabel: {color: '#63636b', fontSize: 10},
    },
    yAxis: {
      type: 'value', splitNumber: 3,
      axisLine: {show: false}, axisTick: {show: false},
      splitLine: {lineStyle: {color: '#f2f2f5'}},
      axisLabel: {color: '#63636b', fontSize: 10, formatter: (v: number) => `${number(v, 0)}亿`},
    },
    series: [
      {
        name: '宽基成交额', type: 'bar', barMaxWidth: 14,
        data: chronological.map(d => {
          const amtYi = Number(((d.total_all_amount ?? d.total_amount) / 1e8).toFixed(2));
          const up = (d.sign ?? 1) >= 0;
          const highlight = d.verdict === 'signal' || d.waveform === 'plateau' || (d.judgment?.direction ?? 'neutral') !== 'neutral';
          return {
            value: amtYi,
            itemStyle: {
              color: up ? (highlight ? UP_COLOR : UP_SOFT) : (highlight ? DOWN_COLOR : DOWN_SOFT),
              borderRadius: [3, 3, 0, 0],
            },
          };
        }),
        markArea: plateauAreas.length ? {
          silent: true,
          itemStyle: {color: 'rgba(22,135,93,0.09)'},
          data: plateauAreas,
        } : undefined,
      },
      {
        name: '平台前基线', type: 'line', showSymbol: false,
        data: chronological.map(d => {
          const b = d.guard_baseline ?? d.baseline_all_amount;
          return b ? Number((b / 1e8).toFixed(2)) : null;
        }),
        lineStyle: {color: '#86868b', width: 1.2, type: 'dashed'},
      },
    ],
  };
}

/** Official ECharts red/green turnover bar chart for market-wide turnover (e.g. cn_turnover). */
function macroVolumeOption(metric: MacroMetric): EChartsCoreOption {
  const pts = metric.days;
  const mean = pts.length ? pts.reduce((sum, p) => sum + p.close, 0) / pts.length : 0;
  return {
    animation: false,
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#fff',
      borderColor: '#e8e8ed',
      textStyle: {color: '#1d1d1f', fontSize: 12},
      formatter: (raw: unknown) => {
        const list = Array.isArray(raw) ? raw : [];
        const idx = typeof (list[0] as {dataIndex?: number})?.dataIndex === 'number'
          ? (list[0] as {dataIndex: number}).dataIndex : -1;
        const p = pts[idx];
        if (!p) return '';
        const up = (p.sign ?? 1) >= 0;
        return [
          `<b>${p.date}</b>`,
          `${metric.label}：<b style="color:${up ? UP_COLOR : DOWN_COLOR}">${number(p.close, 2)}${metric.unit ? ` ${metric.unit}` : ''}</b>`,
          p.adv_pct != null ? `上涨家数占比：${number(p.adv_pct, 1)}%` : '',
          `近一年分位：${number(p.pct * 100, 0)}%`,
        ].filter(Boolean).join('<br/>');
      },
    },
    grid: {left: 52, right: 14, top: 14, bottom: 26},
    xAxis: {
      type: 'category', data: pts.map(p => p.date.slice(5)),
      axisLine: {lineStyle: {color: '#e8e8ed'}}, axisTick: {show: false},
      axisLabel: {color: '#63636b', fontSize: 10},
    },
    yAxis: {
      type: 'value', splitNumber: 3,
      axisLine: {show: false}, axisTick: {show: false},
      splitLine: {lineStyle: {color: '#f2f2f5'}},
      axisLabel: {color: '#63636b', fontSize: 10, formatter: (v: number) => `${number(v, 1)}${metric.unit ?? ''}`},
    },
    series: [{
      name: metric.label, type: 'bar', barMaxWidth: 14,
      data: pts.map(p => ({
        value: p.close,
        itemStyle: {
          color: (p.sign ?? 1) >= 0 ? (p.pct >= 0.85 ? UP_COLOR : 'rgba(217,48,37,0.68)') : (p.pct >= 0.85 ? DOWN_COLOR : 'rgba(22,135,93,0.68)'),
          borderRadius: [3, 3, 0, 0],
        },
      })),
      markLine: mean > 0 ? {
        silent: true, symbol: 'none',
        lineStyle: {color: '#86868b', type: 'dashed', width: 1},
        label: {show: false},
        data: [{yAxis: Number(mean.toFixed(3))}],
      } : undefined,
    }],
  };
}

function IntradayVolumeChart({item}: {item: Row}) {
  const option = useMemo(() => intradayVolumeOption(item), [item]);
  if ((item.series?.length ?? 0) < 2) return null;
  const [from, to] = item.window ?? [0, 0];
  const s = item.series ?? [];
  const clock = (idx: number) => minuteClock(s[Math.max(0, Math.min(s.length - 1, idx))]?.at);
  return <div style={{margin: '4px 0 14px'}}>
    <Chart option={option} height={210} />
    <div className="muted" style={{fontSize: 11, marginTop: 2}}>
      红柱 = 5 分钟上涨成交额 · 绿柱 = 5 分钟下跌成交额 · 虚线 = 分时均价 / 全天均量
      {item.status === 'surge' && ` · 阴影 = 异常集中 ${clock(from)}–${clock(to)}`}
    </div>
  </div>;
}

function ConfidencePanel({judgment, compact = false}: {judgment?: Judgment; compact?: boolean}) {
  if (!judgment || judgment.basis === 'none') return null;
  const tone = judgment.direction === 'entry' ? 'red' : judgment.direction === 'exit' ? 'green' : undefined;
  const basisMap: Record<string, string> = {
    'daily+intraday+shares': '日线 + 分时 + 份额',
    'daily+shares': '日线 + 份额',
    'daily+intraday': '日线 + 分时',
    daily: '仅日线初判',
    intraday: '仅分时',
  };
  const basisLabel = basisMap[judgment.basis] ?? judgment.basis;
  return <div className="nt-verdict">
    <div className="nt-verdict-head">
      <span className={`nt-verdict-title ${judgment.direction}`}>{judgment.verdict_label}</span>
      <Tag tone={tone}>{basisLabel}</Tag>
    </div>
    <div className="nt-meter-bar" role="meter" aria-label={`进场置信度 ${judgment.entry_confidence}%，离场置信度 ${judgment.exit_confidence}%`}
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={judgment.confidence}>
      {judgment.entry_confidence > 0 && <span className="nt-meter-entry" style={{width: `${judgment.entry_confidence}%`}} />}
      {judgment.exit_confidence > 0 && <span className="nt-meter-exit" style={{width: `${judgment.exit_confidence}%`}} />}
    </div>
    <div className="nt-meter-labels">
      <span><b className="up">进场 {judgment.entry_confidence}%</b> · <b className="down">离场 {judgment.exit_confidence}%</b></span>
      <span>观望 {judgment.neutral_confidence}%</span>
    </div>
    {!compact && judgment.factors && judgment.factors.length > 0 && <div className="nt-factors">
      {judgment.factors.map(f => <span className="nt-factor" key={f.label}>
        <span>{f.label}</span><b>{f.detail}</b>
      </span>)}
    </div>}
  </div>;
}

const isSurge = (read: ReadLike): boolean =>
  !!read.value && ((read.value.surge_count ?? 0) > 0 || (read.value.items ?? []).some(row => row.status === 'surge'));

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
  {id: 'intraday', label: '分时集中成交', summary: burstSummary},
  {
    id: 'scan',
    label: '盘中放量',
    summary: read => {
      if (read.status === 'pending') return '正在核对盘中报价…';
      if (read.error) return '读取失败';
      const value = read.value;
      if (!value) return '等待读取';
      const total = value.total_count ?? value.items.length;
      const surge = value.surge_count ?? (value.items ?? []).filter(row => row.status === 'surge').length;
      return surge ? `${surge} 只放量 / 共 ${total} 只` : `${total} 只监测中 · 快照 ${stamp(value.as_of)}`;
    },
  },
];

/** Continuous line chart for level/rate/spread macro metrics (not volume/turnover). */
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
  const y = (v: number) => large ? pad + (h - pad * 2 - 16) * (1 - (v - low) / span) : 20 - 18 * (v - low) / span;
  const points = days.map((day, index) => `${x(index).toFixed(1)},${y(value(day)).toFixed(1)}`).join(' ');
  const active = large && hover != null ? hover : null;
  const onMove = (event: React.MouseEvent<SVGSVGElement>) => {
    if (!large) return;
    const box = event.currentTarget.getBoundingClientRect();
    setHover(Math.max(0, Math.min(days.length - 1, Math.round(((event.clientX - box.left) / box.width) * (days.length - 1)))));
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
      {large && <text x={w - pad} y={h - 3} className="trend-axis" textAnchor="end">{days[days.length - 1].date.slice(5)}</text>}
    </svg>
    {active != null && <div className="trend-tip" style={{
      left: `${100 * x(active) / w}%`, transform: `translateX(${active < days.length / 2 ? '0' : '-100%'})`,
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
  if (read.status === 'pending' || read.error || !v || v.state === 'unavailable') return <span>{burstSummary(read)}</span>;
  const dir = v.judgment?.direction;
  const tone = dir === 'entry' ? 'red' : dir === 'exit' ? 'green' : (v.signal ? 'red' : undefined);
  return <Tag tone={tone}>{v.burst_count}/{v.scored_count}</Tag>;
}

function judge(flow: ReadLike, intraday: ReadLike, scan: ReadLike): {level: LampLevel; active: boolean; text: string} {
  const j = intraday.value?.judgment ?? flow.value?.judgment;
  if (j && j.basis !== 'none' && !flow.error && !intraday.error) {
    const level: LampLevel = j.direction !== 'neutral' ? 'ok' : (flow.status === 'pending' || intraday.status === 'pending' ? 'ok' : 'idle');
    return {level, active: flow.status === 'pending' || intraday.status === 'pending', text: j.summary};
  }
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
  const scan = useOperation<Result>('apple:radar:scan', 'radar.scan', {summary_only: true});
  const reads: Record<VarId, ReadLike> = {flow, intraday, scan};
  const verdict = judge(flow, intraday, scan);
  const judgment = intraday.value?.judgment ?? flow.value?.judgment;
  const busy = flow.status === 'pending' || intraday.status === 'pending' || scan.status === 'pending';

  const refreshAll = () => {
    void flow.invoke();
    if (flow.value?.watermark) void intraday.invoke();
    void scan.invoke();
    setForceEpoch(n => n + 1);
  };

  return <section data-od-id="radar-page">
    <PageHead title="雷达"
      actions={<button className="btn" type="button" disabled={busy} onClick={refreshAll}>刷新</button>} />
    <div className="radar-cards">
      <Card title={<a className="card-link" href={href({name: 'radarTarget', target: 'daily'})}>国家队进出场</a>}
        hint="日线 + 分时置信度">
        {judgment && judgment.basis !== 'none'
          ? <ConfidencePanel judgment={judgment} compact />
          : <div className="module-summary" role="status">
              <Lamp level={verdict.level} active={verdict.active} />
              <span>{verdict.text}</span>
            </div>}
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
      {MACRO_CARDS.map(spec => <MacroCardSlot key={`${spec.id}-${forceEpoch}`} spec={spec} force={forceEpoch > 0} />)}
    </div>
  </section>;
}

function MacroCardSlot({spec, force}: {spec: {id: string; title: string; hint: string}; force: boolean}) {
  const res = useBoard(spec.id, force);
  const card = res.value?.cards?.[0];
  if (card) return <MacroCard card={card} />;
  const pending = res.status === 'pending';
  return <Card title={<a className="card-link" href={href({name: 'radarTarget', target: spec.id})}>{spec.title}</a>}
    hint={spec.hint}>
    <div className="module-summary" role="status">
      <Lamp level={pending ? 'ok' : res.error ? 'error' : 'warn'} active={pending} />
      <span>{pending ? `正在读取${spec.title}…` : res.error ? errorMessage(res.error) : '等待读取'}</span>
    </div>
  </Card>;
}

const macroLamp = (card: MacroCardData): LampLevel =>
  card.state === 'signal' ? 'error' : card.state === 'warn' || card.state === 'unavailable' || card.lagging ? 'warn' : 'idle';

const fmtMetric = (m: MacroMetric): string => {
  if (!m.available || m.level == null) return '不可用';
  const val = `${number(m.level, 2)}${m.unit ? ` ${m.unit}` : ''}`;
  const pct = m.pct != null ? ` · ${(m.pct * 100).toFixed(0)}%分位` : '';
  const lag = m.lagging && m.as_of ? ` (${m.as_of.slice(5)})` : '';
  return `${val}${pct}${lag}`;
};

function MiniVolumeBars({days}: {days: MacroPoint[]}) {
  if (days.length < 2) return null;
  const max = Math.max(...days.map(d => d.close), 1e-9);
  const step = 100 / days.length;
  return <svg viewBox="0 0 100 22" preserveAspectRatio="none" style={{width: '100%', height: 22, display: 'block'}} aria-hidden="true">
    {days.map((d, i) => {
      const h = Math.max(2, (d.close / max) * 20);
      return <rect key={d.date} x={i * step + 0.3} y={22 - h} width={Math.max(1, step - 0.6)} height={h}
        rx={0.5} fill={(d.sign ?? 1) >= 0 ? UP_COLOR : DOWN_COLOR} opacity={d.pct >= 0.85 ? 0.95 : 0.62} />;
    })}
  </svg>;
}

function MacroCard({card}: {card: MacroCardData}) {
  const lead = card.metrics.find(m => m.available && m.chart === 'volume_bar' && m.days.length >= 2)
    ?? card.metrics.find(m => m.available && m.days.length >= 2);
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
        {lead.chart === 'volume_bar'
          ? <MiniVolumeBars days={lead.days} />
          : <TrendLine days={lead.days} value={d => (d as MacroPoint).close} field={lead.label} />}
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

function useBoard(id: string, force: boolean) {
  return useOperation<BoardResult>(`apple:radar:board:${id}`, 'radar.board', force ? {id, force} : {id});
}

function MacroVolumeChart({metric}: {metric: MacroMetric}) {
  const option = useMemo(() => macroVolumeOption(metric), [metric]);
  return <Chart option={option} height={210} />;
}

function MacroDetail({id}: {id: string}) {
  const [forced, setForced] = useState(false);
  const res = useBoard(id, forced);
  const card = res.value?.cards?.[0];
  const pending = res.status === 'pending';

  return <section data-od-id="radar-page">
    <PageHead title={card?.title ?? '宏观雷达'}
      subtitle={card?.note ?? '正在读取合并指标明细与 40 日趋势…'}
      actions={<>
        <button className="btn sm" type="button" onClick={() => go({name: 'radar'})}>返回雷达</button>
        <button className="btn" type="button" disabled={pending}
          onClick={() => forced ? void res.invoke() : setForced(true)}>刷新</button>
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
            {m.chart === 'volume_bar'
              ? <MacroVolumeChart metric={m} />
              : <TrendLine large days={m.days} value={d => (d as MacroPoint).close}
                  field={m.label} highlight={d => (d as MacroPoint).pct >= 0.85} />}
            <div className="inline" style={{gap: 20, marginTop: 10, fontSize: 12}}>
              <span className="muted">状态 <Tag tone={m.state === 'signal' ? 'red' : undefined}>{m.regime}</Tag></span>
              <span className="muted">区间最高 <b>{number(Math.max(...m.days.map(d => d.close)), 2)}</b></span>
              <span className="muted">区间最低 <b>{number(Math.min(...m.days.map(d => d.close)), 2)}</b></span>
              {m.chart === 'volume_bar' && <span className="muted">红柱 = 多数个股上涨 · 绿柱 = 多数下跌</span>}
              {m.lagging && m.expected_as_of && <span className="muted">上游待更新至 {m.expected_as_of}</span>}
            </div>
          </>}
    </Card>)}
    {card && card.events.length > 0 && <Card title={id === 'polymarket' ? '高流动性宏观合约' : '政策主题脉搏'}
      hint={card.hint} flush>
      <DataTable<MacroEvent>
        columns={id === 'polymarket' ? [
          {label: '事件合约', render: row => row.url ? <a href={row.url} target="_blank" rel="noreferrer">{row.title}</a> : row.title},
          {label: '隐含概率', align: 'right', render: row => row.prob == null ? missing : <b>{number(row.prob * 100, 1)}%</b>},
          {label: '24h 变化', align: 'right', render: row => row.change_24h == null ? missing
            : <Tag tone={Math.abs(row.change_24h) >= 0.08 ? 'red' : undefined}>
                {row.change_24h >= 0 ? '+' : ''}{number(row.change_24h * 100, 1)}%</Tag>},
          {label: '24h 成交 ($)', align: 'right', render: row => row.volume_24h == null ? missing : number(row.volume_24h, 0)},
        ] : [
          {label: '政策主题与要闻', render: row => row.url ? <a href={row.url} target="_blank" rel="noreferrer">{row.title}</a> : row.title},
          {label: '期次', render: row => row.event ?? missing},
          {label: '频次', align: 'right', render: row => row.outcome ?? missing},
        ]}
        rows={card.events}
        empty="暂无事件" />
    </Card>}
  </section>;
}

function RecentScans({days}: {days: DayVerdict[]}) {
  const read = useBursts(days[0]?.date ?? '');
  const [expired] = useState(() => read.status !== 'pending' && read.expiresAt <= Date.now() ? read.requestId : undefined);
  if (days.length <= 1 || read.status === 'pending' || read.requestId === expired || (!read.value && !read.error)) return null;
  return <RecentScans days={days.slice(1)} />;
}

function DailyJudgmentCell({row}: {row: DayVerdict}) {
  const intra = useBursts(row.date, false);
  const j = intra.value?.judgment ?? row.judgment;
  if (!j || j.basis === 'none') return <span className="muted">—</span>;
  if (j.direction === 'entry') return <Tag tone="red">进场 {j.entry_confidence}%</Tag>;
  if (j.direction === 'exit') return <Tag tone="green">离场 {j.exit_confidence}%</Tag>;
  if (j.entry_confidence + j.exit_confidence >= 55) return <Tag tone="amber">分歧 {j.entry_confidence}%/{j.exit_confidence}%</Tag>;
  return <span className="muted num">观望（买{j.entry_confidence}%·卖{j.exit_confidence}%）</span>;
}

export function RadarDetail({id}: {id?: string}) {
  const day = /^\d{4}-\d{2}-\d{2}$/.test(id ?? '') ? id! : '';
  const result = useOperation<DailyResult>('apple:radar:daily', 'radar.daily', {days: 40});
  const pending = result.status === 'pending';
  const days = result.value?.days ?? [];
  const chronological = useMemo(() => [...days].reverse(), [days]);
  const dailyChartOption = useMemo(() => dailyVolumeOption(chronological), [chronological]);
  const chosen = days.find(item => item.date === day);
  const intraday = useBursts(day, Boolean(chosen));
  const abnormal = chosen?.funds.filter(fund => fund.active) ?? [];
  const activeJudgment = chosen ? (intraday.value?.judgment ?? chosen.judgment) : days[0]?.judgment;
  const chartItems = (intraday.value?.items?.length ?? 0) > 0
    ? intraday.value!.items
    : (intraday.value?.preview ? [intraday.value.preview] : []);

  return <section data-od-id="radar-page">
    <PageHead title="国家队进出场"
      actions={<>
        <button className="btn sm" type="button" onClick={() => go({name: 'radar'})}>返回雷达</button>
        {day && <button className="btn sm" type="button" onClick={() => go({name: 'radarTarget', target: 'daily'})}>全部日期</button>}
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

    {chosen && <Card title={`${chosen.date} · 宽基 ETF 进出场判定`}>
      {activeJudgment && <div style={{marginBottom: 12}}><ConfidencePanel judgment={activeJudgment} /></div>}
      <div className="inline" role="status">
        <Tag tone={intraday.value?.signal ? 'red' : undefined}>{burstSummary(intraday)}</Tag>
        <span>日线 · {chosen.reason}</span>
      </div>
      <div className="muted" style={{fontSize: 12, margin: '12px 0 6px'}}>
        核心宽基明细 · 放量 {abnormal.length} 只 / 共 {chosen.funds.length} 只
      </div>
      <DataTable<DayFund>
        columns={[
          {label: '基金', render: row => <span title={row.code}>{row.name} · {row.code}</span>},
          {label: '涨跌', align: 'right', render: row => row.return_pct == null ? missing
            : <span className={row.return_pct >= 0 ? 'up num' : 'down num'}>{pctText(row.return_pct)}</span>},
          {label: '成交额', align: 'right', render: row => yi(row.amount)},
          {label: '20日中位', align: 'right', render: row => yi(row.baseline)},
          {label: '放大', align: 'right', render: row => <Tag tone={row.ratio >= 2 ? 'red' : row.ratio >= 1.3 ? 'amber' : undefined}>{number(row.ratio, 1)}×</Tag>},
          {label: '近一年分位', align: 'right', render: row => row.year_pct == null ? missing
            : <Tag tone={row.year_pct >= 0.95 ? 'red' : undefined}>{number(row.year_pct * 100, 0)}%</Tag>},
        ]}
        rows={abnormal.length ? abnormal : chosen.funds}
        empty="当日无可比对基金" />

      <div className="inline" style={{margin: '16px 0 6px', gap: 8}}>
        <span className="muted" style={{fontSize: 12}}>
          5 分钟量价红绿柱状图{intraday.value?.items?.length ? '（阴影为异常集中脉冲窗口）' : '（无集中脉冲，展示基准 ETF 实况）'}
        </span>
        <button className="btn sm" type="button" disabled={intraday.status === 'pending'}
          onClick={() => void intraday.invoke()}>重新扫描分时</button>
      </div>
      {chartItems.map(item => {
        const shareDelta = intraday.value?.shares?.by_code_delta_yi?.[item.code];
        return <div key={item.code} style={{marginTop: 10}}>
          <div className="inline" style={{fontSize: 13, gap: 6}}>
            <b>{item.name}</b>
            <span className="muted">{item.code}</span>
            {item.status === 'surge' && <>
              <span>· {minuteClock(item.at)} 起集中</span>
              {item.residual_share != null && <Tag tone="red">集中 +{number(item.residual_share * 100, 1)}%</Tag>}
              {item.window_return != null && <span className={item.window_return >= 0 ? 'up num' : 'down num'}>
                窗口 {pctText(item.window_return)}
              </span>}
            </>}
            {shareDelta != null && Math.abs(shareDelta) >= 0.5 && <Tag tone={shareDelta > 0 ? 'red' : 'green'}>
              份额 {shareDelta > 0 ? '+' : ''}{number(shareDelta, 1)} 亿份
            </Tag>}
          </div>
          <IntradayVolumeChart item={item} />
        </div>;
      })}
    </Card>}

    {!chosen && chronological.length >= 2 && <Card title="近 40 日宽基 ETF 成交额（红涨绿跌）"
      hint="点击任意柱子查看当日 5 分钟分时、份额与置信度">
      <Chart option={dailyChartOption} height={220}
        onSelect={idx => { const d = chronological[idx]; if (d) go({name: 'radarTarget', target: d.date}); }} />
      <div className="muted" style={{fontSize: 11, marginTop: 4}}>
        红柱 = 当日收涨 · 绿柱 = 收跌 · 尖峰脉冲 = 托底/扫货特征 · 绿色阴影区 = 矩形持续放量（匀速离场特征）· 虚线 = 平台前常态基线
      </div>
    </Card>}

    {!chosen && <Card title="逐日观察" hint="近 5 个交易日自动融合分时" flush>
      <RecentScans key={days[0]?.date} days={days.slice(0, 5)} />
      {!result.value ? <Empty busy={pending}>{result.error ? '结论读取失败' : '等待读取每日结论'}</Empty>
        : <DataTable<DayVerdict>
            columns={[
              {label: '日期', render: row =>
                <a className="rowbtn" href={href({name: 'radarTarget', target: row.date})}
                  onClick={event => event.stopPropagation()}><time dateTime={row.date}>{row.date}</time></a>},
              {label: '进出场判断', render: row => <DailyJudgmentCell row={row} />},
              {label: '分时集中', render: row => <BurstCell day={row.date} />},
              {label: '日线放量', align: 'right', render: row => <Tag tone={row.verdict === 'signal' ? 'red' : undefined}>{row.active_count}/{row.scored}</Tag>},
              {label: '宽基成交额', align: 'right', render: row => yi(row.total_all_amount ?? row.total_amount)},
              {label: '篮子涨跌', align: 'right', render: row => row.basket_return == null ? missing
                : <span className={row.basket_return >= 0 ? 'up num' : 'down num'}>{pctText(row.basket_return)}</span>},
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
  if (MACRO_IDS.has(id)) return <MacroDetail key={id} id={id} />;
  return <RadarDetail id={id} />;
}

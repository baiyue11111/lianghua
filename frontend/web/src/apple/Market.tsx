import {useEffect, useMemo} from 'react';
import Chart from '../shared/chart';
import {maSeries} from '@display/lib/ma-series';
import type {KlineResp, StockItem} from '@display/lib/market';
import type {BenchmarkSpec, BenchmarkSeries} from '@display/research/port';
import {go} from '../app/router';
import {useValue, useOperation} from '../interaction/model';
import {amount, day, errorMessage, number, percent, security, text} from '../shared/format';
import {Empty, KV, Notice, PageHead, Segmented, Sparkline} from './ui';
import {firstError} from './summary';

const FREQS = ['日', '周', '月', '年'] as const;
const ADJS = ['不复权', '前复权'] as const;
const MAS = [5, 10, 20, 60];
const MA_COLORS = ['#6e6e73', '#0071e3', '#c58b12', '#8154a8'];
// Presentation order for the index picker: broad benchmarks first, then style
// indices, then the total-return mirror. Anything unlisted follows in registry
// order, so a newly registered index still appears.
const INDEX_ORDER = ['hs300', 'sse_composite', 'szse_component', 'chinext',
  'csi500', 'csi1000', 'sse50', 'csi_dividend', 'csi_all_share_total'];
// Three fixed slots, Apple Stocks style: a preset that covers the common read,
// overridable per slot. Hick's law — 14 selectable cards on the first screen
// made every choice slower and pushed the chart off the fold.
const DEFAULT_SLOTS = ['nasdaq_composite', 'hs300', 'chinext'];
const DEFAULT_INDEX = 'hs300';

function klineOption(data: KlineResp, maOn: number[]) {
  const dates = data.dates.map(day);
  const closes = data.candles.map(candle => candle[1] as number);
  const n = data.dates.length;
  const from = Math.max(0, n - 120);
  return {
    backgroundColor: 'transparent', animation: false,
    grid: [{left: 58, right: 14, top: 12, height: '62%'}, {left: 58, right: 14, top: '75%', height: '14%'}],
    axisPointer: {link: [{xAxisIndex: 'all'}]},
    tooltip: {trigger: 'axis', backgroundColor: '#fff', borderColor: '#e8e8ed', textStyle: {color: '#1d1d1f', fontSize: 12}},
    xAxis: [0, 1].map(g => ({type: 'category' as const, data: dates, gridIndex: g,
      axisLine: {lineStyle: {color: '#e8e8ed'}}, axisTick: {show: false},
      axisLabel: g === 0 ? {show: false} : {color: '#63636b', fontSize: 10}})),
    yAxis: [
      {scale: true, gridIndex: 0, axisLine: {show: false}, axisTick: {show: false},
        splitLine: {lineStyle: {color: '#f2f2f5'}}, axisLabel: {color: '#63636b', fontSize: 10}},
      {scale: true, gridIndex: 1, axisLine: {show: false}, axisTick: {show: false},
        splitLine: {show: false}, axisLabel: {show: false}},
    ],
    // Dragging and wheeling move the window through time; they never zoom.
    // An inside dataZoom defaults to wheel=zoom and no zoomLock, which makes a
    // horizontal swipe feel like a resize instead of panning. Locking the span
    // and routing the wheel to move gives the trading-chart convention: slide
    // left/right to walk the whole loaded series.
    dataZoom: [{type: 'inside' as const, xAxisIndex: [0, 1], startValue: from, endValue: n - 1,
      zoomLock: true, moveOnMouseMove: true, moveOnMouseWheel: true, zoomOnMouseWheel: false},
      {type: 'slider' as const, xAxisIndex: [0, 1], bottom: 2, height: 12, startValue: from, endValue: n - 1,
        borderColor: 'transparent', backgroundColor: '#f5f5f7', fillerColor: 'rgba(0,113,227,.12)',
        handleStyle: {color: '#0071e3'}, textStyle: {color: '#63636b', fontSize: 10}}],
    series: [
      {name: 'K 线', type: 'candlestick' as const, xAxisIndex: 0, yAxisIndex: 0, data: data.candles,
        itemStyle: {color: '#d93025', color0: '#16875d', borderColor: '#d93025', borderColor0: '#16875d'},
        barMaxWidth: 12},
      ...maOn.map((period, index) => ({name: `MA${period}`, type: 'line' as const, xAxisIndex: 0, yAxisIndex: 0,
        data: maSeries(closes, period), smooth: false, symbol: 'none',
        lineStyle: {width: 1, color: MA_COLORS[index % MA_COLORS.length]}})),
      {name: '成交量', type: 'bar' as const, xAxisIndex: 1, yAxisIndex: 1,
        data: data.candles.map((candle, index) => ({value: data.volumes[index],
          itemStyle: {color: (candle[1] ?? 0) >= (candle[0] ?? 0) ? '#d9302566' : '#16875d66'}}))},
    ],
  };
}

function levelOption(series: BenchmarkSeries) {
  return {
    animation: false, backgroundColor: 'transparent',
    grid: {left: 58, right: 16, top: 16, bottom: 30},
    tooltip: {trigger: 'axis', textStyle: {fontSize: 12}},
    xAxis: {type: 'category' as const, data: series.points.map(point => day(point.at)),
      axisLine: {lineStyle: {color: '#e8e8ed'}}, axisTick: {show: false}, axisLabel: {color: '#63636b', fontSize: 10}},
    yAxis: {type: 'value' as const, scale: true, axisLine: {show: false}, axisTick: {show: false},
      splitLine: {lineStyle: {color: '#f2f2f5'}}, axisLabel: {color: '#63636b', fontSize: 10}},
    series: [{type: 'line' as const, showSymbol: false, data: series.points.map(point => point.close),
      lineStyle: {color: '#0071e3', width: 1.8}, areaStyle: {color: 'rgba(0,113,227,.08)'}}],
  };
}

function quote(points: number[]) {
  const first = points[0], last = points.at(-1);
  const change = first && last != null && points.length > 1 ? (last - first) / first : null;
  const tone = change == null || change === 0 ? '' : change > 0 ? ' up' : ' down';
  return {last, change: change == null ? null : `${change > 0 ? '+' : ''}${percent(change)}`, tone};
}

function SlotCard({id, spec, series, pending, failed, active, options, onSelect, onOpen}: {
  id: string;
  spec?: BenchmarkSpec;
  series?: BenchmarkSeries;
  pending: boolean;
  failed: boolean;
  active: boolean;
  options: BenchmarkSpec[];
  onSelect: (id: string) => void;
  onOpen: () => void;
}) {
  const points = useMemo(() => (series?.points ?? []).filter(point => Number.isFinite(point.close)), [series]);
  const {last, change, tone} = useMemo(() => quote(points.map(point => point.close)), [points]);
  const stroke = tone === ' up' ? '#d93025' : tone === ' down' ? '#16875d' : '#0071e3';
  return <div className="index-card" data-active={active ? 'true' : undefined}>
    <div className="index-head">
      <select className="index-select" aria-label="选择指数" value={id}
        onChange={event => onSelect(event.target.value)}>
        {options.length
          ? options.map(item => <option key={item.id} value={item.id}>{text(item.name) ?? item.id}</option>)
          : <option value={id}>{id}</option>}
      </select>
      <span className="index-tag">{spec?.return_type === 'total' ? '全收益' : text(spec?.currency) ?? ''}</span>
    </div>
    <button type="button" className="index-body" aria-pressed={active}
      title={`查看${spec?.name ?? id}走势`} onClick={onOpen}>
      {pending && last == null
        ? <span className="index-skel" aria-hidden="true" />
        : <span className="index-val num">{last != null ? amount(last) : '—'}</span>}
      <span className={`index-delta num${tone}`}>
        {change != null ? change
          : failed ? '读取失败' : pending ? '读取中' : '区间无数据'}
      </span>
      {points.length > 1 && <Sparkline points={points.slice(-40).map(point => point.close)} color={stroke} className="index-spark" />}
      {!!points.length && <span className="index-code">{day(points[0].at)} – {day(points.at(-1)?.at)}</span>}
    </button>
  </div>;
}

function useChart(kline: KlineResp | undefined, maOn: number[], levelSeries?: BenchmarkSeries) {
  const option = useMemo(() => {
    if (kline?.dates.length) return klineOption(kline, maOn);
    if (levelSeries?.points.length) return levelOption(levelSeries);
    return null;
  }, [kline, maOn, levelSeries]);
  const {last, change, tone} = useMemo(() => quote(
    (kline?.candles.map(candle => candle[1] as number) ?? levelSeries?.points.map(point => point.close) ?? [])
      .filter(Number.isFinite)), [kline, levelSeries]);
  return {option, last, change, tone};
}

export default function Market({initialCode}: {initialCode?: string} = {}) {
  const [kw, setKw] = useValue('apple:market', 'keyword', '');
  const [picked, setPicked] = useValue<StockItem | null>('apple:market', 'stock', null);
  const [watch, setWatch] = useValue<StockItem[]>('apple:market', 'watch', []);
  const [freq, setFreq] = useValue<string>('apple:market', 'freq', '日');
  const [adj, setAdj] = useValue<string>('apple:market', 'adj', '不复权');
  const [maOn, setMaOn] = useValue<number[]>('apple:market', 'ma', [5, 20]);
  const [slots, setSlots] = useValue<string[]>('apple:market', 'slots', DEFAULT_SLOTS);
  // The detail pane is a single subject at a time: an index, or a security.
  // Picking a security clears the index and vice versa, so the pane never has
  // two candidates competing for the same heading.
  const [indexId, setIndexId] = useValue('apple:market', 'index', DEFAULT_INDEX);

  // Deep-link support (#/market/sh.600984): resolve canonical StockItem via data.search
  // (exact same source as the search box) without overwriting picked with a bare code placeholder.
  const stock = initialCode && picked?.代码 !== initialCode ? null : picked;
  const deepLookup = useOperation<{items: StockItem[]}>(
    'apple:market:deeplink', 'data.search', {q: initialCode ?? ''}, !!initialCode && !stock,
  );
  useEffect(() => {
    const hit = deepLookup.value?.items.find(item => item.代码 === initialCode);
    if (!hit) return;
    setPicked(hit);
    setWatch(list => [hit, ...list.filter(item => item.代码 !== hit.代码)].slice(0, 8));
  }, [initialCode, deepLookup.value, setPicked, setWatch]);

  const catalog = useOperation<BenchmarkSpec[]>('apple:benchmarks', 'research.benchmarks', {}, true, true, {fresh: 60_000});
  // Each card shows the index over its own stored span. There is no range
  // picker: the data already knows how far back it goes, and a date box only
  // invited a window that could sit outside what was loaded.
  const slotA = useOperation<BenchmarkSeries>('apple:market:slotA', 'research.benchmark',
    {id: slots[0]}, true);
  const slotB = useOperation<BenchmarkSeries>('apple:market:slotB', 'research.benchmark',
    {id: slots[1]}, true);
  const slotC = useOperation<BenchmarkSeries>('apple:market:slotC', 'research.benchmark',
    {id: slots[2]}, true);
  const slotQueries = [slotA, slotB, slotC];

  const search = useOperation<{items: StockItem[]}>('apple:market:search', 'data.search', {q: kw.trim()}, !!kw.trim());
  const benchmarks = catalog.value ?? [];
  const ordered = [
    ...INDEX_ORDER.map(id => benchmarks.find(item => item.id === id)).filter((item): item is BenchmarkSpec => !!item),
    ...benchmarks.filter(item => !INDEX_ORDER.includes(item.id)),
  ];

  const subjectIndex = (initialCode || picked) ? null : (benchmarks.find(item => item.id === indexId) ?? null);
  // An index level is a point series: no adjustment, and its turnover is the
  // aggregate of the constituents, so the K-line stays on raw.
  const isLevel = !!subjectIndex && /^(sh|sz)\./.test(subjectIndex.code ?? '');
  const activeCode = initialCode ?? picked?.代码 ?? (isLevel ? subjectIndex!.code : '');
  const showBars = !!activeCode;
  const series = useOperation<KlineResp>('apple:market:bars', 'data.bars',
    {code: activeCode, freq, adj: isLevel ? '不复权' : adj}, showBars);
  // A benchmark outside the A-share dataset (Nasdaq, FX) has no bars; its
  // detail view is the close series it does have, not an error panel.
  const slotForIndex = slotQueries[slots.indexOf(indexId)];
  const detailLevel = useOperation<BenchmarkSeries>('apple:market:level', 'research.benchmark',
    {id: indexId}, !!subjectIndex && !isLevel && !slotForIndex);
  const levelSeries = showBars ? undefined : (slotForIndex ?? detailLevel).value;

  const kline = series.value;
  const {option, last, change, tone} = useChart(kline, maOn, levelSeries);
  const hits = search.value?.items ?? [];
  const errors = firstError(catalog.error, deepLookup.error);
  const chart = showBars ? series : slotForIndex ?? detailLevel;
  const hasSubject = showBars || !!subjectIndex;
  const busy = chart.status === 'pending';
  // The window actually rendered, stated next to the change it produced.
  const windowText = showBars
    ? (kline?.dates.length ? `${day(kline.dates[0])} – ${day(kline.dates[kline.dates.length - 1])}` : '未提供')
    : (levelSeries?.points?.length
      ? `${day(levelSeries.points[0].at)} – ${day(levelSeries.points[levelSeries.points.length - 1].at)}`
      : '未提供');

  function setSlot(index: number, id: string) {
    setSlots(list => list.map((item, i) => i === index ? id : item));
  }

  function openIndex(id: string) {
    setPicked(null);
    setIndexId(id);
    if (initialCode) go({name: 'market'}, true);
  }

  function pick(item: StockItem) {
    setPicked(item);
    setKw('');
    setWatch(list => [item, ...list.filter(entry => entry.代码 !== item.代码)].slice(0, 8));
    go({name: 'market', code: item.代码}, true);
  }

  const title = subjectIndex
    ? text(subjectIndex.name) ?? '指数'
    : text(stock?.名称) ?? (initialCode ? security(initialCode) : '证券');
  const subtitle = subjectIndex
    ? [security(subjectIndex.code), text(subjectIndex.provider),
        subjectIndex.return_type === 'total' ? '全收益指数' : '价格指数'].filter(Boolean).join(' · ')
    : [security(stock?.代码 ?? initialCode), text(stock?.交易所)].filter(Boolean).join(' · ');

  return <>
    <PageHead title="行情" />
    {errors && <Notice tone="error">{errorMessage(errors)}</Notice>}
    <div className="index-strip">
      {slots.map((id, index) => {
        const spec = benchmarks.find(item => item.id === id);
        return <SlotCard key={`${index}-${id}`} id={id} spec={spec}
          series={slotQueries[index].value}
          pending={slotQueries[index].status === 'pending'}
          failed={!!slotQueries[index].error}
          active={!!subjectIndex && indexId === id}
          options={ordered}
          onSelect={next => setSlot(index, next)}
          onOpen={() => openIndex(id)} />;
      })}
      {!benchmarks.length && <div className="card muted" style={{gridColumn: '1 / -1'}}>
        {catalog.status === 'pending' ? '读取基准指数目录…' : '暂无已登记的基准指数'}
      </div>}
    </div>

    <div className="market-layout">
      <aside className="card rail">
        <div className="search-wrap" onKeyDown={event => {
          if (event.key === 'Escape') setKw('');
        }}>
          <input className="input" aria-label="搜索股票代码或名称" placeholder="搜索代码或名称"
            value={kw} onChange={event => setKw(event.target.value)}
            type="search" />
          {!!kw.trim() && <div className="hits" onMouseDown={event => event.preventDefault()}>
            {!hits.length && <div role="status">{search.status === 'pending' ? '搜索中…' : search.error ? errorMessage(search.error) : '未找到证券'}</div>}
            {hits.map(item => <button key={item.代码} type="button" onClick={() => pick(item)}>
              <span>{text(item.名称) ?? '证券名称未提供'} <span className="faint">{security(item.代码)}</span></span>
              <span className="num">{item.最新收盘 != null ? amount(item.最新收盘) : '—'}</span>
            </button>)}</div>}
        </div>

        <div className="market-list">
          <div className="rail-group"><span>自选</span><span className="faint">{watch.length}</span></div>
          {!watch.length
            ? <div className="rail-empty">暂无自选</div>
            : watch.map(item => <button key={item.代码} type="button" className="rail-item"
                data-active={stock?.代码 === item.代码 ? 'true' : undefined}
                onClick={() => pick(item)}>
                <span><span className="nm">{text(item.名称) ?? '证券名称未提供'}</span>
                  <div className="cd">{security(item.代码)}</div></span>
                <span className="px num">{item.最新收盘 != null ? amount(item.最新收盘) : '—'}</span>
              </button>)}

          <div className="rail-group"><span>指数</span><span className="faint">{ordered.length}</span></div>
          {!ordered.length && <div className="rail-empty">读取指数目录…</div>}
          {ordered.map(spec => <button key={spec.id} type="button" className="rail-item"
            data-active={!!subjectIndex && indexId === spec.id ? 'true' : undefined}
            onClick={() => openIndex(spec.id)}>
            <span><span className="nm">{text(spec.name) ?? spec.id}</span>
              <div className="cd">{security(spec.code) ?? ''}{spec.return_type === 'total' ? ' · 全收益' : ''}</div></span>
          </button>)}
        </div>
      </aside>

      <section className="card detail" data-od-id="market-detail">
        {!hasSubject
          ? <Empty>暂无行情</Empty>
          : <>
            <div className="detail-head">
              <div>
                <div className="detail-name">{title}</div>
                <div className="detail-meta">{subtitle || '标的信息未提供'}</div>
              </div>
              <div className="detail-quote">
                <div className="detail-price num">
                  {last == null ? '—' : amount(last)}
                </div>
                <div className={`detail-delta num${tone}`}>{change ? `${change} 区间` : busy ? '读取中…' : chart.error ? '读取失败' : '区间无数据'}</div>
              </div>
            </div>

            {showBars && <div className="toolbar" style={{marginTop: 16}}>
              <Segmented<string> options={FREQS.map(item => ({value: item, label: item}))} value={freq} onChange={setFreq} label="周期" />
              {!isLevel && <Segmented<string> options={ADJS.map(item => ({value: item, label: item}))} value={adj}
                onChange={setAdj} label="复权" />}
              <div className="chip-list">
                {MAS.map(period => <button key={period} type="button" className="chip"
                  aria-pressed={maOn.includes(period)}
                  onClick={() => setMaOn(list => list.includes(period) ? list.filter(item => item !== period) : [...list, period])}>
                  MA{period}
                </button>)}
              </div>
              <span className="grow" />
              <button className="btn sm" type="button" disabled={!activeCode || series.status === 'pending'}
                onClick={() => void series.invoke()}>刷新</button>
            </div>}

            {chart.error && <Notice tone="error">
              {showBars ? `${freq}线 · ${isLevel ? '不复权' : adj}` : '收盘价'}读取失败
            </Notice>}
            {option ? <Chart option={option} height={showBars ? 360 : 300} />
              : !chart.error && <Empty busy={busy}>{showBars ? '暂无 K 线' : '暂无收盘序列'}</Empty>}

            <div className="divider" />
            {subjectIndex ? <>
              <div className="grid g2">
                <KV items={[
                  {name: '代码', value: security(subjectIndex.code)},
                  ...(isLevel ? [{name: '成交口径', value: '覆盖市场汇总'}] : []),
                  {name: '类型', value: subjectIndex.return_type === 'total' ? '全收益（含股息再投资）' : '价格（不含股息）'},
                  {name: '币种', value: text(subjectIndex.currency) ?? '未提供'},
                ]} />
                <KV items={[
                  {name: '数据源', value: text(subjectIndex.provider) ?? '未提供'},
                  {name: '起止', value: windowText},
                  {name: '观测数', value: isLevel
                    ? (kline?.dates.length ? `${kline.dates.length} 根 K 线` : '未提供')
                    : (levelSeries?.points.length ? `${levelSeries.points.length} 个收盘点` : '未提供')},
                ]} />
              </div>
            </> : stock && <>
              <div className="grid g2">
                <KV items={[
                  {name: '状态', value: text(stock.状态) ?? '未提供'},
                  {name: '行情日期', value: day(stock.行情日期)},
                  {name: '成交额', value: stock.成交额亿 != null ? `${number(stock.成交额亿)} 亿` : '未提供'},
                ]} />
                <KV items={[
                  {name: '图上区间', value: windowText},
                  {name: '观测数', value: kline?.dates.length ?? '未提供'},
                  {name: '首日', value: day(stock.首日)},
                  {name: '末日', value: day(stock.末日)},
                  {name: '周期 · 复权', value: `${freq} · ${adj}`},
                ]} />
              </div>
            </>}
          </>}
      </section>
    </div>
  </>;
}

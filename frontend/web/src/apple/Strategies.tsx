import {useMemo, useState} from 'react';
import type {Run, StrategyCatalog} from '@display/research/port';
import {visibleStrategies} from '@display/research/research-model';
import {useOperation} from '../interaction/model';
import {strategyGroups} from '../research/groups';
import {errorMessage, percent, text} from '../shared/format';
import {go, LIST_PAGE, withList} from '../app/router';
import type {ListQuery, Route, SortKey} from '../app/router';
import {ARCHIVE_QUERY, ARCHIVE_WINDOW, statusMix, truncated} from './queries';
import {Card, DataTable, Empty, KV, Notice, PageHead, Pager, Segmented, Tag} from './ui';
import {LiveSelector} from './LiveSelector';
import type {PaperSelectionState, ReconcileResult} from './LiveSelector';
import {firstError} from './summary';

type Group = ReturnType<typeof strategyGroups>[number];

const FACETS: {value: ListQuery['status']; label: string}[] = [
  {value: 'all', label: '全部'},
  {value: 'unverified', label: '有待验收'},
  {value: 'failed', label: '有失败'},
  {value: 'idle', label: '尚无尝试'},
];

// Only columns whose order is a fact about the data are offered. There is no
// "most recent" sort because the archive does not record when a run was made —
// a controller for an order the data cannot produce is a lie told in a dropdown.
const SORTS: {value: SortKey; label: string}[] = [
  {value: 'runs', label: '尝试数'},
  {value: 'name', label: '名称'},
  {value: 'total_return', label: '收益中位数'},
  {value: 'max_drawdown', label: '最大回撤中位数'},
];

function keeps(group: Group, status: ListQuery['status']): boolean {
  if (status === 'all') return true;
  if (status === 'idle') return group.runs.length === 0;
  if (status === 'failed') return group.runs.some(run => /fail|error/i.test(run.status));
  return group.runs.some(run => run.qualification === 'unverified');
}

function rank(groups: Group[], list: ListQuery): Group[] {
  // Filtering (and the metric sorts) come from the one implementation of "does
  // this strategy match what I typed": name, key, module, and run identities.
  const matches = visibleStrategies(groups, list.q, list.sort === 'runs' ? 'name' : list.sort,
    list.sort === 'runs' ? 'asc' : list.order);
  if (list.sort !== 'runs') return matches;
  return [...matches].sort((a, b) => {
    const delta = a.runs.length - b.runs.length;
    return (list.order === 'asc' ? delta : -delta) || a.name.localeCompare(b.name, 'zh-CN');
  });
}

export default function Strategies({list}: {list: ListQuery}) {
  const [selectorOpen, setSelectorOpen] = useState(false);
  const archives = useOperation<{items: Run[]; total?: number}>('apple:archives', 'research.runs', ARCHIVE_QUERY, true, true, {fresh: 30_000});
  const plugins = useOperation<StrategyCatalog>('apple:catalog', 'backtest.strategies', {}, true, true, {fresh: 60_000});
  const paperSelection = useOperation<PaperSelectionState>('apple:paper:selection', 'paper.selection', {}, true, true, {fresh: 15_000});
  const paperSelect = useOperation<PaperSelectionState>('apple:paper:select', 'paper.select', {}, true, false);
  const [review, setReview] = useState<{dry_run: boolean; allocator: string; max_pillars: number}>();
  const paperReconcile = useOperation<ReconcileResult>('apple:paper:reconcile', 'paper.reconcile', review, true, false);
  function select(input: object) {
    setReview(undefined);
    void paperSelect.invoke(input).then(() => paperSelection.invoke());
  }
  const activeStrategies = paperSelection.value?.active?.strategies ?? [];
  const activeModules = new Set(activeStrategies.map(item => item.module));
  const activeFactorCount = activeStrategies.reduce(
    (sum, item) => sum + (item.composition?.factor_count ?? 1), 0,
  );

  const runs = useMemo(() => archives.value?.items ?? [], [archives.value]);
  const runTotal = archives.value && (archives.value.total ?? runs.length);
  const mix = useMemo(() => statusMix(runs), [runs]);
  const catalog = plugins.value;
  const groups = useMemo(() => strategyGroups(runs, catalog?.items ?? []), [runs, catalog]);
  const shown = useMemo(() => rank(groups, list).filter(group => keeps(group, list.status)), [groups, list]);
  const pages = Math.max(1, Math.ceil(shown.length / LIST_PAGE));
  const page = Math.min(list.page, pages);
  const rows = shown.slice((page - 1) * LIST_PAGE, page * LIST_PAGE);
  const beyond = truncated(archives.value);
  const error = firstError(archives.error, plugins.error, paperSelection.error);
  const loading = archives.status === 'pending' || plugins.status === 'pending';

  const look = (change: Partial<ListQuery>) => go({name: 'strategies', list: withList(list, change)} as Route, true);
  const sortBy = (key: string) => look({
    sort: key as SortKey,
    order: list.sort === key && list.order === 'desc' ? 'asc' : 'desc',
    page: 1,
  });

  return <>
    <PageHead title="策略研究"
      subtitle={`已登记 ${catalog?.items?.length ?? '—'} 个策略 · 存档 ${runTotal ?? '—'} 次回测`}
      actions={<>
        <button className="btn" type="button" disabled={!paperSelection.value} onClick={() => setSelectorOpen(true)}>
          {activeFactorCount ? `实盘因子选择（${activeFactorCount}）` : '实盘因子选择'}
        </button>
        <button className="btn" type="button" disabled={archives.status === 'pending'} onClick={() => void archives.invoke()}>刷新列表</button>
        <button className="btn primary" type="button" onClick={() => go({name: 'newRun', module: ''})}>新建回测</button>
      </>} />

    <div className="grid split">
      <Card flush title="策略列表" className="strategy-list"
        extra={<>
          <input className="input" aria-label="搜索策略" placeholder="搜名字、模块或运行编号"
            value={list.q} onChange={event => look({q: event.target.value, page: 1})} />
          <select className="input" aria-label="排序" value={list.sort}
            onChange={event => look({sort: event.target.value as SortKey, page: 1})}>
            {SORTS.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}
          </select>
        </>}>
        <div className="toolbar" style={{padding: '0 20px'}}>
          <Segmented label="筛选策略" options={FACETS} value={list.status}
            onChange={value => look({status: value, page: 1})} />
        </div>
        <DataTable
          columns={[
            {label: '策略', sort: 'name', render: group => {
              const mod = group.spec?.module ?? group.runs[0]?.module ?? '';
              const isLive = !!mod && activeModules.has(mod);
              return <span className="inline" style={{gap: 6}}>
                <button className="rowbtn" type="button"
                  onClick={event => {event.stopPropagation(); openStrategy(group.key);}}>
                  {group.spec ? (text(group.spec.name) ?? '策略名称未提供') : '已移除策略'}</button>
                {isLive && <Tag tone="green">实盘中</Tag>}
              </span>;
            }},
            {label: '尝试', align: 'right', sort: 'runs', render: group => <span className="num">{archives.value ? group.runs.length : '—'}</span>},
            {label: '收益中位数', align: 'right', sort: 'total_return', render: group => <span className="num">
              {percent(group.metrics.total_return?.median)}</span>},
            {label: '回撤中位数', align: 'right', sort: 'max_drawdown', render: group => <span className="num">
              {percent(group.metrics.max_drawdown?.median)}</span>},
            {label: '状态', render: group => {
              const mix = statusMix(group.runs);
              if (!archives.value) return '—';
              if (!group.runs.length) return <span className="faint">尚无尝试</span>;
              return <span className="inline" style={{gap: 6}}>
                {!!mix.done && <Tag>{mix.done} 完成</Tag>}
                {!!mix.failed && <Tag tone="red">{mix.failed} 失败</Tag>}
                {!!mix.running && <Tag tone="blue">{mix.running} 运行中</Tag>}
              </span>;
            }},
          ]}
          rows={rows}
          sort={list.sort} order={list.order} onSort={sortBy}
          onRow={group => openStrategy(group.key)}
          empty={loading ? '读取策略中…' : list.q || list.status !== 'all' ? '没有符合筛选条件的策略' : '暂无策略'} />
        <Pager page={page} pages={pages} total={shown.length} unit="个策略"
          onPage={next => look({page: next})} />
      </Card>

      <div className="grid">
        <Card title="运行状态" hint="存档回测">
          {!runs.length ? <Empty busy={archives.status === 'pending'}>暂无存档回测</Empty> : <>
            <KV items={[
              {name: '完成', value: mix.done},
              {name: '运行中', value: mix.running},
              {name: '失败', value: mix.failed},
            ]} />
          </>}
        </Card>

        <Card title="数据集" hint="回测输入">
          <KV items={[
            {name: '可用数据集', value: catalog?.availability?.datasets?.length ?? '未提供'},
            {name: '目录状态', value: catalog?.availability?.ready ? '就绪' : '待检查'},
            {name: '问题项', value: catalog?.availability?.issues?.length ?? 0},
          ]} />
        </Card>
      </div>
    </div>
    {!!beyond && <Notice>{`列表只按存档窗口（最多 ${ARCHIVE_WINDOW} 条）计算，共 ${beyond} 条；超出部分不计入尝试数与中位数。`}</Notice>}
    {error && <Notice tone="error">{errorMessage(error)}</Notice>}
    {selectorOpen && paperSelection.value && (
      <LiveSelector
        state={paperSelection.value}
        groups={groups}
        busy={paperSelect.status === 'pending'}
        error={firstError(paperSelect.error, paperReconcile.error) ? errorMessage(firstError(paperSelect.error, paperReconcile.error)) : ''}
        reconcileResult={paperReconcile.value ?? null}
        reconciling={paperReconcile.status === 'pending'}
        onClose={() => {setReview(undefined); setSelectorOpen(false);}}
        onConfigureFactors={payload => select({action: 'configure_factors', ...payload, reason: 'ui_factor_config'})}
        onRollback={archiveId => select({action: 'rollback', archive_id: archiveId})}
        onReconcile={dryRun => {
          const input = {dry_run: dryRun, allocator: 'inverse_vol', max_pillars: 4};
          setReview(input);
          void paperReconcile.invoke(input).then(() => {
            if (!dryRun) void paperSelection.invoke();
          });
        }}
        onReset={() => select({action: 'reset', reason: 'ui_manual_reset'})}
      />
    )}
  </>;
}

function openStrategy(key: string) {
  go({name: 'strategy', key});
}

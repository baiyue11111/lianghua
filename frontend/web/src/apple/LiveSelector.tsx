import {useEffect, useRef, useState} from 'react';
import type {StrategyGroup} from '@display/research/research-model';
import {amount, day, number, percent, text} from '../shared/format';
import {go} from '../app/router';
import {Card, Notice, Tag} from './ui';

export type FactorItem = {
  id: string;
  name: string;
  category: string;
};

export type StrategyComposition = {
  weight_method: string;
  weight_method_label: string;
  ridge_halflife: number;
  positions: number;
  risk_control?: string | null;
  factor_count: number;
  factor_ids: string[];
  factors: FactorItem[];
};

export type PaperStrategyItem = {
  module: string;
  config: string | null;
  weight: number;
  weight_source: string;
  composition?: StrategyComposition | null;
};

export type PaperLedgerBrief = {
  id: string | null;
  strategy: string | null;
  config: string | null;
  strategies: PaperStrategyItem[];
  paper_start: string | null;
  days: number;
  initial_cash: number | null;
  equity: number | null;
  since_start_pct: number | null;
  created_at: string | null;
  updated_at: string | null;
  archived_at?: string | null;
  reason: string | null;
};

export type PaperSelectionState = {
  active: PaperLedgerBrief;
  archives: PaperLedgerBrief[];
  available_factors?: FactorItem[];
};

export type ReconcileResult = {
  action: 'keep' | 'replace' | 'evict' | string;
  applied: boolean;
  dry_run: boolean;
  duration_ms: number;
  reason: string;
  champion: {strategies: PaperStrategyItem[]; healthy: boolean; issues: string[]};
  challenger: {
    allocator: string;
    allocator_name: string;
    span: [string, string];
    observations: number;
    folds?: number;
    wfe?: number;
    pool_size?: number;
    strategies: PaperStrategyItem[];
    metrics: {total_return: number; cagr: number; sharpe: number | null; max_drawdown: number};
    positive_years: string;
    benchmark_nasdaq: {full: number; recent: number | null} | null;
    beats_nasdaq_full: boolean;
    beats_nasdaq_recent: boolean;
  } | null;
};

const CATEGORY_LABEL: Record<string, string> = {
  momentum: '动量反转',
  microstructure: '量价微结构',
  volume: '成交量流动性',
  fundamental: 'PIT 基本面',
};

const WEIGHT_METHODS = [
  {
    id: 'dynamic_ridge',
    name: '滚动半衰期在线秩岭回归',
  },
  {
    id: 'rolling_ic',
    name: '滚动 IC 加权',
  },
  {
    id: 'equal',
    name: '等权秩和',
  },
];

function findGroup(mod: string | null, groups: StrategyGroup[]): StrategyGroup | undefined {
  if (!mod) return undefined;
  return groups.find(g => g.spec?.module === mod || g.runs[0]?.module === mod || g.key === mod);
}

function moduleName(mod: string | null, groups: StrategyGroup[]): string {
  if (!mod) return '未启用（已暂停）';
  const hit = findGroup(mod, groups);
  return hit?.spec ? (text(hit.spec.name) ?? mod) : mod.split('.').pop() ?? mod;
}

export function LiveSelector({
  state,
  groups,
  busy,
  error,
  reconcileResult,
  reconciling,
  onClose,
  onConfigureFactors,
  onRollback,
  onReconcile,
  onReset,
}: {
  state: PaperSelectionState;
  groups: StrategyGroup[];
  busy: boolean;
  error: string;
  reconcileResult?: ReconcileResult | null;
  reconciling?: boolean;
  onClose: () => void;
  onConfigureFactors: (payload: {
    factors: string[];
    weight_method: string;
    ridge_halflife: number;
    positions: number;
  }) => void;
  onRollback: (archiveId: string) => void;
  onReconcile: (dryRun: boolean) => void;
  onReset: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  const activeComp = state.active.strategies[0]?.composition ?? null;
  const allFactors = state.available_factors ?? activeComp?.factors ?? [];

  const [checkedFactors, setCheckedFactors] = useState<string[]>(
    activeComp?.factor_ids ?? allFactors.map(f => f.id),
  );
  const [weightMethod, setWeightMethod] = useState<string>(activeComp?.weight_method ?? 'dynamic_ridge');
  const [halflife, setHalflife] = useState<string>(String(activeComp?.ridge_halflife ?? 90));
  const [positions, setPositions] = useState<string>(String(activeComp?.positions ?? 15));
  const [confirmReset, setConfirmReset] = useState(false);

  const checkedSet = new Set(checkedFactors);

  function toggleFactor(id: string) {
    if (checkedSet.has(id)) {
      setCheckedFactors(checkedFactors.filter(x => x !== id));
    } else {
      setCheckedFactors([...checkedFactors, id]);
    }
  }

  function openStrategy(mod: string | null) {
    if (!mod) return;
    const hit = findGroup(mod, groups);
    onClose();
    go({name: 'strategy', key: hit?.key ?? mod});
  }

  function applyFactors() {
    if (!checkedFactors.length) return;
    onConfigureFactors({
      factors: checkedFactors,
      weight_method: weightMethod,
      ridge_halflife: Number(halflife),
      positions: Number(positions),
    });
  }

  return (
    <dialog ref={dialog} aria-labelledby="factor-title" className="factor-dialog"
      onClose={onClose} onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="grid">
        {/* 顶栏 */}
        <div className="inline" style={{justifyContent: 'space-between'}}>
          <div>
            <h2 id="factor-title">实盘因子与权重</h2>
            <div className="faint" style={{fontSize: 12, marginTop: 2}}>
              {moduleName(state.active.strategy, groups)}{activeComp?.weight_method_label && ` · ${activeComp.weight_method_label}`} · 开户 {day(state.active.paper_start)} · 权益 {amount(state.active.equity)}
              {state.active.since_start_pct != null && <> · 累计 {percent(state.active.since_start_pct)}</>}
            </div>
          </div>
          <div className="inline">
            <button className="btn sm" type="button" disabled={busy || reconciling} onClick={() => onReconcile(true)}>
              {reconciling ? '巡检中…' : '自动巡检'}
            </button>
            {reconcileResult?.dry_run && (reconcileResult.action === 'replace' || reconcileResult.action === 'evict') && (
              <button className="btn sm primary" type="button" disabled={busy || reconciling} onClick={() => onReconcile(false)}>
                {reconcileResult.action === 'evict' ? '执行自动撤下' : '执行闭环替换'}
              </button>
            )}
            <button className="btn sm" type="button" onClick={() => dialog.current?.close()}>关闭</button>
          </div>
        </div>

        {error && <Notice tone="error">{error}</Notice>}

        {reconcileResult && (
          <div style={{
            padding: '10px 14px', borderRadius: 12,
            background: 'var(--surface)', border: '1px solid var(--border)',
            fontSize: 12, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10,
          }}>
            <span>{reconcileResult.reason}</span>
            <Tag tone={reconcileResult.action === 'keep' ? 'green' : reconcileResult.action === 'evict' ? 'red' : 'blue'}>
              {reconcileResult.action === 'keep' ? '健康' : reconcileResult.applied ? '已应用' : '待执行'}
            </Tag>
          </div>
        )}

        {/* 主体左右两栏：左侧勾选单因子 · 右侧权重配置 */}
        <div className="grid g2 columns">
          <Card title={`已选因子 ${checkedFactors.length} / ${allFactors.length}`} extra={<>
            <button className="btn sm" type="button" onClick={() => setCheckedFactors(allFactors.map(f => f.id))}>全选</button>
            <button className="btn sm" type="button" onClick={() => setCheckedFactors([])}>清空</button>
          </>}>
            <div className="factor-list">
              {allFactors.map(f => {
                const checked = checkedSet.has(f.id);
                return (
                  <label key={f.id} className="choice" title={f.id}>
                    <input type="checkbox" checked={checked} onChange={() => toggleFactor(f.id)} />
                    <span>{f.name}</span>
                    <span className="muted">{CATEGORY_LABEL[f.category] ?? f.category}</span>
                  </label>
                );
              })}
            </div>
          </Card>

          <Card title="权重策略" extra={state.active.strategy &&
            <button className="link" type="button" onClick={() => openStrategy(state.active.strategy)}>策略详情 ›</button>}>
            <form className="grid" onSubmit={event => {event.preventDefault(); applyFactors();}}>
              {WEIGHT_METHODS.map(m => <label key={m.id} className="choice">
                <input type="radio" name="weight_method" checked={weightMethod === m.id}
                  onChange={() => {
                    setWeightMethod(m.id);
                    if (m.id === 'equal') setHalflife(String(activeComp?.ridge_halflife ?? 90));
                  }} />
                {m.name}
              </label>)}
              <div className="grid g2">
                <label className="field"><span className="lbl">半衰期（交易日）</span>
                  <input className="input num" type="number" required min={10} max={1000} readOnly={weightMethod === 'equal'}
                    value={halflife} onChange={e => setHalflife(e.target.value)} />
                </label>
                <label className="field"><span className="lbl">目标持股数</span>
                  <input className="input num" type="number" required min={5} max={200}
                    value={positions} onChange={e => setPositions(e.target.value)} />
                </label>
              </div>
              <button className="btn primary" type="submit" disabled={busy || reconciling || !checkedFactors.length}>
                {busy ? '应用中…' : `备份并应用 ${checkedFactors.length} 个因子`}
              </button>
            </form>
          </Card>
        </div>

        <div className="grid g2 columns">
          <Card title="账本备份" hint={`${state.archives.length} 份`}>
            {!state.archives.length ? (
              <div className="faint" style={{fontSize: 11}}>暂无历史备份</div>
            ) : (
              <div style={{display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 120, overflowY: 'auto'}}>
                {state.archives.map(item => (
                  <div key={item.id} style={{
                    display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8,
                    padding: '6px 10px', borderRadius: 8,
                    background: 'var(--surface-2)',
                  }}>
                    <div style={{minWidth: 0}}>
                      <div style={{fontSize: 11.5, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>
                        {moduleName(item.strategy, groups)}
                      </div>
                      <div className="faint" style={{fontSize: 10.5}}>
                        {day(item.paper_start)} · {number(item.days, 0)}日 · {percent(item.since_start_pct)}
                      </div>
                    </div>
                    <button className="btn sm" type="button" disabled={busy || reconciling || !item.id} onClick={() => item.id && onRollback(item.id)}>
                      切回
                    </button>
                  </div>
                ))}
              </div>
            )}
          </Card>

          <Card title="重置模拟账本">
            {!confirmReset ? (
              <button className="btn" type="button" disabled={busy || reconciling} onClick={() => setConfirmReset(true)}>
                重置为 100 万
              </button>
            ) : (
              <div className="inline">
                <Notice>旧账本将归档。持仓清零，保留因子配置，以 ¥1,000,000 重新开户。</Notice>
                <button className="btn sm" type="button" disabled={busy} onClick={() => setConfirmReset(false)}>取消</button>
                <button className="btn sm" type="button" disabled={busy || reconciling}
                  style={{background: 'var(--up)', color: '#fff'}} onClick={() => {setConfirmReset(false); onReset();}}>
                  {busy ? '重置中…' : '确认重置开户'}
                </button>
              </div>
            )}
          </Card>
        </div>
      </div>
    </dialog>
  );
}

import {useState} from 'react';
import type {StrategyGroup} from '@display/research/research-model';
import {amount, day, number, percent, text} from '../shared/format';
import {go} from '../app/router';
import {Notice, Tag} from './ui';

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
    desc: '按近期截面预测力自动调整各因子权重（趋势市加动量、震荡市加反转）',
  },
  {
    id: 'rolling_ic',
    name: '滚动 IC 加权',
    desc: '按各单因子近期信息系数（IC）绝对值比例动态分配权重',
  },
  {
    id: 'equal',
    name: '等权秩和',
    desc: '所有勾选的单因子等权重叠加，零拟合、最朴素基准',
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
    const hl = Math.max(10, Math.min(1000, Number(halflife) || 90));
    const pos = Math.max(5, Math.min(200, Number(positions) || 15));
    onConfigureFactors({
      factors: checkedFactors,
      weight_method: weightMethod,
      ridge_halflife: hl,
      positions: pos,
    });
  }

  return (
    <div style={{
      position: 'fixed', inset: 0, zIndex: 1000,
      background: 'rgba(15, 23, 42, 0.36)', backdropFilter: 'blur(8px)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 20,
    }} onClick={onClose}>
      <div style={{
        width: 'min(820px, 100%)', maxHeight: '88vh', overflow: 'auto',
        background: 'var(--bg, #f5f5f7)', borderRadius: 20,
        boxShadow: '0 24px 60px rgba(0,0,0,0.22)',
        border: '1px solid var(--line, #e5e5ea)',
        padding: 22, display: 'flex', flexDirection: 'column', gap: 14,
      }} onClick={e => e.stopPropagation()}>

        {/* 顶栏 */}
        <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12}}>
          <div>
            <div style={{fontSize: 17, fontWeight: 600, letterSpacing: '-0.01em'}}>
              实盘因子与权重配置（{checkedFactors.length}）
            </div>
            <div className="faint" style={{fontSize: 12, marginTop: 2}}>
              当前生效：{moduleName(state.active.strategy, groups)} · {activeComp?.weight_method_label ?? '滚动在线秩岭回归'} · 开户 {day(state.active.paper_start)} · 权益 {amount(state.active.equity)}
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
            <button className="btn sm" type="button" onClick={onClose}>关闭</button>
          </div>
        </div>

        {error && <Notice tone="error">{error}</Notice>}

        {reconcileResult && (
          <div style={{
            padding: '10px 14px', borderRadius: 12,
            background: 'var(--card, #fff)', border: '1px solid var(--line, #e8e8ed)',
            fontSize: 12, display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10,
          }}>
            <span>{reconcileResult.reason}</span>
            <Tag tone={reconcileResult.action === 'keep' ? 'green' : reconcileResult.action === 'evict' ? 'red' : 'blue'}>
              {reconcileResult.action === 'keep' ? '健康' : reconcileResult.applied ? '已应用' : '待执行'}
            </Tag>
          </div>
        )}

        {/* 主体左右两栏：左侧勾选单因子 · 右侧权重配置 */}
        <div style={{display: 'grid', gridTemplateColumns: 'minmax(0, 1.15fr) minmax(0, 0.95fr)', gap: 14, alignItems: 'start'}}>
          {/* 左栏：单因子勾选 */}
          <div style={{
            background: 'var(--card, #fff)', borderRadius: 14, padding: 16,
            border: '1px solid var(--line, #e8e8ed)',
          }}>
            <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10}}>
              <span style={{fontSize: 13, fontWeight: 600}}>
                单因子组合（已选 {checkedFactors.length} / {allFactors.length} 个）
              </span>
              <div className="inline" style={{gap: 6}}>
                <button className="btn sm" type="button" onClick={() => setCheckedFactors(allFactors.map(f => f.id))}>全选</button>
                <button className="btn sm" type="button" onClick={() => setCheckedFactors([])}>清空</button>
              </div>
            </div>
            <div style={{display: 'flex', flexDirection: 'column', gap: 5, maxHeight: 330, overflowY: 'auto'}}>
              {allFactors.map(f => {
                const checked = checkedSet.has(f.id);
                return (
                  <label
                    key={f.id}
                    style={{
                      display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10,
                      padding: '8px 10px', borderRadius: 10, cursor: 'pointer',
                      border: `1px solid ${checked ? 'rgba(0, 113, 227, 0.35)' : 'transparent'}`,
                      background: checked ? 'rgba(0, 113, 227, 0.06)' : 'var(--surface-subtle, rgba(245,245,247,0.6))',
                    }}
                  >
                    <div style={{display: 'flex', alignItems: 'center', gap: 9, minWidth: 0}}>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleFactor(f.id)}
                        style={{width: 15, height: 15, accentColor: '#0071e3', flexShrink: 0}}
                      />
                      <div style={{minWidth: 0}}>
                        <div style={{fontSize: 12.5, fontWeight: checked ? 600 : 500}}>{f.name}</div>
                        <div className="faint" style={{fontSize: 10.5}}>{f.id}</div>
                      </div>
                    </div>
                    <span className="faint" style={{fontSize: 10.5, flexShrink: 0}}>
                      {CATEGORY_LABEL[f.category] ?? f.category}
                    </span>
                  </label>
                );
              })}
            </div>
          </div>

          {/* 右栏：权重配置 */}
          <div style={{
            background: 'var(--card, #fff)', borderRadius: 14, padding: 16,
            border: '1px solid var(--line, #e8e8ed)',
            display: 'flex', flexDirection: 'column', gap: 12,
          }}>
            <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between'}}>
              <span style={{fontSize: 13, fontWeight: 600}}>权重配置策略</span>
              {state.active.strategy && (
                <button
                  className="rowbtn"
                  type="button"
                  style={{fontSize: 11}}
                  onClick={() => openStrategy(state.active.strategy)}
                >
                  查看策略详情 ›
                </button>
              )}
            </div>

            <div style={{display: 'flex', flexDirection: 'column', gap: 8}}>
              {WEIGHT_METHODS.map(m => {
                const active = weightMethod === m.id;
                return (
                  <label
                    key={m.id}
                    style={{
                      display: 'flex', alignItems: 'flex-start', gap: 9,
                      padding: '10px 12px', borderRadius: 10, cursor: 'pointer',
                      border: `1px solid ${active ? 'rgba(0, 113, 227, 0.4)' : 'var(--line, #e8e8ed)'}`,
                      background: active ? 'rgba(0, 113, 227, 0.06)' : 'transparent',
                    }}
                  >
                    <input
                      type="radio"
                      name="weight_method"
                      checked={active}
                      onChange={() => setWeightMethod(m.id)}
                      style={{marginTop: 2, accentColor: '#0071e3'}}
                    />
                    <div>
                      <div style={{fontSize: 12.5, fontWeight: 600}}>{m.name}</div>
                      <div className="faint" style={{fontSize: 11, marginTop: 2, lineHeight: 1.45}}>{m.desc}</div>
                    </div>
                  </label>
                );
              })}
            </div>

            <div style={{display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, paddingTop: 4}}>
              <div>
                <div className="faint" style={{fontSize: 11, marginBottom: 4}}>动态半衰期（交易日）</div>
                <input
                  className="input num"
                  type="number"
                  min={10}
                  max={1000}
                  disabled={weightMethod === 'equal'}
                  value={halflife}
                  onChange={e => setHalflife(e.target.value)}
                  style={{width: '100%'}}
                />
              </div>
              <div>
                <div className="faint" style={{fontSize: 11, marginBottom: 4}}>目标持股数</div>
                <input
                  className="input num"
                  type="number"
                  min={5}
                  max={200}
                  value={positions}
                  onChange={e => setPositions(e.target.value)}
                  style={{width: '100%'}}
                />
              </div>
            </div>

            <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', paddingTop: 8, borderTop: '1px solid var(--line, #e8e8ed)'}}>
              <span className="faint" style={{fontSize: 11}}>切换前自动备份旧账本</span>
              <button
                className="btn sm primary"
                type="button"
                disabled={busy || !checkedFactors.length}
                onClick={applyFactors}
              >
                {busy ? '应用中…' : `应用 ${checkedFactors.length} 个因子配置`}
              </button>
            </div>
          </div>
        </div>

        {/* 底部：历史备份回滚 + 重置 100 万 */}
        <div style={{display: 'grid', gridTemplateColumns: 'minmax(0, 1.3fr) minmax(0, 0.9fr)', gap: 14, alignItems: 'start'}}>
          <div style={{
            background: 'var(--card, #fff)', borderRadius: 14, padding: 14,
            border: '1px solid var(--line, #e8e8ed)',
          }}>
            <div style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8}}>
              <span style={{fontSize: 12.5, fontWeight: 600}}>历史实盘备份 · 一键回滚</span>
              <span className="faint" style={{fontSize: 11}}>{state.archives.length} 份</span>
            </div>
            {!state.archives.length ? (
              <div className="faint" style={{fontSize: 11}}>暂无历史备份</div>
            ) : (
              <div style={{display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 120, overflowY: 'auto'}}>
                {state.archives.slice(0, 6).map(item => (
                  <div key={item.id} style={{
                    display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8,
                    padding: '6px 10px', borderRadius: 8,
                    background: 'var(--surface-subtle, rgba(245,245,247,0.7))',
                  }}>
                    <div style={{minWidth: 0}}>
                      <div style={{fontSize: 11.5, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap'}}>
                        {moduleName(item.strategy, groups)}
                      </div>
                      <div className="faint" style={{fontSize: 10.5}}>
                        {day(item.paper_start)} · {number(item.days, 0)}日 · {percent(item.since_start_pct)}
                      </div>
                    </div>
                    <button className="btn sm" type="button" disabled={busy} onClick={() => item.id && onRollback(item.id)}>
                      切回
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{
            background: 'rgba(255, 59, 48, 0.04)', borderRadius: 14, padding: 14,
            border: '1px solid rgba(255, 59, 48, 0.2)',
            display: 'flex', flexDirection: 'column', gap: 10,
          }}>
            <div>
              <div style={{fontSize: 12.5, fontWeight: 600, color: 'var(--red, #d93025)'}}>重置模拟账本</div>
              <div className="faint" style={{fontSize: 11, marginTop: 2, lineHeight: 1.45}}>
                归档旧账本并清空历史持仓，保留当前因子配置从 ¥1,000,000 重新开户。
              </div>
            </div>
            {!confirmReset ? (
              <button
                className="btn sm"
                type="button"
                disabled={busy}
                style={{color: 'var(--red, #d93025)', borderColor: 'rgba(255, 59, 48, 0.35)', alignSelf: 'flex-start'}}
                onClick={() => setConfirmReset(true)}
              >
                重置为 100 万
              </button>
            ) : (
              <div className="inline" style={{gap: 6}}>
                <button className="btn sm" type="button" disabled={busy} onClick={() => setConfirmReset(false)}>取消</button>
                <button
                  className="btn sm"
                  type="button"
                  disabled={busy}
                  style={{background: 'var(--red, #d93025)', color: '#fff', borderColor: 'var(--red, #d93025)'}}
                  onClick={() => {setConfirmReset(false); onReset();}}
                >
                  {busy ? '重置中…' : '确认重置开户'}
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

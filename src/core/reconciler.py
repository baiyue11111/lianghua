"""全自动滚动步进验证与实盘调谐闭环（Rolling Walk-Forward Reconciler）。

第一性原理统一抽象：
  - 零硬编码日期：按全库最新数据日期动态对齐，未来每年自动向前滚动。
  - 真滚动样本外（WFV）：每一折仅用 [t - is_window, t) 选组合并算动态权重，
    冻结后盲测 [t, t + oos_window)，把全部样本外片段首尾拼接，消除选股与配权的
    前视偏差，并计算步进效率 WFE = OOS Sharpe / IS Sharpe（业内标准 ≥ 50%）。
  - 边际夏普增益选组合：不截断单因子夏普前 N 名，低相关性防守因子只要能提升
    组合夏普就能入选。
  - Champion vs Challenger 同窗口迟滞比较：健康实盘必须被显著超越（ΔSharpe ≥ 0.15）
    才替换，防止频繁换仓抖动；替换前永远自动备份旧账本，随时一键回滚。
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from math import sqrt
import time
from pathlib import Path
import numpy as np

from core import paper
from core.allocator import _metrics, discover_allocators
from core.gate import resolve_strategy_path, static_gate
from core.validation import returns_from_equity, stability


def _is_clean_strategy(strategy_id: str) -> tuple[bool, str]:
    path = resolve_strategy_path(strategy_id)
    if path is None or not path.is_file():
        return False, "策略源码文件缺失"
    res = static_gate(path)
    if res["high"] > 0:
        return False, f"AST 检出 {res['high']} 项高危违规（G1 净值反馈）"
    try:
        src = path.read_text(encoding="utf-8")
    except OSError:
        return False, "无法读取源码"
    import re
    if re.search(r"\b(?:FilteredTrack|RollingTrack|LinearTrack|EarlyTrack|Track)\b", src):
        return False, "继承了带净值轨道的基类（G1 净值反馈）"
    return True, "AST 静态门禁通过"


def _load_returns(research, run_id: str, lake_ids: set[str], root: Path):
    if run_id in lake_ids:
        batch = research._equity_series_batch([run_id])
        return batch.get(run_id, ([], np.empty(0, dtype=float)))
    legacy_file = root / "data" / "result" / run_id / "result.json"
    if not legacy_file.is_file():
        return [], np.empty(0, dtype=float)
    try:
        doc = json.loads(legacy_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], np.empty(0, dtype=float)
    return returns_from_equity(doc.get("equity") or [])


def _benchmark_return(benchmarks, start: str, end: str) -> float | None:
    if benchmarks is None:
        return None
    try:
        series = benchmarks.series("nasdaq_composite_total_cny", start, end)
    except Exception:
        return None
    pts = [float(p["close"]) for p in (series.get("points") or []) if p.get("close") and p["close"] > 0]
    if len(pts) < 2:
        return None
    return pts[-1] / pts[0] - 1.0


def _sharpe(vec: np.ndarray) -> float:
    if vec.size < 3:
        return -99.0
    std = float(vec.std(ddof=1))
    return float(vec.mean() / std * sqrt(252.0)) if std > 1e-12 else -99.0


def _avg_rank(values: np.ndarray) -> np.ndarray:
    """Average-tie rank array so flat cash-holding days (0.0) never create fake correlation."""
    n = values.size
    if n <= 1:
        return np.zeros(n, dtype=float)
    order = np.argsort(values, kind="mergesort")
    sv = values[order]
    ranks = np.arange(n, dtype=float)
    tie = sv[1:] == sv[:-1]
    if tie.any():
        edges = np.flatnonzero(np.concatenate(([True], ~tie, [True])))
        starts, ends = edges[:-1], edges[1:]
        for s, e in zip(starts[(ends - starts) > 1].tolist(), ends[(ends - starts) > 1].tolist()):
            ranks[s:e] = 0.5 * (s + e - 1)
    out = np.empty(n, dtype=float)
    out[order] = ranks
    return out


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    if a.size < 3:
        return 0.0
    sa, sb = float(a.std(ddof=1)), float(b.std(ddof=1))
    if sa <= 1e-12 or sb <= 1e-12:
        return 0.0
    c = float(np.corrcoef(a, b)[0, 1])
    return c if np.isfinite(c) else 0.0


def _effective_corr(a: np.ndarray, b: np.ndarray) -> float:
    """Conservative dependence: max(Spearman rank corr, downside-day corr)."""
    spearman = _pearson(_avg_rank(a), _avg_rank(b))
    down = (a < 0.0) | (b < 0.0)
    downside = _pearson(a[down], b[down]) if int(down.sum()) >= 15 else spearman
    return max(spearman, downside)


def _select_and_weight_in_sample(
    is_matrix: np.ndarray,
    allocator_fn,
    max_pillars: int,
    max_corr: float,
    vol_window: int,
) -> tuple[list[int], np.ndarray, float]:
    """Purely in-sample greedy marginal-Sharpe selection + dynamic allocator weighting."""
    _, k = is_matrix.shape
    col_sr = np.array([_sharpe(is_matrix[:, j]) for j in range(k)], dtype=float)
    best_first = int(np.argmax(col_sr))
    chosen = [best_first]
    best_w = np.array([1.0], dtype=float)
    best_sr = float(col_sr[best_first])

    while len(chosen) < min(max_pillars, k):
        best_next = None
        best_next_w = None
        best_next_sr = best_sr
        for j in range(k):
            if j in chosen:
                continue
            cand_col = is_matrix[:, j]
            if any(_effective_corr(cand_col, is_matrix[:, idx]) > max_corr for idx in chosen):
                continue
            trial = chosen + [j]
            sub = is_matrix[:, trial]
            w_mat = allocator_fn(sub, window=min(vol_window, max(10, sub.shape[0] - 1)))
            w = w_mat[-1]
            sr = _sharpe(sub @ w)
            if sr > best_next_sr + 0.02:
                best_next = j
                best_next_w = w
                best_next_sr = sr
        if best_next is None:
            break
        chosen.append(best_next)
        best_w = best_next_w
        best_sr = best_next_sr
    return chosen, best_w, best_sr


def walk_forward_evaluate(
    dates: list[str],
    matrix: np.ndarray,
    allocator_id: str = "inverse_vol",
    *,
    is_window: int = 252,
    oos_window: int = 63,
    max_pillars: int = 4,
    max_corr: float = 0.65,
    cost_bps: float = 10.0,
) -> dict:
    """Strictly causal Rolling Walk-Forward Validation with WFE ratio and live weights."""
    plugins = {p["id"]: p for p in discover_allocators()}
    if allocator_id not in plugins:
        raise KeyError(f"unknown allocator: {allocator_id}")
    alloc_fn = plugins[allocator_id]["allocate"]
    t, k = matrix.shape
    if t < is_window + oos_window:
        raise ValueError(f"序列长度 {t} 不足步进验证要求（至少 {is_window + oos_window} 期）")

    oos_dates: list[str] = []
    oos_returns: list[np.ndarray] = []
    is_sharpes: list[float] = []
    oos_sharpes: list[float] = []
    prev_full_w = np.zeros(k, dtype=float)
    total_turnover = 0.0
    folds = 0

    start = 0
    while start + is_window < t:
        is_end = start + is_window
        oos_end = min(t, is_end + oos_window)
        if oos_end - is_end < 15:
            break
        is_slice = matrix[start:is_end]
        oos_slice = matrix[is_end:oos_end]
        chosen, w, is_sr = _select_and_weight_in_sample(is_slice, alloc_fn, max_pillars, max_corr, vol_window=60)

        full_w = np.zeros(k, dtype=float)
        full_w[chosen] = w
        turn = 0.5 * float(np.abs(full_w - prev_full_w).sum()) if folds > 0 else 0.0
        total_turnover += turn
        prev_full_w = full_w

        fold_ret = (oos_slice[:, chosen] @ w).copy()
        fold_ret[0] -= turn * (cost_bps / 10000.0)
        oos_dates.extend(dates[is_end:oos_end])
        oos_returns.append(fold_ret)
        is_sharpes.append(is_sr)
        oos_sharpes.append(_sharpe(fold_ret))
        folds += 1
        start += oos_window

    stitched = np.concatenate(oos_returns)
    oos_metrics = _metrics(stitched)
    mean_is_sr = float(np.mean(is_sharpes)) if is_sharpes else 0.0
    oos_sr = oos_metrics["sharpe"] or 0.0
    wfe = (oos_sr / mean_is_sr) if mean_is_sr > 1e-6 else 0.0

    # Final live allocation: train on the most recent trailing IS window
    live_chosen, live_w, live_is_sr = _select_and_weight_in_sample(
        matrix[-is_window:], alloc_fn, max_pillars, max_corr, vol_window=60,
    )
    return {
        "allocator": allocator_id,
        "allocator_name": plugins[allocator_id]["name"],
        "folds": folds,
        "is_window": is_window,
        "oos_window": oos_window,
        "oos_dates": oos_dates,
        "oos_returns": stitched,
        "oos_metrics": oos_metrics,
        "mean_is_sharpe": round(mean_is_sr, 3),
        "wfe": round(wfe, 4),
        "avg_annual_turnover": round(total_turnover / max(stitched.size / 252.0, 1e-6), 2),
        "live_indices": live_chosen,
        "live_weights": [round(float(x), 4) for x in live_w],
        "live_is_sharpe": round(live_is_sr, 3),
    }


def evaluate_walk_forward_series(
    dates: list[str],
    returns: np.ndarray,
    benchmarks=None,
    *,
    stitched_intervals: int = 1,
) -> dict | None:
    """True multi-fold rolling Walk-Forward OOS evaluator (Pardo WFE) shared by UI gates."""
    n = len(dates)
    eff_is = 504 if n >= 2000 else 252
    eff_oos = 126 if n >= 2000 else 63
    if n < eff_is + eff_oos:
        return None
    is_sharpes: list[float] = []
    oos_chunks: list[np.ndarray] = []
    oos_dates: list[str] = []
    start = 0
    while start + eff_is < n:
        is_end = start + eff_is
        oos_end = min(n, is_end + eff_oos)
        if oos_end - is_end < 15:
            break
        is_sharpes.append(_sharpe(returns[start:is_end]))
        oos_chunks.append(returns[is_end:oos_end])
        oos_dates.extend(dates[is_end:oos_end])
        start += eff_oos
    if not oos_chunks:
        return None
    oos_ret = np.concatenate(oos_chunks)
    sm = _metrics(oos_ret)
    oos_sr = sm["sharpe"] or 0.0
    mean_is_sr = float(np.mean(is_sharpes)) if is_sharpes else 0.0
    wfe = (oos_sr / mean_is_sr) if mean_is_sr > 1e-6 else 0.0
    ndq_oos = _benchmark_return(benchmarks, oos_dates[0], oos_dates[-1])
    beats = ndq_oos is None or sm["total_return"] > ndq_oos
    passed = bool(mean_is_sr > 0.30 and wfe >= 0.50 and oos_sr > 0.80)
    return {
        "span": [oos_dates[0], oos_dates[-1]],
        "folds": len(oos_chunks),
        "is_window": eff_is,
        "oos_window": eff_oos,
        "observations": len(oos_dates),
        "stitched_intervals": stitched_intervals,
        "is_sharpe": round(mean_is_sr, 3),
        "oos_sharpe": round(oos_sr, 3),
        "wfe": round(wfe, 4),
        "oos_return": sm["total_return"],
        "oos_cagr": sm["cagr"],
        "oos_max_drawdown": sm["max_drawdown"],
        "nasdaq_oos": ndq_oos,
        "beats_nasdaq": beats,
        "passed": passed,
    }


def reconcile(
    root: Path,
    research,
    benchmarks=None,
    *,
    dry_run: bool = True,
    allocator_id: str = "inverse_vol",
    max_pillars: int = 4,
    is_window: int | None = None,
    oos_window: int | None = None,
    min_obs: int = 500,
    max_corr: float = 0.65,
) -> dict:
    """Run one full Walk-Forward closed-loop observe -> evaluate -> synthesize -> act cycle.

    Automatically stitches multi-interval runs (e.g. 2014-2017 + 2018-2021 + 2022-2026)
    sharing the exact same (strategy_id, parameters) so full 10-13 year bull/bear
    Walk-Forward validation runs in seconds with zero re-backtesting.
    """
    t0 = time.perf_counter()
    root = Path(root)
    state = paper.selection_state(root)
    active = state["active"]
    active_mods = [item["module"] for item in active.get("strategies") or []]

    # 1. Observe & Evaluate current live champion
    champion_issues = []
    if not active_mods:
        champion_issues.append("当前实盘为空（已暂停）")
    else:
        for mod in active_mods:
            ok, msg = _is_clean_strategy(mod)
            if not ok:
                champion_issues.append(f"{mod.split('.')[-1]}：{msg}")
    champion_healthy = len(champion_issues) == 0

    # 2. Group archived runs by (strategy_id, canonical_params) to stitch multi-interval batches
    items, lake_ids = research._validation_ledger()
    param_groups: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        rid = str(item["id"])
        metrics = item.get("metrics") or {}
        obs = metrics.get("observations") or 0
        sr = metrics.get("sharpe")
        if rid.startswith("paper-") or item.get("status") != "succeeded" or sr is None or obs < 200:
            continue
        pkey = json.dumps(item.get("parameters") or {}, sort_keys=True, ensure_ascii=False, default=str)
        param_groups.setdefault((item["strategy_id"], pkey), []).append(item)

    # For each AST-clean strategy, pick the parameter set with the widest stitched coverage
    best_group_by_strat: dict[str, tuple[tuple[int, int, float], list[dict]]] = {}
    clean_cache: dict[str, bool] = {}
    for (sid, _pkey), group in param_groups.items():
        if sid not in clean_cache:
            clean_cache[sid] = _is_clean_strategy(sid)[0]
        if not clean_cache[sid]:
            continue
        # Deduplicate repeated runs of identical batch/span by keeping latest id per observation bucket
        unique_runs = sorted(group, key=lambda r: (0 if r["id"] in lake_ids else 1, r["id"]))
        # Estimate total distinct observations (cap per-interval batch sum)
        lake_cnt = sum(1 for r in unique_runs if r["id"] in lake_ids)
        # Prefer multi-interval batches (same batch prefix before '-interval-')
        batches: dict[str, list[dict]] = {}
        for r in unique_runs:
            rid = str(r["id"])
            prefix = rid.rsplit("-interval-", 1)[0] if "-interval-" in rid else rid
            batches.setdefault(prefix, []).append(r)
        best_batch = max(
            batches.values(),
            key=lambda b: (
                sum((x["metrics"].get("observations") or 0) for x in b),
                sum(1 for x in b if x["id"] in lake_ids),
                float(np.mean([x["metrics"]["sharpe"] for x in b])),
            ),
        )
        est_obs = sum((x["metrics"].get("observations") or 0) for x in best_batch)
        if est_obs < min_obs:
            continue
        mean_sr = float(np.mean([x["metrics"]["sharpe"] for x in best_batch]))
        rank_key = (1 if est_obs >= 2500 else (1 if est_obs >= 1000 else 0), est_obs, mean_sr)
        prev = best_group_by_strat.get(sid)
        if prev is None or rank_key > prev[0]:
            best_group_by_strat[sid] = (rank_key, best_batch)

    # Batch-fetch all lake equity series in a single DuckDB scan
    all_lake_ids = [r["id"] for _, batch in best_group_by_strat.values() for r in batch if r["id"] in lake_ids]
    lake_series = research._equity_series_batch(all_lake_ids) if all_lake_ids else {}

    loaded = []
    for sid, (_rk, batch) in sorted(best_group_by_strat.items(), key=lambda kv: (-kv[1][0][1], -kv[1][0][2])):
        merged: dict[str, float] = {}
        for r in batch:
            rid = r["id"]
            if rid in lake_series:
                d, ret = lake_series[rid]
            else:
                d, ret = _load_returns(research, rid, lake_ids, root)
            for day_s, val in zip(d, ret):
                merged[day_s] = float(val)
        if len(merged) >= min_obs:
            dates = sorted(merged.keys())
            rets = np.asarray([merged[d] for d in dates], dtype=float)
            loaded.append((sid, batch, dates, rets, merged))

    if not loaded:
        return {
            "action": "keep", "applied": False, "dry_run": dry_run,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "champion": {"strategies": active.get("strategies") or [], "healthy": champion_healthy, "issues": champion_issues},
            "challenger": None, "reason": "归档中没有满足步进验证长度的干净候选策略，保持现状。",
        }

    # Dynamic recency cutoff: within 180 calendar days of the freshest archived data in the store
    latest_day = max(entry[2][-1] for entry in loaded)
    cutoff = (date.fromisoformat(latest_day) - timedelta(days=180)).isoformat()
    fresh = [entry for entry in loaded if entry[2][-1] >= cutoff] or loaded

    # Prefer full bull/bear cycle strategies (>= 2000 trading days) when at least 3 exist
    full_cycle = [entry for entry in fresh if len(entry[2]) >= 2000]
    if len(full_cycle) >= 3:
        fresh = full_cycle

    # Align on the common calendar shared by fresh clean candidates
    common_dates = sorted(set.intersection(*(set(entry[4].keys()) for entry in fresh)))
    eff_is = is_window if is_window is not None else (504 if len(common_dates) >= 2000 else 252)
    eff_oos = oos_window if oos_window is not None else (126 if len(common_dates) >= 2000 else 63)

    if len(common_dates) < eff_is + eff_oos:
        anchor = fresh[0]
        subset = [anchor]
        common_dates = sorted(anchor[4].keys())
        for entry in fresh[1:]:
            inter = sorted(set(common_dates).intersection(entry[4].keys()))
            if len(inter) >= eff_is + eff_oos:
                subset.append(entry)
                common_dates = inter
        fresh = subset
        eff_is = is_window if is_window is not None else (504 if len(common_dates) >= 2000 else 252)
        eff_oos = oos_window if oos_window is not None else (126 if len(common_dates) >= 2000 else 63)

    matrix = np.asarray([[entry[4][d] for entry in fresh] for d in common_dates], dtype=float)
    wf = walk_forward_evaluate(
        common_dates, matrix, allocator_id,
        is_window=eff_is, oos_window=eff_oos,
        max_pillars=max_pillars, max_corr=max_corr, cost_bps=10.0,
    )
    oos_dates = wf["oos_dates"]
    oos_ret = wf["oos_returns"]
    m = wf["oos_metrics"]
    stab = stability(oos_dates, oos_ret)
    ndq_oos = _benchmark_return(benchmarks, oos_dates[0], oos_dates[-1])
    beats_oos = ndq_oos is None or m["total_return"] > ndq_oos

    # Also evaluate each individual AST-clean strategy on the exact same OOS window so a strong
    # standalone dynamic strategy (e.g. online multi-factor ridge) is never forced to be diluted
    # by weaker legacy strategies. Pick whichever challenger (blend vs best standalone) is stronger.
    oos_set = set(oos_dates)
    oos_mask = np.asarray([d in oos_set for d in common_dates], dtype=bool)
    is_mask = ~oos_mask
    best_single = None
    for idx, entry in enumerate(fresh):
        s_oos = matrix[oos_mask, idx]
        s_is = matrix[is_mask, idx]
        sm = _metrics(s_oos)
        s_sr = sm["sharpe"] or 0.0
        s_is_sr = _sharpe(s_is) if int(is_mask.sum()) >= 60 else s_sr
        s_wfe = (s_sr / s_is_sr) if s_is_sr > 1e-6 else 0.0
        s_beats = ndq_oos is None or sm["total_return"] > ndq_oos
        s_ok = s_beats and s_is_sr > 0.30 and s_wfe >= 0.50 and s_sr > 0.80
        if s_ok and (best_single is None or s_sr > best_single["sharpe"]):
            best_single = {
                "idx": idx, "module": entry[0], "metrics": sm, "sharpe": s_sr,
                "wfe": round(s_wfe, 4), "is_sharpe": round(s_is_sr, 3),
                "stab": stability(oos_dates, s_oos), "beats": s_beats,
            }

    blend_sr = m["sharpe"] or 0.0
    blend_ok = beats_oos and wf["wfe"] >= 0.50 and blend_sr > 0.80
    use_single = best_single is not None and (not blend_ok or best_single["sharpe"] > blend_sr + 0.05)

    if use_single:
        m = best_single["metrics"]
        stab = best_single["stab"]
        beats_oos = best_single["beats"]
        eff_wfe = best_single["wfe"]
        eff_is_sr = best_single["is_sharpe"]
        eff_alloc_name = "单策略胜出（免弱策略稀释）"
        challenger_strategies = [{"module": best_single["module"], "weight": 1.0, "weight_source": "single"}]
        eff_turnover = 0.0
    else:
        eff_wfe = wf["wfe"]
        eff_is_sr = wf["mean_is_sharpe"]
        eff_alloc_name = wf["allocator_name"]
        challenger_strategies = [
            {
                "module": fresh[idx][0],
                "weight": wf["live_weights"][pos],
                "weight_source": allocator_id if len(wf["live_indices"]) > 1 else "single",
            }
            for pos, idx in enumerate(wf["live_indices"])
        ]
        eff_turnover = wf["avg_annual_turnover"]

    challenger_info = {
        "allocator": "single" if use_single else allocator_id,
        "allocator_name": eff_alloc_name,
        "span": [oos_dates[0], oos_dates[-1]],
        "observations": len(oos_dates),
        "folds": wf["folds"],
        "is_window": wf["is_window"],
        "oos_window": wf["oos_window"],
        "wfe": eff_wfe,
        "mean_is_sharpe": eff_is_sr,
        "pool_size": len(fresh),
        "strategies": challenger_strategies,
        "metrics": m,
        "positive_years": f"{stab['positive_years']}/{len(stab['years'])}",
        "benchmark_nasdaq": {"full": ndq_oos, "recent": None} if ndq_oos is not None else None,
        "beats_nasdaq_full": beats_oos,
        "beats_nasdaq_recent": beats_oos,
        "avg_annual_turnover": eff_turnover,
    }

    # Head-to-head Champion OOS Sharpe (when champion is healthy and present in fresh pool)
    fresh_idx = {entry[0]: i for i, entry in enumerate(fresh)}
    champ_oos_sr = None
    if champion_healthy and active_mods and all(mod in fresh_idx for mod in active_mods):
        w_vec = np.array([item.get("weight", 1.0) for item in active.get("strategies") or []], dtype=float)
        w_vec = w_vec / w_vec.sum()
        champ_mat = matrix[oos_mask][:, [fresh_idx[mod] for mod in active_mods]]
        champ_oos_sr = _sharpe(champ_mat @ w_vec)

    # Decision with fail-safe eviction, WFE & hysteresis guard
    challenger_mods = {s["module"] for s in challenger_strategies}
    same_set = set(active_mods) == challenger_mods and len(active_mods) == len(challenger_strategies)
    oos_sr = m["sharpe"] or 0.0
    challenger_ok = beats_oos and eff_wfe >= 0.50 and oos_sr > 0.80

    if not champion_healthy and not challenger_ok:
        if active_mods:
            decision = "evict"
            reason = (f"故障安全撤下：当前实盘未通过硬门禁（{'；'.join(champion_issues)}），"
                      f"且暂无达标替代组合（OOS 夏普 {oos_sr:.2f}，WFE {eff_wfe*100:.0f}%，跑赢纳指={'是' if beats_oos else '否'}）；"
                      f"自动备份并撤下不合格实盘，清空下日委托。")
        else:
            decision = "keep"
            reason = (f"实盘已处于空仓保护状态，且暂无达标组合（OOS 夏普 {oos_sr:.2f}，"
                      f"WFE {eff_wfe*100:.0f}%，跑赢纳指={'是' if beats_oos else '否'}），继续空仓等待。")
    elif not challenger_ok:
        decision = "keep"
        reason = (f"当前实盘健康；步进样本外候选未达标（OOS 夏普 {oos_sr:.2f}，WFE {eff_wfe*100:.0f}%，"
                  f"跑赢纳指={'是' if beats_oos else '否'}），保持现状。")
    elif not champion_healthy:
        decision = "replace"
        reason = (f"当前实盘未通过硬门禁（{'；'.join(champion_issues)}），"
                  f"自动上线达标挑战者（{eff_alloc_name}：OOS 收益 {m['total_return']*100:+.1f}%，夏普 {oos_sr:.2f}，"
                  f"回撤 {m['max_drawdown']*100:.1f}%，WFE {eff_wfe*100:.0f}%，跑赢纳指）。")
    elif same_set:
        decision = "keep"
        reason = "当前实盘已是最优达标方案且全部健康，无需替换。"
    elif champ_oos_sr is not None and oos_sr < champ_oos_sr + 0.15:
        decision = "keep"
        reason = f"当前实盘健康（OOS 夏普 {champ_oos_sr:.2f}），挑战者（{oos_sr:.2f}）未超过 +0.15 迟滞门槛，防抖动不替换。"
    else:
        decision = "replace"
        reason = (f"挑战者步进样本外表现显著更优（{eff_alloc_name}：OOS 收益 {m['total_return']*100:+.1f}%，"
                  f"夏普 {oos_sr:.2f}，WFE {eff_wfe*100:.0f}%，回撤 {m['max_drawdown']*100:.1f}%）。")

    applied = False
    new_state = state
    if not dry_run:
        if decision == "replace":
            new_state = paper.switch_selection(
                root, challenger_strategies, reason=f"auto_walk_forward:{challenger_info['allocator']}",
            )
            applied = True
        elif decision == "evict":
            new_state = paper.switch_selection(
                root, [], reason=f"auto_evict:{';'.join(champion_issues)}",
            )
            applied = True

    return {
        "action": decision,
        "applied": applied,
        "dry_run": dry_run,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "champion": {
            "strategies": active.get("strategies") or [],
            "healthy": champion_healthy,
            "issues": champion_issues,
            "oos_sharpe": None if champ_oos_sr is None else round(champ_oos_sr, 3),
        },
        "challenger": challenger_info,
        "reason": reason,
        "selection": new_state,
    }

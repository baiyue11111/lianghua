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
import hashlib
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


_LEGACY_RETURNS_CACHE: dict[tuple[str, int], tuple[list[str], np.ndarray]] = {}


def _extract_legacy_equity_file(path: Path) -> list[dict]:
    """Extract only the ``"equity":[...]`` array from a legacy result.json via zero-copy mmap."""
    import mmap
    size = path.stat().st_size
    if size <= 0:
        return []
    with path.open("rb") as fh:
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            for marker in (b'"equity":[', b'"equity": ['):
                pos = mm.find(marker)
                if pos >= 0:
                    arr_start = mm.find(b"[", pos)
                    end = mm.find(b"]", arr_start)
                    if arr_start >= 0 and end > arr_start:
                        try:
                            parsed = json.loads(mm[arr_start:end + 1].decode("utf-8"))
                            if isinstance(parsed, list):
                                return parsed
                        except (ValueError, UnicodeDecodeError):
                            pass
            doc = json.loads(mm[:].decode("utf-8"))
    return doc.get("equity") or [] if isinstance(doc, dict) else []


def _load_returns(research, run_id: str, lake_ids: set[str], root: Path):
    if run_id in lake_ids:
        batch = research._equity_series_batch([run_id])
        return batch.get(run_id, ([], np.empty(0, dtype=float)))
    legacy_file = root / "data" / "result" / run_id / "result.json"
    if not legacy_file.is_file():
        return [], np.empty(0, dtype=float)
    try:
        key = (str(legacy_file), legacy_file.stat().st_mtime_ns)
        cached = _LEGACY_RETURNS_CACHE.get(key)
        if cached is not None:
            return cached
        equity = _extract_legacy_equity_file(legacy_file)
        res = returns_from_equity(equity)
        if len(_LEGACY_RETURNS_CACHE) >= 256:
            _LEGACY_RETURNS_CACHE.clear()
        _LEGACY_RETURNS_CACHE[key] = res
        return res
    except (OSError, ValueError):
        return [], np.empty(0, dtype=float)


def _load_benchmark_points(benchmarks) -> list[tuple[str, float]] | None:
    """Fetch full FX-converted Nasdaq CNY chart series once (resilient to short FX lag)."""
    if benchmarks is None:
        return None
    try:
        series = benchmarks.series("nasdaq_composite_total_cny")
    except Exception:
        return None
    pts = [
        (str(p["at"])[:10], float(p["close"]))
        for p in (series.get("points") or [])
        if p.get("at") and p.get("close") and float(p["close"]) > 0
    ]
    return pts if len(pts) >= 2 else None


def _benchmark_stats(
    benchmarks,
    start: str,
    end: str,
    *,
    cached_points: list[tuple[str, float]] | None = None,
) -> dict | None:
    """Return total_return, sharpe, and max_drawdown of Nasdaq CNY over [start, end]."""
    pts: list[tuple[str, float]] = []
    if cached_points is not None:
        pts = [p for p in cached_points if start <= p[0] <= end]
    elif benchmarks is not None:
        try:
            series = benchmarks.series("nasdaq_composite_total_cny", start, end)
            pts = [
                (str(p["at"])[:10], float(p["close"]))
                for p in (series.get("points") or [])
                if p.get("at") and p.get("close") and float(p["close"]) > 0
            ]
        except Exception:
            full = _load_benchmark_points(benchmarks)
            if full:
                pts = [p for p in full if start <= p[0] <= end]
    if len(pts) < 2:
        return None
    closes = np.asarray([c for _, c in pts], dtype=float)
    rets = closes[1:] / closes[:-1] - 1.0
    m = _metrics(rets)
    return {
        "total_return": float(closes[-1] / closes[0] - 1.0),
        "sharpe": m.get("sharpe"),
        "max_drawdown": m.get("max_drawdown"),
        "span": [pts[0][0], pts[-1][0]],
    }


def _benchmark_return(benchmarks, start: str, end: str) -> float | None:
    stats = _benchmark_stats(benchmarks, start, end)
    return None if stats is None else stats["total_return"]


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
    cached_benchmark_points: list[tuple[str, float]] | None = None,
    include_series: bool = False,
) -> dict | None:
    """True multi-fold rolling Walk-Forward OOS evaluator (Pardo WFE) shared by UI & reconciler."""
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
    oos_mdd = sm["max_drawdown"]
    mean_is_sr = float(np.mean(is_sharpes)) if is_sharpes else 0.0
    wfe = (oos_sr / mean_is_sr) if mean_is_sr > 1e-6 else 0.0
    bench_stats = _benchmark_stats(
        benchmarks, oos_dates[0], oos_dates[-1], cached_points=cached_benchmark_points,
    )
    ndq_oos = None if bench_stats is None else bench_stats["total_return"]
    ndq_sr = None if bench_stats is None else bench_stats.get("sharpe")
    ndq_mdd = None if bench_stats is None else bench_stats.get("max_drawdown")
    beats_raw = ndq_oos is None or sm["total_return"] > ndq_oos
    beats_risk_adj = bool(
        ndq_sr is not None and ndq_mdd is not None and oos_mdd is not None
        and oos_sr >= float(ndq_sr) + 0.10
        and float(oos_mdd) >= float(ndq_mdd)
    )
    beats = beats_raw or beats_risk_adj
    passed = bool(mean_is_sr > 0.30 and wfe >= 0.50 and oos_sr > 0.80)
    out = {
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
        "oos_max_drawdown": oos_mdd,
        "nasdaq_oos": ndq_oos,
        "nasdaq_sharpe": None if ndq_sr is None else round(float(ndq_sr), 3),
        "nasdaq_max_drawdown": ndq_mdd,
        "beats_nasdaq": beats,
        "beats_nasdaq_raw": beats_raw,
        "beats_nasdaq_risk_adj": beats_risk_adj,
        "passed": passed,
    }
    if include_series:
        out["oos_metrics"] = sm
        out["oos_dates"] = oos_dates
        out["oos_returns"] = oos_ret
    return out


def _has_cherry_picked_codes(market: dict | None) -> bool:
    if not isinstance(market, dict):
        return False
    codes = market.get("codes")
    return isinstance(codes, (list, tuple)) and len(codes) > 0


def _market_contract_parts(market: dict | None) -> tuple[list[dict], str | None, str]:
    m = market if isinstance(market, dict) else {}
    filters = [dict(f) for f in (m.get("filters") or ()) if isinstance(f, dict) and f.get("field")]
    filters.sort(key=lambda f: (str(f.get("field")), str(f.get("op") or "").lower(), json.dumps(f.get("value"), sort_keys=True, default=str)))
    idx = str(m["index"]) if m.get("index") else None
    sig = json.dumps({"index": idx, "filters": filters}, sort_keys=True, ensure_ascii=False, default=str)
    return filters, idx, sig


def _arena_slug_and_label(
    module: str,
    params: dict | None,
    market_filters: list[dict] | None = None,
) -> tuple[str, str]:
    short = module.rsplit(".", 1)[-1]
    clean_params = dict(params or {})
    if short == "multi_factor" and clean_params:
        factors = str(clean_params.get("factors") or "all").strip()
        exp_mode = str(clean_params.get("exposure_mode") or "").strip()
        wm = str(clean_params.get("weight_method") or "dynamic_ridge").strip()
        parts = [short]
        if "," not in factors and len(factors) <= 24:
            parts.append(factors)
        else:
            digest = hashlib.sha1(
                json.dumps(clean_params, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()[:6]
            parts.append(f"f{len(factors.split(','))}_{digest}")
        if exp_mode and exp_mode != "vol_target":
            parts.append(exp_mode)
        if wm and wm != "dynamic_ridge":
            parts.append(wm)
        slug = paper.normalize_arena_id("_".join(parts))
        label_bits = [factors if "," not in factors else f"{len(factors.split(','))}因子"]
        if exp_mode and exp_mode != "vol_target":
            label_bits.append(exp_mode)
        if wm and wm != "dynamic_ridge":
            label_bits.append(wm)
        return slug, f"multi_factor ({' · '.join(label_bits)})"
    slug = paper.normalize_arena_id(short)
    return slug, short


def reconcile(
    root: Path,
    research,
    benchmarks=None,
    *,
    dry_run: bool = True,
    allocator_id: str = "inverse_vol",
    max_pillars: int = 4,
    max_arenas: int = 8,
    is_window: int | None = None,
    oos_window: int | None = None,
    min_obs: int = 500,
    max_corr: float = 0.65,
) -> dict:
    """Run one full Walk-Forward closed-loop observe -> evaluate -> enroll -> graduate cycle.

    - Discovers all AST-clean, gate-passing candidates across the full stitched archive.
    - Auto-enrolls healthy candidates (with frozen immutable params configs) into the
      parallel Paper Arena so multiple healthy strategies run side-by-side in forward OOS.
    - Evaluates frequency-calibrated graduation gates on all active arenas and creates a
      pending promotion proposal on Real Live (never silently moving real live capital).
    """
    t0 = time.perf_counter()
    root = Path(root)
    live_book = paper.report(root, ledger_id="live")
    state = paper.selection_state(root)
    active = state["active"]
    active_strategies = (live_book.get("strategies") or []) if live_book.get("mode") == "live" and live_book.get("rows") else (active.get("strategies") or [])
    active_mods = [item["module"] for item in active_strategies]

    # 1. Observe & Evaluate current live champion (standby is valid & healthy when awaiting graduation)
    champion_issues = []
    for mod in active_mods:
        ok, msg = _is_clean_strategy(mod)
        if not ok:
            champion_issues.append(f"{mod.split('.')[-1]}：{msg}")
    champion_healthy = len(champion_issues) == 0

    # 2. Group archived runs by (strategy_id, canonical_params, market_contract) to stitch multi-interval batches
    items, lake_ids = research._validation_ledger()
    param_groups: dict[tuple[str, str, str], list[dict]] = {}
    for item in items:
        rid = str(item["id"])
        metrics = item.get("metrics") or {}
        obs = metrics.get("observations") or 0
        sr = metrics.get("sharpe")
        market = item.get("market") if isinstance(item.get("market"), dict) else {}
        if (rid.startswith("paper-") or item.get("status") != "succeeded" or sr is None or obs < 200
                or _has_cherry_picked_codes(market)):
            continue
        pkey = json.dumps(item.get("parameters") or {}, sort_keys=True, ensure_ascii=False, default=str)
        _, _, msig = _market_contract_parts(market)
        param_groups.setdefault((item["strategy_id"], pkey, msig), []).append(item)

    # Keep the strongest stitched batch per (strategy preset bucket, market contract)
    best_group_by_key: dict[tuple[str, str], tuple[tuple[int, float, int], str, dict, list[dict], str | None, list[dict]]] = {}
    clean_cache: dict[str, bool] = {}
    for (sid, _pkey, msig), group in param_groups.items():
        if sid.rsplit(".", 1)[-1].startswith("exp_"):
            continue
        if sid not in clean_cache:
            clean_cache[sid] = _is_clean_strategy(sid)[0]
        if not clean_cache[sid]:
            continue
        unique_runs = sorted(group, key=lambda r: (0 if r["id"] in lake_ids else 1, r["id"]))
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
        # Prefer full-history/multi-year tier (>=1000d) then higher Sharpe so a better config wins over a stale longer one.
        tier = 2 if est_obs >= 2000 else (1 if est_obs >= 1000 else 0)
        rank_key = (tier, mean_sr, est_obs)
        params = dict(best_batch[0].get("parameters") or {})
        market = best_batch[0].get("market") if isinstance(best_batch[0].get("market"), dict) else {}
        mfilters, mindex, _ = _market_contract_parts(market)
        base_bucket = _arena_slug_and_label(sid, params, mfilters)[0] if sid.rsplit(".", 1)[-1] == "multi_factor" else sid
        bucket_key = (base_bucket, msig)
        prev = best_group_by_key.get(bucket_key)
        if prev is None or rank_key > prev[0]:
            best_group_by_key[bucket_key] = (rank_key, sid, params, mfilters, mindex, best_batch)

    # Batch-fetch all lake equity series in a single DuckDB scan
    all_lake_ids = [r["id"] for _, _, _, _, _, batch in best_group_by_key.values() for r in batch if r["id"] in lake_ids]
    lake_series = research._equity_series_batch(all_lake_ids) if all_lake_ids else {}

    loaded = []
    for _bucket, (_rk, sid, params, mfilters, mindex, batch) in sorted(
        best_group_by_key.items(), key=lambda kv: (-kv[1][0][0], -kv[1][0][1], -kv[1][0][2]),
    ):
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
            loaded.append((sid, batch, dates, rets, merged, params, mfilters, mindex))

    if not loaded:
        return {
            "action": "keep", "applied": False, "dry_run": dry_run,
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
            "champion": {"strategies": active_strategies, "healthy": champion_healthy, "issues": champion_issues},
            "challenger": None, "healthy_candidates": [], "arenas_enrolled": [], "graduated": [],
            "pending_promotion": live_book.get("pending_promotion"),
            "reason": "归档中没有满足步进验证长度的干净候选策略，保持现状。",
        }

    # Dynamic recency cutoff: within 180 calendar days of the freshest archived data in the store
    latest_day = max(entry[2][-1] for entry in loaded)
    cutoff = (date.fromisoformat(latest_day) - timedelta(days=180)).isoformat()
    fresh_all = [entry for entry in loaded if entry[2][-1] >= cutoff] or loaded

    # Single benchmark fetch shared across every candidate & portfolio-blend check
    cached_bench_pts = _load_benchmark_points(benchmarks)

    # Evaluate every recent AST-clean candidate independently with the SINGLE unified multi-fold
    # evaluate_walk_forward_series() (no unrelated stale strategy can truncate another's history).
    best_single = None
    healthy_candidates: list[dict] = []
    for idx, entry in enumerate(fresh_all):
        sid, batch, dates, rets, _merged, params, mfilters, mindex = entry
        if sid.rsplit(".", 1)[-1].startswith("exp_"):
            continue
        wf_one = evaluate_walk_forward_series(
            dates, rets, benchmarks,
            stitched_intervals=len(batch),
            cached_benchmark_points=cached_bench_pts,
            include_series=True,
        )
        if wf_one is None or wf_one["folds"] < 4:
            continue
        s_sr = float(wf_one["oos_sharpe"])
        s_mdd = wf_one["oos_max_drawdown"]
        s_mdd_ok = s_mdd is None or float(s_mdd) >= -0.35
        s_ok = bool(wf_one["passed"] and wf_one["beats_nasdaq"] and s_mdd_ok)
        if s_ok:
            slug, label = _arena_slug_and_label(sid, params, mfilters)
            cand = {
                "idx": idx,
                "arena_id": slug,
                "label": label,
                "module": sid,
                "params": params,
                "market_filters": mfilters,
                "market_index": mindex,
                "metrics": wf_one["oos_metrics"],
                "sharpe": round(s_sr, 3),
                "wfe": wf_one["wfe"],
                "is_sharpe": wf_one["is_sharpe"],
                "stab": stability(wf_one["oos_dates"], wf_one["oos_returns"]),
                "beats": wf_one["beats_nasdaq"],
                "span": wf_one["span"],
                "observations": wf_one["observations"],
                "folds": wf_one["folds"],
            }
            healthy_candidates.append(cand)
            if best_single is None or (s_sr, wf_one["observations"]) > (best_single["sharpe"], best_single["observations"]):
                best_single = cand
    healthy_candidates.sort(key=lambda c: (-c["sharpe"], -(c["metrics"].get("total_return") or 0.0)))

    # Align a clean cross-strategy pool for multi-strategy portfolio-blend comparison
    full_cycle = [entry for entry in fresh_all if len(entry[2]) >= 2000]
    fresh = full_cycle if len(full_cycle) >= 3 else fresh_all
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
    bench_pool = _benchmark_stats(benchmarks, oos_dates[0], oos_dates[-1], cached_points=cached_bench_pts)
    ndq_oos = None if bench_pool is None else bench_pool["total_return"]
    beats_oos = ndq_oos is None or m["total_return"] > ndq_oos
    oos_set = set(oos_dates)
    oos_mask = np.asarray([d in oos_set for d in common_dates], dtype=bool)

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
        eff_span = best_single["span"]
        eff_obs = best_single["observations"]
        eff_folds = best_single["folds"]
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
        eff_span = [oos_dates[0], oos_dates[-1]]
        eff_obs = len(oos_dates)
        eff_folds = wf["folds"]

    challenger_info = {
        "allocator": "single" if use_single else allocator_id,
        "allocator_name": eff_alloc_name,
        "span": eff_span,
        "observations": eff_obs,
        "folds": eff_folds,
        "is_window": wf["is_window"],
        "oos_window": wf["oos_window"],
        "wfe": eff_wfe,
        "mean_is_sharpe": eff_is_sr,
        "pool_size": len(fresh_all),
        "strategies": challenger_strategies,
        "metrics": m,
        "positive_years": f"{stab['positive_years']}/{len(stab['years'])}",
        "benchmark_nasdaq": {"full": ndq_oos, "recent": None} if ndq_oos is not None else None,
        "beats_nasdaq_full": beats_oos,
        "beats_nasdaq_recent": beats_oos,
        "avg_annual_turnover": eff_turnover,
    }

    # Head-to-head Champion OOS Sharpe (when champion is active and present in fresh pool)
    fresh_idx: dict[str, int] = {}
    for i, entry in enumerate(fresh):
        fresh_idx.setdefault(entry[0], i)
    champ_oos_sr = None
    if champion_healthy and active_mods and all(mod in fresh_idx for mod in active_mods):
        w_vec = np.array([item.get("weight", 1.0) for item in active_strategies], dtype=float)
        w_vec = w_vec / w_vec.sum()
        champ_mat = matrix[oos_mask][:, [fresh_idx[mod] for mod in active_mods]]
        champ_oos_sr = _sharpe(champ_mat @ w_vec)

    # 3. Parallel Paper Arena Enrollment + Frequency-Calibrated Graduation Proposal (never silently swaps Real Live)
    arenas_enrolled: list[str] = []
    disqualified_ids: list[str] = []
    graduated_arenas: list[dict] = []
    pending_promotion = live_book.get("pending_promotion")
    applied = False

    if not dry_run:
        paper.ensure_dual_track(root)
        for cand in healthy_candidates[:max_arenas]:
            resolved_slug, already_enrolled, challenger_tag = paper.resolve_arena_slot(
                root,
                arena_id=cand["arena_id"],
                module=cand["module"],
                params=cand["params"] or None,
                market_filters=cand.get("market_filters"),
                market_index=cand.get("market_index"),
            )
            bt_meta = {
                "oos_sharpe": cand["sharpe"],
                "is_sharpe": cand["is_sharpe"],
                "wfe": cand["wfe"],
                "oos_return": cand["metrics"].get("total_return"),
                "oos_max_drawdown": cand["metrics"].get("max_drawdown"),
                "span": cand["span"],
            }
            if already_enrolled:
                existing_doc = paper._read(root, paper.arena_ledger_id(resolved_slug))
                cfg_rel = (existing_doc or {}).get("config") or ""
                enrolled = paper.register_arena(
                    root,
                    arena_id=resolved_slug,
                    module=cand["module"],
                    config_rel=cfg_rel,
                    label=cand["label"],
                    backtest_meta=bt_meta,
                    reason="auto_walk_forward",
                )
            else:
                cfg_rel = paper.freeze_strategy_config(
                    root,
                    arena_id=resolved_slug,
                    module=cand["module"],
                    params=cand["params"] or None,
                    market_filters=cand.get("market_filters"),
                    market_index=cand.get("market_index"),
                )
                label = f"{cand['label']} · {challenger_tag}" if challenger_tag else cand["label"]
                enrolled = paper.register_arena(
                    root,
                    arena_id=resolved_slug,
                    module=cand["module"],
                    config_rel=cfg_rel,
                    label=label,
                    backtest_meta=bt_meta,
                    reason="auto_walk_forward",
                )
            if enrolled.get("created"):
                arenas_enrolled.append(enrolled["arena_id"])
                applied = True

        # Check graduation and circuit-breaker status across all arenas
        arenas = paper.list_arenas(root)
        for arena in arenas:
            grad = arena["graduation"]
            if arena["arena_status"] == "active" and grad["disqualified"]:
                paper.set_arena_status(root, arena["arena_id"], "disqualified", reason="live_circuit_breaker")
                disqualified_ids.append(arena["arena_id"])
                applied = True
            elif grad["ready"] and arena["arena_status"] == "active":
                graduated_arenas.append(arena)

        live_now = paper.report(root, ledger_id="live")
        if graduated_arenas:
            best_grad = max(
                graduated_arenas,
                key=lambda a: (
                    a["graduation"]["sharpe"] if a["graduation"]["sharpe"] is not None else -99.0,
                    a["graduation"]["total_return"] if a["graduation"]["total_return"] is not None else -99.0,
                ),
            )
            live_is_standby = not live_now.get("strategy")
            already_same = live_now.get("promoted_from") == best_grad["arena_id"]
            existing_prop = live_now.get("pending_promotion") or {}
            can_propose = live_is_standby
            if not live_is_standby and not already_same:
                live_grad = paper.evaluate_graduation(live_now, root)
                cand_sr = best_grad["graduation"]["sharpe"]
                live_sr = live_grad.get("sharpe")
                if cand_sr is not None and (live_sr is None or cand_sr >= live_sr + 0.15):
                    can_propose = True
            if can_propose and existing_prop.get("arena_id") != best_grad["arena_id"]:
                g = best_grad["graduation"]
                pending_promotion = paper.propose_promotion(
                    root,
                    best_grad["arena_id"],
                    reason=(
                        f"模拟盘已满 {g['days']}/{g['min_days']} 交易日（{g['frequency_label']} · "
                        f"{g['rebalances']}/{g['min_rebalances']} 次调仓），累计收益 "
                        f"{(g['total_return'] or 0) * 100:+.2f}%、回撤 {(g['max_drawdown'] or 0) * 100:.1f}%，满足毕业条件，待你确认切入实盘。"
                    ),
                )
                applied = True
    else:
        for arena in paper.list_arenas(root):
            if arena["graduation"]["ready"] and arena["arena_status"] == "active":
                graduated_arenas.append(arena)

    # 4. Human-readable decision summary
    if pending_promotion:
        decision = "propose_promotion"
        reason = f"有模拟盘已达毕业标准（{pending_promotion.get('label')}），已生成实盘晋升待审批卡片，等待确认后切入真正实盘。"
    elif arenas_enrolled:
        decision = "enroll"
        reason = f"已自动将 {len(arenas_enrolled)} 个健康达标策略加入模拟实盘竞技场并行孵化（{', '.join(arenas_enrolled)}）；真正实盘保持稳健等待毕业。"
    elif healthy_candidates:
        decision = "keep"
        names = "、".join(c["label"] for c in healthy_candidates[:4])
        reason = f"发现 {len(healthy_candidates)} 个健康达标策略（{names}），模拟实盘并行孵化中，等待达到按频率计算的毕业观察期。"
    else:
        decision = "keep"
        reason = "暂未发现新的全门禁达标策略，现有实盘与模拟竞技场保持现状。"

    return {
        "action": decision,
        "applied": applied,
        "dry_run": dry_run,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "champion": {
            "strategies": active_strategies,
            "healthy": champion_healthy,
            "issues": champion_issues,
            "oos_sharpe": None if champ_oos_sr is None else round(champ_oos_sr, 3),
        },
        "challenger": challenger_info,
        "healthy_candidates": [
            {
                "arena_id": c["arena_id"],
                "label": c["label"],
                "module": c["module"],
                "sharpe": c["sharpe"],
                "wfe": c["wfe"],
                "total_return": c["metrics"].get("total_return"),
                "max_drawdown": c["metrics"].get("max_drawdown"),
                "span": c["span"],
            }
            for c in healthy_candidates
        ],
        "arenas_enrolled": arenas_enrolled,
        "disqualified_arenas": disqualified_ids,
        "graduated": [a["arena_id"] for a in graduated_arenas],
        "pending_promotion": pending_promotion,
        "reason": reason,
        "selection": paper.selection_state(root),
    }

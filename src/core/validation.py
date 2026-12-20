"""过拟合检验：Deflated Sharpe、PBO（CSCV）与稳定性。

全部是纯函数。回测挑出来的"最好"策略，收益里混着多次尝试带来的运气；这里把
尝试次数折算进夏普，并检查样本内最优在样本外是否还排得靠前。
"""

from __future__ import annotations

import itertools
from math import e, isfinite, sqrt
from statistics import NormalDist

import numpy as np

_NORMAL = NormalDist()
_EULER = 0.5772156649015329


def _finite(value, name):
    if not isfinite(value):
        raise ValueError(f"{name} must be finite")
    return float(value)


def returns_from_equity(points):
    """净值点 -> (日期, 简单收益)。按 `at` 排序，权益非正的点跳过。"""
    ordered = sorted((p for p in points if p.get("equity") is not None), key=lambda p: str(p["at"]))
    dates, values = [], []
    previous = None
    for point in ordered:
        equity = _finite(point["equity"], "equity")
        if equity <= 0:
            continue
        if previous is not None:
            dates.append(str(point["at"])[:10])
            values.append(equity / previous - 1.0)
        previous = equity
    return dates, np.asarray(values, dtype=float)


def moments(returns):
    """每期（不年化）夏普、偏度与原始峰度（正态=3）。"""
    values = np.asarray(returns, dtype=float)
    if values.size and not np.all(np.isfinite(values)):
        raise ValueError("returns must be finite")
    n = int(values.size)
    if n < 3:
        return {"n": n, "sharpe": None, "skew": 0.0, "kurtosis": 3.0}
    mean = float(values.mean())
    std = float(values.std(ddof=1))
    if std == 0:
        return {"n": n, "sharpe": None, "skew": 0.0, "kurtosis": 3.0}
    centred = values - mean
    population = float(np.sqrt(np.mean(centred ** 2)))
    skew = float(np.mean(centred ** 3) / population ** 3) if population else 0.0
    kurtosis = float(np.mean(centred ** 4) / population ** 4) if population else 3.0
    return {"n": n, "sharpe": mean / std, "skew": skew, "kurtosis": kurtosis}


def expected_max_sharpe(sharpe_variance, trials):
    """N 次独立尝试中，纯运气能达到的最大夏普期望。"""
    variance = _finite(sharpe_variance, "sharpe_variance")
    if variance < 0:
        raise ValueError("sharpe_variance must not be negative")
    if trials <= 1:
        return 0.0
    return sqrt(variance) * ((1 - _EULER) * _NORMAL.inv_cdf(1 - 1 / trials)
                             + _EULER * _NORMAL.inv_cdf(1 - 1 / (trials * e)))


def probabilistic_sharpe(sr, benchmark, n, skew, kurtosis):
    """真实夏普超过 benchmark 的概率，计入偏度与峰度。"""
    sr, benchmark = _finite(sr, "sr"), _finite(benchmark, "benchmark")
    denominator = 1 - skew * sr + (kurtosis - 1) / 4 * sr ** 2
    if denominator <= 0:
        raise ValueError("sharpe variance estimate must be positive")
    return _NORMAL.cdf((sr - benchmark) * sqrt(max(n - 1, 0)) / sqrt(denominator))


def deflated_sharpe(sr, n, skew, kurtosis, trial_sharpes):
    values = [_finite(v, "trial sharpe") for v in trial_sharpes]
    variance = float(np.var(values, ddof=1)) if len(values) >= 2 else 0.0
    threshold = expected_max_sharpe(variance, len(values))
    return {"dsr": probabilistic_sharpe(sr, threshold, n, skew, kurtosis),
            "sr_star": threshold, "trials": len(values), "sharpe_variance": variance}


def pbo(matrix, blocks=16):
    """回测过拟合概率（CSCV，Bailey 等）。matrix 为 T×N 的每期收益。

    先计算各分块的充分统计量（中心化后的和与平方和），再对全部 C(S, S/2) 组合
    做一次性向量化求值，复杂度从 O(C·T·N) 降到 O(C·N)。
    """
    data = np.asarray(matrix, dtype=float)
    if data.ndim != 2 or not np.all(np.isfinite(data)):
        raise ValueError("matrix must be a finite two-dimensional array")
    rows, columns = data.shape
    if columns < 2:
        raise ValueError("至少需要两个候选才能计算 PBO")
    if blocks < 2 or blocks % 2:
        raise ValueError("blocks must be an even number")
    if rows < 4 * blocks:
        raise ValueError(f"收益序列太短（{rows} 期），至少需要 {4 * blocks} 期")
    size = rows // blocks
    trimmed = data[:blocks * size]
    col_mean = trimmed.mean(axis=0)
    parts = (trimmed - col_mean).reshape(blocks, size, columns)
    s1 = parts.sum(axis=1)           # (B, N)
    s2 = (parts * parts).sum(axis=1) # (B, N)
    combs = np.asarray(list(itertools.combinations(range(blocks), blocks // 2)), dtype=np.intp)
    tot_s1 = s1.sum(axis=0)
    tot_s2 = s2.sum(axis=0)
    is_s1 = s1[combs].sum(axis=1)    # (C, N)
    is_s2 = s2[combs].sum(axis=1)
    os_s1 = tot_s1 - is_s1
    os_s2 = tot_s2 - is_s2
    n_half = (blocks // 2) * size

    def _sr(sum1, sum2):
        mean = sum1 / n_half + col_mean
        var = np.maximum(0.0, (sum2 - (sum1 * sum1) / n_half) / (n_half - 1))
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(var > 0.0, mean / np.sqrt(var), 0.0)

    is_sr = _sr(is_s1, is_s2)
    os_sr = _sr(os_s1, os_s2)
    best = np.argmax(is_sr, axis=1)
    chosen_os = os_sr[np.arange(best.size), best]
    ranks = (os_sr < chosen_os[:, None]).sum(axis=1) + 1
    omega = ranks / (columns + 1.0)
    logits = np.log(omega / (1.0 - omega))
    return {"pbo": float((logits <= 0.0).mean()),
            "combinations": int(logits.size), "logits_median": float(np.median(logits))}


def _annual(returns, periods):
    summary = moments(returns)
    values = np.asarray(returns, dtype=float)
    summary["sharpe_annual"] = None if summary["sharpe"] is None else summary["sharpe"] * sqrt(periods)
    summary["return"] = float(np.prod(1 + values) - 1) if values.size else 0.0
    return summary


def entry_risk(dates, returns, horizons=(63, 126, 252)):
    """Start-date sensitivity and underwater recovery risk metrics.

    Measures:
      - Longest consecutive underwater period (trading days below prior peak)
      - Rolling holding-period return distribution across every possible entry day
        (win rate, median, 5th percentile worst-entry return, and absolute minimum).
    """
    values = np.asarray(returns, dtype=float)
    n = values.size
    if len(dates) != n:
        raise ValueError("dates and returns must have the same length")
    if n == 0:
        return {
            "max_underwater_days": 0,
            "current_underwater_days": 0,
            "max_underwater_span": None,
            "recovered": True,
            "max_drawdown": 0.0,
            "horizons": {},
        }

    nav = np.cumprod(1.0 + values)
    peak = 1.0
    peak_idx = -1
    cur_days = 0
    max_days = 0
    max_span = None
    max_recovered = True
    max_dd = 0.0

    for i in range(n):
        v = float(nav[i])
        if v >= peak - 1e-12:
            if cur_days > max_days:
                max_days = cur_days
                start_dt = dates[peak_idx] if peak_idx >= 0 else dates[0]
                max_span = [start_dt, dates[i]]
                max_recovered = True
            peak = v
            peak_idx = i
            cur_days = 0
        else:
            cur_days += 1
            dd = v / peak - 1.0
            if dd < max_dd:
                max_dd = dd
    if cur_days > max_days:
        max_days = cur_days
        start_dt = dates[peak_idx] if peak_idx >= 0 else dates[0]
        max_span = [start_dt, dates[-1]]
        max_recovered = False

    nav_pad = np.concatenate(([1.0], nav))
    horizon_stats = {}
    for h in horizons:
        h = int(h)
        if h <= 0 or n < h:
            continue
        fwd = nav_pad[h:] / nav_pad[:-h] - 1.0
        horizon_stats[str(h)] = {
            "days": h,
            "samples": int(fwd.size),
            "win_rate": float(np.mean(fwd > 0.0)),
            "median": float(np.median(fwd)),
            "p05": float(np.percentile(fwd, 5)),
            "min": float(np.min(fwd)),
        }

    return {
        "max_underwater_days": int(max_days),
        "current_underwater_days": int(cur_days),
        "max_underwater_span": max_span,
        "recovered": bool(max_recovered),
        "max_drawdown": float(max_dd),
        "horizons": horizon_stats,
    }


def stability(dates, returns, periods=252, split=None):
    values = np.asarray(returns, dtype=float)
    if len(dates) != values.size:
        raise ValueError("dates and returns must have the same length")
    years = []
    for year in sorted({d[:4] for d in dates}):
        part = values[[i for i, d in enumerate(dates) if d[:4] == year]]
        sharpe = moments(part)["sharpe"]
        years.append({"year": year, "return": float(np.prod(1 + part) - 1),
                      "sharpe": None if sharpe is None else sharpe * sqrt(periods)})
    rolling_min, rolling_median = None, None
    if values.size >= 252:
        w = 252
        centred = values - values.mean()
        c1 = np.concatenate(([0.0], np.cumsum(centred)))
        c2 = np.concatenate(([0.0], np.cumsum(centred * centred)))
        s1 = c1[w:] - c1[:-w]
        s2 = c2[w:] - c2[:-w]
        mean = s1 / w + values.mean()
        var = np.maximum(0.0, (s2 - (s1 * s1) / w) / (w - 1))
        ok = var > 0.0
        if ok.any():
            sr = mean[ok] / np.sqrt(var[ok]) * sqrt(periods)
            rolling_min = float(sr.min())
            rolling_median = float(np.median(sr))
    after = None
    if split:
        mask = np.asarray([d >= split for d in dates], dtype=bool)
        after = {"split": split, "before": _annual(values[~mask], periods),
                 "after": _annual(values[mask], periods)}
    return {"years": years,
            "positive_years": sum(1 for y in years if y["return"] > 0),
            "worst_year": min(years, key=lambda y: y["return"]) if years else None,
            "rolling_sharpe": {"min": rolling_min, "median": rolling_median},
            "entry_risk": entry_risk(dates, values),
            "split": after}

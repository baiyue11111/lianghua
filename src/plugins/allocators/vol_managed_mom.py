"""波动率管理 + 因子动量倾斜配置器：强且稳的子策略加权，衰减/高波子策略自动降权。"""

from __future__ import annotations

import numpy as np

ID = "vol_managed_mom"
NAME = "波动率管理 + 动量倾斜"
DESCRIPTION = "结合反波动率与滚动夏普动量（严格 t-1 因果）：保留底仓分散，向近期风险收益更优的子策略倾斜。"


def allocate(returns: np.ndarray, *, window: int = 60) -> np.ndarray:
    t, k = returns.shape
    weights = np.full((t, k), 1.0 / k, dtype=float)
    if t <= window or k <= 1:
        return weights
    c1 = np.vstack([np.zeros((1, k)), np.cumsum(returns, axis=0)])
    c2 = np.vstack([np.zeros((1, k)), np.cumsum(returns * returns, axis=0)])
    s1 = c1[window:t] - c1[:t - window]
    s2 = c2[window:t] - c2[:t - window]
    mean = s1 / window
    var = np.maximum(1e-12, (s2 - (s1 * s1) / window) / max(window - 1, 1))
    vol = np.sqrt(var)
    ann_sr = (mean / vol) * np.sqrt(252.0)
    # Smooth positive tilt: floor at 0.25 so no pillar dies completely, cap at 2.5 to avoid concentration
    tilt = np.clip(1.0 + 0.5 * ann_sr, 0.25, 2.5)
    raw = tilt / vol
    raw = np.where(np.isfinite(raw) & (raw > 0), raw, 0.0)
    row_sum = raw.sum(axis=1, keepdims=True)
    valid = (row_sum[:, 0] > 0)
    out = np.full((t - window, k), 1.0 / k, dtype=float)
    out[valid] = raw[valid] / row_sum[valid]
    weights[window:] = out
    return weights

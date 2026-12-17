"""反波动率风险平价配置器：按过去 window 日已实现波动率的倒数动态分配权重。"""

from __future__ import annotations

import numpy as np

ID = "inverse_vol"
NAME = "反波动率风险平价"
DESCRIPTION = "低波动子策略分配更高权重、高波动子策略降权，使各子策略风险贡献均衡（严格 t-1 因果）。"


def allocate(returns: np.ndarray, *, window: int = 60) -> np.ndarray:
    t, k = returns.shape
    weights = np.full((t, k), 1.0 / k, dtype=float)
    if t <= window or k <= 1:
        return weights
    # Vectorized rolling variance via cumsum (strictly trailing: row i uses [i-window, i))
    c1 = np.vstack([np.zeros((1, k)), np.cumsum(returns, axis=0)])
    c2 = np.vstack([np.zeros((1, k)), np.cumsum(returns * returns, axis=0)])
    s1 = c1[window:t] - c1[:t - window]
    s2 = c2[window:t] - c2[:t - window]
    var = np.maximum(1e-12, (s2 - (s1 * s1) / window) / max(window - 1, 1))
    inv_vol = 1.0 / np.sqrt(var)
    inv_vol = np.where(np.isfinite(inv_vol) & (inv_vol > 0), inv_vol, 0.0)
    row_sum = inv_vol.sum(axis=1, keepdims=True)
    valid = (row_sum[:, 0] > 0)
    out = np.full((t - window, k), 1.0 / k, dtype=float)
    out[valid] = inv_vol[valid] / row_sum[valid]
    weights[window:] = out
    return weights

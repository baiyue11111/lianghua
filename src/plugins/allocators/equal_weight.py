"""等权基线配置器：每个子策略恒定分配 1/K 权重。"""

from __future__ import annotations

import numpy as np

ID = "equal_weight"
NAME = "等权（1/K 基线）"
DESCRIPTION = "所有子策略等权分配，作为动态权重配置器的对照基线。"


def allocate(returns: np.ndarray, *, window: int = 60) -> np.ndarray:
    t, k = returns.shape
    return np.full((t, k), 1.0 / k, dtype=float)

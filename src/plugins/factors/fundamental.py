"""PIT 基本面估值与盈利质量原子因子插件（E/P、ROE）。"""

from __future__ import annotations

import numpy as np


def _ep_value(b):
    eps = b.vec("eps")
    c = b.mat("close", 21)[:, -1]
    return np.where(np.isfinite(eps) & (c > 0), eps / np.maximum(c, 1e-6), np.nan)


def _roe_quality(b):
    roe = b.vec("roe")
    return np.where(np.isfinite(roe), roe, np.nan)


FACTORS = (
    {"id": "ep_value", "name": "盈利收益率 E/P", "category": "fundamental", "fields": ("eps", "close"), "compute": _ep_value},
    {"id": "roe_quality", "name": "净资产收益率 ROE", "category": "fundamental", "fields": ("roe",), "compute": _roe_quality},
)

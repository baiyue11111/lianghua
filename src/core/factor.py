"""可插拔原子因子注册表（Factor Registry）：自动发现 src/plugins/factors/ 下的因子插件。

设计原则：
  - 零重复矩阵切片：FactorBatch 惰性缓存共享的量价/财务矩阵，多个因子共享同一份视图。
  - 插拔式扩展：往 src/plugins/factors/ 新增 .py 文件（导出 ID/compute 或 FACTORS 列表）即自动生效。
"""

from __future__ import annotations

import importlib
import pkgutil
from functools import lru_cache
from typing import Callable

import numpy as np

FACTORS_PACKAGE = "plugins.factors"


def rank_centered(values: np.ndarray) -> np.ndarray:
    """Average-tie percentile rank centered to [-0.5, 0.5]; NaNs map to 0.0."""
    out = np.zeros(values.size, dtype=np.float64)
    ok = np.isfinite(values)
    idx = np.flatnonzero(ok)
    n = idx.size
    if n <= 1:
        return out
    sub = values[idx]
    order = np.argsort(sub, kind="quicksort")
    sv = sub[order]
    ranks = np.arange(n, dtype=np.float64)
    tie = sv[1:] == sv[:-1]
    if tie.any():
        edges = np.flatnonzero(np.concatenate(([True], ~tie, [True])))
        starts, ends = edges[:-1], edges[1:]
        for s, e in zip(starts[(ends - starts) > 1].tolist(), ends[(ends - starts) > 1].tolist()):
            ranks[s:e] = 0.5 * (s + e - 1)
    ranked = np.empty(n, dtype=np.float64)
    ranked[order] = ranks / (n - 1.0) - 0.5
    out[idx] = ranked
    return out


class FactorBatch:
    """Lazy-sliced shared view of current cross-section + rolling history for eligible symbols."""

    def __init__(self, src: dict, row_idx, end: int, col: int, idx: np.ndarray, lookback: int):
        self._src = src
        self._row_idx = row_idx
        self._end = end
        self._col = col
        self.idx = idx
        self.lookback = lookback
        self._mat_cache: dict[tuple[str, int], np.ndarray] = {}
        self._vec_cache: dict[str, np.ndarray] = {}

    def mat(self, field: str, win: int) -> np.ndarray:
        key = (field, win)
        cached = self._mat_cache.get(key)
        if cached is not None:
            return cached
        arr = self._src[field]
        s = self._end - win
        full = arr[:, s:self._end] if self._row_idx is None else arr[self._row_idx, s:self._end]
        sub = full[self.idx]
        self._mat_cache[key] = sub
        return sub

    def vec(self, field: str) -> np.ndarray:
        cached = self._vec_cache.get(field)
        if cached is not None:
            return cached
        arr = self._src[field]
        full = arr[:, self._col] if self._row_idx is None else arr[self._row_idx, self._col]
        sub = full[self.idx]
        self._vec_cache[field] = sub
        return sub


@lru_cache(maxsize=1)
def discover_factors() -> dict[str, dict]:
    """Auto-discover all factor plugins under src/plugins/factors/."""
    package = importlib.import_module(FACTORS_PACKAGE)
    registry: dict[str, dict] = {}
    for info in pkgutil.iter_modules(package.__path__):
        if info.ispkg or info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{FACTORS_PACKAGE}.{info.name}")
        items = getattr(mod, "FACTORS", None)
        if isinstance(items, (list, tuple)):
            for item in items:
                if isinstance(item, dict) and item.get("id") and callable(item.get("compute")):
                    fid = str(item["id"])
                    registry[fid] = {
                        "id": fid,
                        "name": str(item.get("name") or fid),
                        "category": str(item.get("category") or info.name),
                        "fields": tuple(item.get("fields") or ()),
                        "compute": item["compute"],
                    }
        elif callable(getattr(mod, "compute", None)):
            fid = str(getattr(mod, "ID", info.name))
            registry[fid] = {
                "id": fid,
                "name": str(getattr(mod, "NAME", fid)),
                "category": str(getattr(mod, "CATEGORY", "custom")),
                "fields": tuple(getattr(mod, "FIELDS", ())),
                "compute": mod.compute,
            }
    return registry


def resolve_factors(spec: str) -> list[dict]:
    """Resolve a preset name or comma-separated factor ID list into ordered factor specs."""
    registry = discover_factors()
    token = (spec or "all").strip()
    if not token or token == "all":
        return [v for _, v in sorted(registry.items()) if v["category"] != "ml_nonlinear"]
    if token == "all_with_ml":
        return [registry[k] for k in sorted(registry.keys())]
    if token == "dedup_12":
        # Core 12 orthogonal factors (drops amplitude_5d [0.91 corr w/ vol_20d] and intraday_5d [0.84 corr w/ ret])
        dropped = {"amplitude_5d", "intraday_5d"}
        return [
            v for k, v in sorted(registry.items())
            if k not in dropped and v["category"] != "ml_nonlinear"
        ]
    if token == "dedup_12_ml":
        dropped = {"amplitude_5d", "intraday_5d"}
        return [v for k, v in sorted(registry.items()) if k not in dropped]
    if token == "price_volume":
        return [
            v for _, v in sorted(registry.items())
            if v["category"] not in ("fundamental", "ml_nonlinear")
        ]
    if token == "fundamental_quality":
        wanted = ("ep_value", "roe_quality", "vol_20d", "log_amount_20d", "ret_60d")
        return [registry[k] for k in wanted if k in registry]
    names = [part.strip() for part in token.split(",") if part.strip()]
    unknown = [name for name in names if name not in registry]
    if unknown:
        raise ValueError(f"unknown factor(s): {', '.join(unknown)}; available: {', '.join(sorted(registry))}")
    return [registry[name] for name in dict.fromkeys(names)]

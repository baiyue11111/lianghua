"""动态组合权重配置引擎（Layer 2）：复用单因子收益矩阵，毫秒级验证多策略动态权重。"""

from __future__ import annotations

import importlib
import pkgutil
from math import sqrt
import numpy as np

ALLOCATORS_PACKAGE = "plugins.allocators"


def discover_allocators() -> list[dict]:
    """Auto-discover all non-private allocator plugins under src/plugins/allocators/."""
    package = importlib.import_module(ALLOCATORS_PACKAGE)
    items = []
    for info in pkgutil.iter_modules(package.__path__):
        if info.ispkg or info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{ALLOCATORS_PACKAGE}.{info.name}")
        fn = getattr(mod, "allocate", None)
        if not callable(fn):
            continue
        items.append({
            "id": str(getattr(mod, "ID", info.name)),
            "name": str(getattr(mod, "NAME", info.name)),
            "description": str(getattr(mod, "DESCRIPTION", "")),
            "allocate": fn,
        })
    items.sort(key=lambda item: item["id"])
    return items


def _rebalance_mask(dates: list[str], freq: str) -> np.ndarray:
    t = len(dates)
    mask = np.zeros(t, dtype=bool)
    if t == 0:
        return mask
    mask[0] = True
    if freq == "daily":
        mask[:] = True
        return mask
    for i in range(1, t):
        prev, cur = dates[i - 1], dates[i]
        if freq == "monthly":
            if cur[:7] != prev[:7]:
                mask[i] = True
        else:  # weekly (default): rebalance every 5 trading days
            if i % 5 == 0:
                mask[i] = True
    return mask


def _metrics(returns: np.ndarray, periods: int = 252) -> dict:
    n = int(returns.size)
    if n < 2:
        return {"observations": n, "total_return": 0.0, "cagr": 0.0,
                "sharpe": None, "max_drawdown": 0.0, "ann_vol": 0.0}
    equity = np.cumprod(1.0 + returns)
    total = float(equity[-1] - 1.0)
    years = n / periods
    cagr = float(equity[-1] ** (1.0 / years) - 1.0) if equity[-1] > 0 and years > 0 else -1.0
    std = float(returns.std(ddof=1))
    sharpe = float(returns.mean() / std * sqrt(periods)) if std > 0 else None
    peaks = np.maximum.accumulate(np.concatenate(([1.0], equity)))[1:]
    max_dd = float(np.min(equity / peaks - 1.0))
    return {
        "observations": n, "total_return": total, "cagr": cagr,
        "sharpe": sharpe, "max_drawdown": max_dd, "ann_vol": std * sqrt(periods),
    }


def simulate_portfolio(dates: list[str], matrix: np.ndarray, allocator_id: str, *,
                       rebalance: str = "weekly", cost_bps: float = 10.0,
                       window: int = 60) -> dict:
    """Strictly causal multi-strategy portfolio simulation with rebalance turnover costs."""
    data = np.asarray(matrix, dtype=float)
    if data.ndim != 2 or data.shape[0] != len(dates):
        raise ValueError("matrix must have shape (len(dates), num_strategies)")
    plugins = {p["id"]: p for p in discover_allocators()}
    if allocator_id not in plugins:
        raise KeyError(f"unknown allocator: {allocator_id}")
    raw_weights = plugins[allocator_id]["allocate"](data, window=window)
    if raw_weights.shape != data.shape:
        raise ValueError("allocator returned weights with mismatched shape")

    # Hold weights constant between rebalance dates; compute one-way turnover cost
    t, k = data.shape
    rebal = _rebalance_mask(dates, rebalance)
    held = np.empty_like(raw_weights)
    turnover = np.zeros(t, dtype=float)
    prev_w = np.zeros(k, dtype=float)
    for i in range(t):
        if rebal[i]:
            w = raw_weights[i]
            turnover[i] = 0.5 * float(np.abs(w - prev_w).sum()) if i > 0 else 0.0
            prev_w = w
        held[i] = prev_w

    port_ret = (held * data).sum(axis=1) - turnover * (cost_bps / 10000.0)
    corr = np.corrcoef(data, rowvar=False) if k > 1 else np.ones((1, 1))
    return {
        "allocator": allocator_id,
        "allocator_name": plugins[allocator_id]["name"],
        "metrics": _metrics(port_ret),
        "avg_annual_turnover": float(turnover.sum() / max(t / 252.0, 1e-6)),
        "latest_weights": [round(float(x), 4) for x in held[-1]] if t else [],
        "mean_weights": [round(float(x), 4) for x in held.mean(axis=0)] if t else [],
        "correlation": np.round(corr, 3).tolist(),
        "returns": port_ret,
    }

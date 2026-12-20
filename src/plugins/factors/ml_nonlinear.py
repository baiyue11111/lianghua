"""机器学习与非线性交互原子因子插件（严格截面因果、零未来函数、纯 NumPy）。

作为原子因子注册进 Factor Registry，与传统量价/财务因子在统一组合引擎（multi_factor）
中同台竞争动态权重，而不是另起炉灶新建独立策略名。
"""

from __future__ import annotations

import numpy as np

from core.factor import FactorBatch, rank_centered


def _kmeans_affinity(batch: FactorBatch) -> np.ndarray:
    """截面 K-means 状态聚类亲和度：衡量个股接近「稳健低波高流动」聚类中心 vs「高波拥挤」中心的净亲和度。"""
    sc = batch.mat("signal_close", 21)
    amt = batch.mat("amount", 21)
    c = batch.mat("close", 5)
    h = batch.mat("high", 5)
    l = batch.mat("low", 5)

    n = sc.shape[0]
    if n < 24:
        return np.zeros(n, dtype=np.float64)

    daily = sc[:, 1:] / np.where(sc[:, :-1] > 0, sc[:, :-1], np.nan) - 1.0
    f_ret20 = rank_centered(sc[:, -1] / np.where(sc[:, 0] > 0, sc[:, 0], np.nan) - 1.0)
    f_vol20 = rank_centered(np.nanstd(daily, axis=1))
    a20 = np.nanmean(amt[:, 1:], axis=1)
    f_liq20 = rank_centered(np.log(np.maximum(a20, 0.0) + 1.0))
    f_amt_r = rank_centered(np.nanmean(amt[:, -5:], axis=1) / (a20 + 1e-8))
    f_clv = rank_centered(np.nanmean((2.0 * c - h - l) / (h - l + 1e-8), axis=1))

    X = np.column_stack([f_ret20, f_vol20, f_liq20, f_amt_r, f_clv])
    X = np.where(np.isfinite(X), X, 0.0)

    # Deterministic 6-centroid K-means initialized by quantiles of vol20 (feature 1)
    k = 6
    order = np.argsort(X[:, 1])
    chunk = max(1, n // k)
    centroids = np.empty((k, X.shape[1]), dtype=np.float64)
    for j in range(k):
        sl = order[j * chunk : (j + 1) * chunk if j < k - 1 else n]
        centroids[j] = X[sl].mean(axis=0)

    x_norm2 = np.sum(X * X, axis=1, keepdims=True)
    for _ in range(8):
        c_norm2 = np.sum(centroids * centroids, axis=1)[None, :]
        d2 = np.maximum(0.0, x_norm2 + c_norm2 - 2.0 * (X @ centroids.T))
        labels = np.argmin(d2, axis=1)
        for j in range(k):
            mask = labels == j
            if mask.any():
                centroids[j] = X[mask].mean(axis=0)

    c_norm2 = np.sum(centroids * centroids, axis=1)[None, :]
    d2 = np.maximum(0.0, x_norm2 + c_norm2 - 2.0 * (X @ centroids.T))
    scale = float(np.median(d2))
    if not np.isfinite(scale) or scale < 1e-4:
        scale = 1.0
    rbf = np.exp(-d2 / (2.0 * scale))

    # Identify calm/uncrowded cluster (low vol20, low amt_ratio) vs hot/crowded cluster (high vol20, high amt_ratio)
    calm_score = -centroids[:, 1] - 0.5 * centroids[:, 3] + 0.3 * centroids[:, 4]
    calm_idx = int(np.argmax(calm_score))
    hot_idx = int(np.argmin(calm_score))
    return rbf[:, calm_idx] - rbf[:, hot_idx]


def _anticrowd_trend(batch: FactorBatch) -> np.ndarray:
    """去拥挤稳健趋势交互因子：低成交额拥挤度（-amt_20/60）与 20 日价格趋势效率的非线性协同。"""
    sc = batch.mat("signal_close", 21)
    amt = batch.mat("amount", 60)

    # 20d trend efficiency: |net log return| / sum(|daily log returns|)
    log_p = np.log(np.maximum(sc, 1e-12))
    dlog = np.diff(log_p, axis=1)
    path = np.nansum(np.abs(dlog), axis=1)
    net = log_p[:, -1] - log_p[:, 0]
    eff_signed = np.where(path > 1e-8, net / path, 0.0)

    # Turnover crowding: 20d mean amount / 60d mean amount (lower = less crowded)
    a20 = np.nanmean(amt[:, -20:], axis=1)
    a60 = np.nanmean(amt, axis=1)
    crowd = a20 / (a60 + 1e-8)

    r_uncrowd = rank_centered(-crowd)
    r_eff = rank_centered(eff_signed)
    # Synergistic score: reward uncrowded stocks with smooth trend quality
    return 0.6 * r_uncrowd + 0.4 * r_eff + 0.5 * (r_uncrowd * np.abs(r_eff))


FACTORS = [
    {
        "id": "ml_kmeans_center",
        "name": "ML·K-means稳健聚类亲和度",
        "category": "ml_nonlinear",
        "fields": ("signal_close", "amount", "close", "high", "low"),
        "compute": _kmeans_affinity,
    },
    {
        "id": "ml_anticrowd_trend",
        "name": "ML·去拥挤稳健趋势交互",
        "category": "ml_nonlinear",
        "fields": ("signal_close", "amount"),
        "compute": _anticrowd_trend,
    },
]

"""量价与流动性类原子因子插件（成交额比、量价相关性、对数成交额）。"""

from __future__ import annotations

import numpy as np


def _amt_ratio_5_20(b):
    a20 = b.mat("amount", 21)[:, -20:]
    a5 = np.nanmean(a20[:, -5:], axis=1)
    a20_mean = np.nanmean(a20, axis=1)
    return np.log(np.maximum(a5, 1.0) / np.maximum(a20_mean, 1.0))


def _vol_price_corr_20d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    a20 = b.mat("amount", 21)[:, -20:]
    r20 = sc[:, -20:] / np.maximum(sc[:, -21:-1], 1e-12) - 1.0
    la = np.log1p(np.maximum(a20, 0.0))
    rc = r20 - np.nanmean(r20, axis=1, keepdims=True)
    lc = la - np.nanmean(la, axis=1, keepdims=True)
    num = np.nansum(rc * lc, axis=1)
    den = np.sqrt(np.nansum(rc * rc, axis=1) * np.nansum(lc * lc, axis=1))
    return np.where(den > 1e-12, num / np.maximum(den, 1e-12), 0.0)


def _log_amount_20d(b):
    a20 = b.mat("amount", 21)[:, -20:]
    return np.log1p(np.maximum(np.nanmean(a20, axis=1), 0.0))


FACTORS = (
    {"id": "amt_ratio_5_20", "name": "5/20日成交额比", "category": "volume", "fields": ("amount",), "compute": _amt_ratio_5_20},
    {"id": "vol_price_corr_20d", "name": "20日量价相关性", "category": "volume", "fields": ("signal_close", "amount"), "compute": _vol_price_corr_20d},
    {"id": "log_amount_20d", "name": "20日对数成交额", "category": "volume", "fields": ("amount",), "compute": _log_amount_20d},
)

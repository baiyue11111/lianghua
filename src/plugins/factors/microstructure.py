"""Alpha158 价格微结构类原子因子插件（CLV、振幅、隔夜/日内收益、波动率、最大涨幅）。"""

from __future__ import annotations

import numpy as np


def _clv(b):
    c = b.mat("close", 21)[:, -1]
    h = b.mat("high", 20)[:, -1]
    l = b.mat("low", 20)[:, -1]
    return (2.0 * c - h - l) / np.maximum(h - l, 1e-6)


def _amplitude_5d(b):
    h = b.mat("high", 20)[:, -5:]
    l = b.mat("low", 20)[:, -5:]
    c = b.mat("close", 21)[:, -5:]
    return np.nanmean((h - l) / np.maximum(c, 1e-6), axis=1)


def _overnight_5d(b):
    o = b.mat("open", 21)[:, -5:]
    prev_c = b.mat("close", 21)[:, -6:-1]
    return np.nanmean(o / np.maximum(prev_c, 1e-6) - 1.0, axis=1)


def _intraday_5d(b):
    c = b.mat("close", 21)[:, -5:]
    o = b.mat("open", 21)[:, -5:]
    return np.nanmean(c / np.maximum(o, 1e-6) - 1.0, axis=1)


def _vol_20d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    r20 = sc[:, -20:] / np.maximum(sc[:, -21:-1], 1e-12) - 1.0
    return np.nanstd(r20, axis=1)


def _max_ret_20d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    r20 = sc[:, -20:] / np.maximum(sc[:, -21:-1], 1e-12) - 1.0
    return np.nanmax(r20, axis=1)


FACTORS = (
    {"id": "clv", "name": "收盘位置 CLV", "category": "microstructure", "fields": ("close", "high", "low"), "compute": _clv},
    {"id": "amplitude_5d", "name": "5日均振幅", "category": "microstructure", "fields": ("high", "low", "close"), "compute": _amplitude_5d},
    {"id": "overnight_5d", "name": "5日隔夜收益", "category": "microstructure", "fields": ("open", "close"), "compute": _overnight_5d},
    {"id": "intraday_5d", "name": "5日日内收益", "category": "microstructure", "fields": ("open", "close"), "compute": _intraday_5d},
    {"id": "vol_20d", "name": "20日波动率", "category": "microstructure", "fields": ("signal_close",), "compute": _vol_20d},
    {"id": "max_ret_20d", "name": "20日最大单日涨幅", "category": "microstructure", "fields": ("signal_close",), "compute": _max_ret_20d},
)

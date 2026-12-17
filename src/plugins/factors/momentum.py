"""动量与反转类原子因子插件（5/20/60日收益）。"""

from __future__ import annotations

import numpy as np


def _ret_5d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    return sc[:, -1] / sc[:, -6] - 1.0


def _ret_20d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    return sc[:, -1] / sc[:, -21] - 1.0


def _ret_60d(b):
    sc = b.mat("signal_close", b.lookback + 1)
    return sc[:, -1] / sc[:, 0] - 1.0


FACTORS = (
    {"id": "ret_5d", "name": "5日短期反转/动量", "category": "momentum", "fields": ("signal_close",), "compute": _ret_5d},
    {"id": "ret_20d", "name": "20日中期动量", "category": "momentum", "fields": ("signal_close",), "compute": _ret_20d},
    {"id": "ret_60d", "name": "60日趋势动量", "category": "momentum", "fields": ("signal_close",), "compute": _ret_60d},
)

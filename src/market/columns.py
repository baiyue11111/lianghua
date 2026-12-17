"""Read-only market views. Each session shares the underlying price matrices."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
import math
from typing import Callable

import numpy as np

from protocol import Bar, HistoryBar


def forward_fill(values, valid):
    """Last valid observation at or before each session, NaN before the first."""
    indices = np.where(valid, np.arange(valid.shape[1], dtype=np.int32), -1)
    np.maximum.accumulate(indices, axis=1, out=indices)
    result = np.take_along_axis(values, indices, axis=1)
    result[indices < 0] = np.nan
    return result


def previous(values, valid):
    out = np.full(valid.shape, np.nan)
    out[:, 1:] = forward_fill(values[:, :-1], valid[:, :-1])
    return out


class _Cell(Mapping):
    """Read-only per-(symbol, day) mapping backed directly by columnar matrices."""

    __slots__ = ("_sources", "_field_names", "_row", "_col")
    _readonly_view = True

    def __init__(self, sources, field_names, row, col):
        self._sources = sources
        self._field_names = field_names
        self._row = row
        self._col = col

    def __getitem__(self, name):
        arr = self._sources.get(name)
        if arr is None:
            raise KeyError(name)
        val = float(arr[self._row, self._col])
        return val if math.isfinite(val) else None

    def __contains__(self, name):
        return name in self._sources

    def __iter__(self):
        return iter(self._field_names)

    def __len__(self):
        return len(self._field_names)


class _Window(Sequence):
    """Lazy HistoryBar sequence slicing directly into columnar NumPy matrices."""

    __slots__ = ("_sources", "_field_names", "_timestamps", "_row", "_start", "_end")

    def __init__(self, sources, field_names, timestamps, row, start, end):
        self._sources = sources
        self._field_names = field_names
        self._timestamps = timestamps
        self._row = row
        self._start = start
        self._end = end

    def __len__(self):
        return self._end - self._start

    def __bool__(self):
        return self._end > self._start

    def __getitem__(self, index):
        n = self._end - self._start
        if isinstance(index, slice):
            s, e, step = index.indices(n)
            if step == 1:
                return _Window(
                    self._sources, self._field_names, self._timestamps,
                    self._row, self._start + s, self._start + max(s, e),
                )
            return tuple(self[i] for i in range(s, e, step))
        if index < 0:
            index += n
        if index < 0 or index >= n:
            raise IndexError("history index out of range")
        col = self._start + index
        return HistoryBar(self._timestamps[col], _Cell(self._sources, self._field_names, self._row, col))

    def __iter__(self):
        sources, names, timestamps, row = self._sources, self._field_names, self._timestamps, self._row
        for col in range(self._start, self._end):
            yield HistoryBar(timestamps[col], _Cell(sources, names, row, col))

    def __eq__(self, other):
        if isinstance(other, _Window):
            if (self._sources is other._sources and self._field_names == other._field_names
                    and self._timestamps is other._timestamps and self._row == other._row
                    and self._start == other._start and self._end == other._end):
                return True
            return len(self) == len(other) and all(a == b for a, b in zip(self, other))
        if isinstance(other, tuple):
            return len(self) == len(other) and all(a == b for a, b in zip(self, other))
        return NotImplemented


@dataclass(slots=True, eq=False)
class _Panel(Mapping):
    _symbols: tuple
    _sym_index: dict
    _row_indices: np.ndarray | None
    _sources: dict
    _field_names: tuple
    _readonly_view = _columnar = True

    def __contains__(self, symbol):
        return symbol in self._sym_index

    def __iter__(self):
        return iter(self._symbols)

    def __len__(self):
        return len(self._symbols)

    def subset(self, symbols):
        if symbols == self._symbols:
            return self
        index = {symbol: self._sym_index[symbol] for symbol in symbols}
        rows = np.fromiter(index.values(), dtype=np.intp, count=len(symbols))
        return replace(self, _symbols=symbols, _sym_index=index, _row_indices=rows)


@dataclass(slots=True, eq=False)
class Fields(_Panel):
    _col: int

    def __getitem__(self, symbol):
        return _Cell(self._sources, self._field_names, self._sym_index[symbol], self._col)


@dataclass(slots=True, eq=False)
class History(_Panel):
    _timestamps: tuple
    _start: int
    _end: int

    def __getitem__(self, symbol):
        return _Window(self._sources, self._field_names, self._timestamps,
                       self._sym_index[symbol], self._start, self._end)


@dataclass(slots=True, eq=False)
class _Masked(Mapping):
    symbols: tuple
    index: dict
    mask: np.ndarray
    _readonly_view = True

    def __contains__(self, symbol):
        idx = self.index.get(symbol)
        return idx is not None and bool(self.mask[idx])

    def __iter__(self):
        return (self.symbols[idx] for idx in np.flatnonzero(self.mask))

    def __len__(self):
        return int(np.count_nonzero(self.mask))

    def __bool__(self):
        return bool(self.mask.any())

    def row(self, symbol):
        idx = self.index[symbol]
        if not self.mask[idx]:
            raise KeyError(symbol)
        return idx


@dataclass(slots=True, eq=False)
class Bars(_Masked):
    day: date
    columns: tuple

    def __getitem__(self, symbol):
        idx = self.row(symbol)
        o, h, l, c, v, a = self.columns
        return Bar(symbol, self.day, float(o[idx]), float(h[idx]), float(l[idx]),
                   float(c[idx]), float(v[idx]), float(a[idx]))


@dataclass(slots=True, eq=False)
class Column(_Masked):
    data: np.ndarray
    convert: Callable

    def __getitem__(self, symbol):
        return self.convert(float(self.data[self.row(symbol)]))

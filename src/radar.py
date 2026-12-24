"""Independent monitoring of standard timestamped observations."""
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from statistics import median
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from protocol import DataError, SQLQuery
from collect.intraday import compute_waveform_regimes, score_national_team
from collect.macro import (
    MacroRadar,
    _FAIL_TTL,
    _LAG_TTL,
    _SHANGHAI,
    fetch_sina_intraday_5m,
    ny_expected_window as _ny_vix_window,
    parse_series_csv as _parse_vix_csv,
    sse_etf_share_delta,
)

_SCAN_KEYS = ('source', 'catalogue', 'name_field', 'calendar', 'timezone',
              'window_days', 'min_samples', 'threshold', 'tolerance_seconds')
_qi = lambda n: '"' + n.replace('"', '""') + '"'
_iso = lambda v: v.isoformat() if hasattr(v, 'isoformat') else (str(v) if v is not None else None)


def _num(v, msg, *, gt=None, ge=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) or (gt is not None and v <= gt) or (ge is not None and v < ge):
        raise ValueError(msg)


def turnover(rows, now, *, sessions, timezone_name, window_days=20, min_samples=5, threshold=3, tolerance_seconds=300):
    """Compare cumulative turnover with earlier sessions at the same time."""
    zone, sset, obs = ZoneInfo(timezone_name), set(sessions), []
    for row in rows:
        at = datetime.fromisoformat(row['data_at'])
        if at.tzinfo is None or at > now:
            raise ValueError('quote timestamp must include timezone and not be in the future')
        for f in ('amount', 'volume', 'price'):
            v = row.get(f)
            if v is not None and (isinstance(v, bool) or not isfinite(v) or v < 0):
                raise ValueError('quote values must be finite and non-negative')
        stamp = at.astimezone(zone)
        if stamp.date().isoformat() in sset:
            obs.append((stamp, row))
    res = dict(at=None, price=None, volume=None, amount=None, baseline=None, ratio=None, samples=0, status='unavailable')
    if not obs:
        return res
    at, latest = max(obs, key=lambda item: item[0])
    res.update(at=latest['data_at'], **{k: latest.get(k) for k in ('price', 'volume', 'amount')})
    if latest.get('amount') is None:
        return res
    eligible = set(sorted({d for d in sset if d < at.date().isoformat()})[-window_days:])
    prior = {s.date().isoformat(): r['amount'] for s, r in sorted(obs, key=lambda x: x[0])
             if s.date().isoformat() in eligible and r.get('amount') is not None
             and 0 <= (datetime.combine(s.date(), at.timetz()) - s).total_seconds() <= tolerance_seconds}
    vals = [prior[d] for d in sorted(prior, reverse=True)]
    base = median(vals) if vals else None
    res.update(samples=len(vals), baseline=base, status='insufficient')
    if len(vals) >= min_samples and base is not None and base > 0:
        ratio = latest['amount'] / base
        res.update(ratio=ratio, status='surge' if ratio >= threshold else 'normal')
    if (now - at).total_seconds() > tolerance_seconds:
        res['status'] = 'stale'
    return res


class Radar:
    """Read data and return indicators through its own module port."""

    def __init__(self, data, *, max_workers=8):
        self.data = data
        self.macro = MacroRadar(data)
        self._last_scan = self._flow_cache = self._vix_cache = None
        self._intraday_cache, self._wm_cache = {}, {}
        self._intraday_locks, self._intraday_lock_guard = {}, Lock()
        self._etf_names = None
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='radar')

    def close(self):
        if (pool := getattr(self, '_pool', None)) is not None:
            pool.shutdown(wait=False)

    def batch(self, requests):
        """Run multiple independent radar operations concurrently."""
        items = list(requests)
        if len(items) <= 1:
            return [self.handle(op, payload) for op, payload in items]
        if (pool := getattr(self, '_pool', None)) is None:
            with ThreadPoolExecutor(max_workers=min(8, len(items))) as local:
                return list(local.map(lambda item: self.handle(*item), items))
        return [f.result() for f in [pool.submit(self.handle, op, payload) for op, payload in items]]

    def _vix(self, *, force=False):
        """VIX regime via shared MacroRadar (Cboe primary + FRED fallback, bitemporal cache)."""
        now_utc = datetime.now(timezone.utc)
        now_ts = now_utc.timestamp()
        expected_as_of, next_settle = _ny_vix_window(now_utc)
        cached = getattr(self, '_vix_cache', None)
        if not force and cached is not None and isinstance(cached[0], (int, float)) and now_ts < cached[0]:
            return cached[1]
        m = self.macro.vix_metric(now_utc=now_utc)
        checked_at = now_utc.astimezone(_SHANGHAI).isoformat(timespec='seconds')
        result = dict(state=m['state'], as_of=m['as_of'], watermark=m['as_of'], expected_as_of=expected_as_of,
                      source=m['source'], lagging=m['lagging'], checked_at=checked_at, level=m['level'],
                      pct=m['pct'], change=m['change'], regime=m['regime'], days=m['days'], available=m['available'])
        expires = (now_ts + _FAIL_TTL) if not m['available'] else (now_ts + _LAG_TTL if m['lagging'] else next_settle)
        self._vix_cache = (expires, result)
        return result

    def _ref(self, source_id, role='records'):
        source = next((s for s in self.data.registry()['sources'] if s['id'] == source_id), None)
        if source is None:
            return None
        try:
            ref = self.data.source(source.get('storage_id', source['id']), role)
        except DataError as error:
            if error.code == 'missing':
                return None
            raise
        if not ref.startswith('lake:'):
            raise ValueError('radar requires standard tables')
        return _qi(ref[5:])

    def _wm(self, table, col):
        t = self.data.scan(SQLQuery(f'SELECT max({col}) AS wm, count(*) AS n FROM {table}', ())).table
        return (_iso(t.column('wm')[0].as_py()), int(t.column('n')[0].as_py())) if t.num_rows else (None, 0)

    def _daily_ctx(self, kind, *, min_ratio, min_amount, min_breadth):
        rule = next((r for r in self.data.registry().get('radars', []) if r.get('id') == 'national_team'), {})
        mr, ma, mb = (rule.get(k, d) if v is None else v for k, d, v in (
            ('min_ratio', 3, min_ratio), ('min_amount', 1e8, min_amount), ('min_breadth', 1, min_breadth)))
        _num(mr, f'radar {kind} ratio must be greater than 1', gt=1)
        _num(ma, f'radar {kind} amount floor must be non-negative', ge=0)
        if type(mb) is not int or mb < 1:
            raise ValueError(f'radar {kind} breadth must be a positive integer')
        wl = rule.get('codes')
        if wl is not None and (not isinstance(wl, list) or not wl or not all(isinstance(c, str) and c for c in wl)):
            raise ValueError('national team radar watchlist must be non-empty code list')
        return self._ref('etf_daily', 'bars'), self._ref('etf_catalogue'), list(wl or ()), mr, ma, mb

    def _table_cols(self, quoted_table):
        raw = quoted_table[1:-1].replace('""', '"') if quoted_table.startswith('"') else quoted_table
        try:
            return set(self.data.definition(raw).columns)
        except Exception:
            return set()

    def _fund_names(self):
        names = getattr(self, '_etf_names', None)
        if names is not None:
            return names
        if getattr(self, 'data', None) is None:
            return {}
        try:
            cat_tbl = self._ref('etf_catalogue')
            if cat_tbl is None:
                return {}
            cols = self._table_cols(cat_tbl)
            nf = 'code_name' if 'code_name' in cols else ('name' if 'name' in cols else None)
            if nf is None:
                return {}
            rows = self.data.scan(SQLQuery(f'SELECT code, {_qi(nf)} AS name FROM {cat_tbl}', ())).table.to_pylist()
            names = {r['code']: r['name'] for r in rows if r.get('code') and r.get('name')}
            self._etf_names = names
            return names
        except Exception:
            return {}

    def _query_daily(self, bar_tbl, cat_tbl, codes, mr, ma, *, trim_days=None, day='', extra_sql='', extra_params=()):
        cc = f" AND code IN ({','.join('?' for _ in codes)})" if codes else ''
        cols = self._table_cols(bar_tbl)
        ohlcv = ', '.join(
            f'cast({c} AS DOUBLE) AS {c}' if c in cols else f'CAST(NULL AS DOUBLE) AS {c}'
            for c in ('open', 'high', 'low', 'close', 'volume')
        )
        trim = (', recent AS (SELECT DISTINCT d FROM bars ORDER BY d DESC LIMIT ?)'
                ', cutoff AS (SELECT DISTINCT d FROM bars ORDER BY d DESC LIMIT ?)'
                ', trimmed AS (SELECT b.* FROM bars b WHERE b.d >= (SELECT min(d) FROM cutoff))') if trim_days is not None else ''
        hist = ', list(amount) OVER (PARTITION BY code ORDER BY d ROWS BETWEEN 250 PRECEDING AND 1 PRECEDING) AS history' if trim_days is not None else ''
        pct = ("CASE WHEN s.history IS NULL OR list_count(s.history)=0 THEN NULL"
               " ELSE list_count(list_filter(s.history, x -> x <= s.amount))*1.0/list_count(s.history) END AS year_pct,") if trim_days is not None else ''
        sql = (f"WITH bars AS (SELECT code, cast(date AS DATE) AS d, amount, {ohlcv} FROM {bar_tbl} WHERE amount IS NOT NULL{cc}),"
               f" wm AS (SELECT max(d) AS watermark FROM bars){trim},"
               f" scored AS (SELECT code, d, amount, open, high, low, close, volume,"
               f" lag(close) OVER (PARTITION BY code ORDER BY d) AS prev_close,"
               f" lag(close, 20) OVER (PARTITION BY code ORDER BY d) AS close_20d,"
               f" median(amount) OVER w AS baseline, count(amount) OVER w AS samples{hist}"
               f" FROM {'trimmed' if trim_days is not None else 'bars'}"
               f" WINDOW w AS (PARTITION BY code ORDER BY d ROWS BETWEEN 21 PRECEDING AND 2 PRECEDING)),"
               f" flagged AS (SELECT s.code, c.code_name, s.d, s.amount, s.baseline, s.samples, s.amount/s.baseline AS ratio,"
               f" s.open, s.high, s.low, s.close, s.prev_close, s.close_20d, s.volume, {pct}"
               f" CASE WHEN s.amount >= ? AND s.amount >= s.baseline * ? THEN 1 ELSE 0 END AS active"
               f" FROM scored s{' JOIN recent r ON r.d = s.d' if trim_days is not None else ''} LEFT JOIN {cat_tbl} c ON c.code = s.code"
               f" WHERE s.samples >= 5 AND s.baseline > 0{' AND s.d = cast(? AS DATE)' if day else ''}),"
               f" by_day AS (SELECT d, count(*) AS scored, sum(active) AS active_count,"
               f" sum(CASE WHEN active=1 THEN amount ELSE 0 END) AS total_amount,"
               f" sum(amount) AS total_all_amount, sum(baseline) AS baseline_all_amount"
               f" FROM flagged GROUP BY d) {extra_sql}")
        params = (*codes, *((trim_days, trim_days + 251) if trim_days is not None else ()), ma, mr, *([day] if day else ()), *extra_params)
        return self.data.scan(SQLQuery(sql, params)).table.to_pylist()

    def _flow(self, *, day='', q='', limit=100, min_ratio=None, min_amount=None, min_breadth=None):
        """Daily broad-based ETF buying, detected by cross-sectional breadth."""
        if type(limit) is not int or not 1 <= limit <= 500 or not isinstance(day, str) or not isinstance(q, str):
            raise ValueError('radar flow parameters are invalid')
        bar_tbl, cat_tbl, codes, mr, ma, mb = self._daily_ctx('flow', min_ratio=min_ratio, min_amount=min_amount, min_breadth=min_breadth)
        empty = dict(as_of=None, watermark=None, state='unavailable', items=[], available=False, limit=limit, min_ratio=mr, min_amount=ma, min_breadth=mb)
        if bar_tbl is None or cat_tbl is None:
            return empty
        cache, ck = getattr(self, '_wm_cache', {}), ('flow', self._wm(bar_tbl, 'date'), tuple(codes), day, q, limit, mr, ma, mb)
        if ck in cache:
            return cache[ck]
        nc, needle = (' AND (f.code ILIKE ? OR f.code_name ILIKE ?)', ['%' + q.strip().casefold() + '%'] * 2) if q else ('', [])
        tail = (f"SELECT wm.watermark, h.* FROM wm LEFT JOIN (SELECT f.code, f.code_name, f.d, f.amount, f.baseline,"
                f" f.samples, f.ratio, b.active_count FROM flagged f JOIN by_day b ON f.d = b.d"
                f" WHERE f.active = 1 AND b.active_count >= ?{nc} ORDER BY f.d DESC, f.amount DESC LIMIT ?) h ON TRUE")
        rows = self._query_daily(bar_tbl, cat_tbl, codes, mr, ma, day=day, extra_sql=tail, extra_params=(mb, *needle, limit))
        wm = _iso(rows[0]['watermark']) if rows else None
        items = [{'date': _iso(r['d']), 'code': r['code'], 'name': r['code_name'] or r['code'], 'amount': float(r['amount']),
                  'baseline': float(r['baseline']), 'ratio': float(r['ratio']), 'samples': int(r['samples']),
                  'active_count': int(r['active_count'])} for r in rows if r['code'] is not None]
        res = {**empty, 'as_of': items[0]['date'] if items else None, 'watermark': wm, 'items': items,
               'available': True, 'state': 'unavailable' if wm is None else ('signal' if items else 'clear')}
        if wm is not None and not day and not q:
            try:
                latest_daily = self._daily(days=5, min_ratio=mr, min_amount=ma, min_breadth=mb)
                if latest_daily.get('days'):
                    res['judgment'] = latest_daily['days'][0].get('judgment')
            except Exception:
                pass
        cache[ck] = res
        return res

    def _flow_summary(self):
        now = monotonic()
        if self._flow_cache is not None and now - self._flow_cache[0] < 60:
            return self._flow_cache[1]
        try:
            flow = self._flow(limit=50)
            items = flow['items']
            day, top = (items[0]['date'], items[0]) if items else (None, None)
            summary = dict(error=None, day=day, watermark=flow['watermark'], state=flow['state'],
                           count=sum(i['date'] == day for i in items) if day else 0,
                           amount=sum(i['amount'] for i in items if i['date'] == day) if day else 0,
                           top=None if top is None else {k: top[k] for k in ('code', 'name', 'ratio')})
        except Exception as error:
            summary = dict(error=str(error)[:200], day=None, watermark=None, state='unavailable', count=0, amount=0, top=None)
        self._flow_cache = (now, summary)
        return summary

    def _intraday(self, *, day='', codes=None):
        """Scan one session's 5-minute bars for a concentrated buying burst."""
        from collect.intraday import WATCHLIST, analyse
        from collect.methods import BaostockDaily

        if not isinstance(day, str):
            raise ValueError('radar intraday day must be a date string')
        now_cn = datetime.now(_SHANGHAI)
        if not day:
            d = now_cn.date()
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            day = d.isoformat()
        try:
            target_date = date.fromisoformat(day)
        except ValueError as error:
            raise ValueError('radar intraday day must be ISO YYYY-MM-DD') from error
        basket = list(WATCHLIST)
        codes = basket if codes is None else list(codes) if isinstance(codes, list) and codes and all(c in basket for c in codes) else None
        if codes is None:
            raise ValueError('radar intraday codes must be a subset of the watchlist')
        cache, key, now_m = getattr(self, '_intraday_cache', {}), (day, tuple(codes)), monotonic()
        if key in cache:
            expires, verdict = cache[key] if isinstance(cache[key], tuple) else (None, cache[key])
            if expires is None or now_m < expires:
                return verdict
        guard = getattr(self, '_intraday_lock_guard', None)
        locks = getattr(self, '_intraday_locks', None)
        if guard is not None and locks is not None:
            with guard:
                slot_lock = locks.setdefault(key, Lock())
        else:
            slot_lock = None

        def _compute():
            if key in cache:
                exp_v, cached_v = cache[key] if isinstance(cache[key], tuple) else (None, cache[key])
                if exp_v is None or monotonic() < exp_v:
                    return cached_v

            # Always prepare daily waveform + official SSE shares so verdicts survive any 5m provider outage.
            daily_day = None
            share_info = None
            mb = 5
            if getattr(self, 'data', None) is not None:
                try:
                    daily_res = self._daily(days=60)
                    mb = int(daily_res.get('min_breadth') or 5)
                    d_list = daily_res.get('days', ())
                    idx_d = next((i for i, d in enumerate(d_list) if d['date'] == day), None)
                    if idx_d is not None:
                        daily_day = d_list[idx_d]
                        prev_d = d_list[idx_d + 1]['date'] if idx_d + 1 < len(d_list) else None
                        prev5_d = d_list[idx_d + 5]['date'] if idx_d + 5 < len(d_list) else None
                        prices = {f['code']: f['close'] for f in daily_day.get('funds', ()) if f.get('close')}
                        if any(c.startswith('sh.51') or c.startswith('sh.588') for c in codes):
                            share_info = sse_etf_share_delta(day, prev_d, prev5_d, prices=prices)
                except Exception:
                    daily_day = None

            # Primary: Sina concurrent 5m (~350ms for 12 ETFs x 22 days, zero login/blacklist);
            # Fallback: BaoStock for older history or unit-test synthetic watchlists.
            records = fetch_sina_intraday_5m(codes, day)
            if records is None:
                try:
                    pkt = BaostockDaily({'params': {'interval': 0.001, 'retries': 1, 'workers': 1}}).collect({
                        'codes': codes, 'start': day, 'end': day, 'frequency': '5', 'adjustflag': '3',
                        'fields': ['date', 'time', 'code', 'open', 'high', 'low', 'close', 'volume', 'amount']})
                    records = pkt['records']
                except Exception as error:
                    fallback = dict(date=day, signal=False, as_of=None, watermark=day, state='unavailable', items=[],
                                    available=True, burst_count=0, scored_count=0, min_breadth=5,
                                    error=str(error)[:160])
                    if share_info is not None:
                        fallback['shares'] = share_info
                    fallback['judgment'] = score_national_team(daily=daily_day, intraday=None, shares=share_info, min_breadth=mb)
                    return fallback
            by_code = {}
            for row in records:
                if row.get('amount') is not None:
                    by_code.setdefault(row['code'], []).append(row)
            names = self._fund_names()

            def _opt_f(val):
                if val is None or val == '':
                    return None
                try:
                    f = float(val)
                    return f if isfinite(f) else None
                except (TypeError, ValueError):
                    return None

            def _build_entry(code, rows, analysis):
                s_pos = analysis['residual_window_start'] or 0
                signs = analysis['bar_signs']
                vwaps = analysis['vwap']
                return dict(
                    date=day, code=code, name=names.get(code, code),
                    at=rows[s_pos]['time'],
                    amount=analysis['total_amount'],
                    ratio=1 + analysis['residual_window_share'],
                    baseline=None, samples=len(rows),
                    residual_share=analysis['residual_window_share'],
                    status='surge' if analysis['burst'] else 'normal',
                    window=[s_pos, s_pos + analysis['window_buckets']],
                    afternoon_burst=analysis['afternoon_burst'],
                    window_return=analysis['window_return'],
                    day_return=analysis['day_return'],
                    series=[{
                        'at': x['time'],
                        'amount': float(x['amount']),
                        'open': _opt_f(x.get('open')),
                        'close': _opt_f(x.get('close')),
                        'vwap': vwaps[i],
                        'sign': signs[i],
                    } for i, x in enumerate(rows)],
                )

            items = []
            candidates = []
            for code in codes:
                raw_rows = by_code.get(code, [])
                if len(raw_rows) < 40:
                    continue
                ordered = sorted(raw_rows, key=lambda x: x['time'])
                amounts = [float(x['amount']) for x in ordered]
                opens = [_opt_f(x.get('open')) for x in ordered]
                highs = [_opt_f(x.get('high')) for x in ordered]
                lows = [_opt_f(x.get('low')) for x in ordered]
                closes = [_opt_f(x.get('close')) for x in ordered]
                volumes = [_opt_f(x.get('volume')) for x in ordered]
                r = analyse(amounts, opens=opens, highs=highs, lows=lows, closes=closes, volumes=volumes)
                candidates.append((code, ordered, r))
                if r['burst']:
                    items.append(_build_entry(code, ordered, r))
            items.sort(key=lambda x: x['residual_share'], reverse=True)
            scored = len(candidates)
            preview = None
            if not items and candidates:
                lead = next((c for c in candidates if c[0] == 'sh.510300'), None) or max(candidates, key=lambda c: c[2]['total_amount'])
                preview = _build_entry(*lead)

            verdict = dict(date=day, signal=len(items) >= 5, as_of=day if items else None, watermark=day,
                           state='signal' if len(items) >= 5 else ('clear' if scored else 'unavailable'),
                           items=items, available=True, burst_count=len(items), scored_count=scored, min_breadth=5)
            if preview is not None:
                verdict['preview'] = preview
            if share_info is not None:
                verdict['shares'] = share_info
            verdict['judgment'] = score_national_team(daily=daily_day, intraday=verdict, shares=share_info, min_breadth=mb)
            if len(cache) >= 120:
                cache.pop(next(iter(cache)), None)
            cache[key] = (None if (scored > 0 and (target_date < now_cn.date() or now_cn.time() >= time(15, 5))) else monotonic() + _FAIL_TTL, verdict)
            return verdict

        if slot_lock is not None:
            with slot_lock:
                return _compute()
        return _compute()

    def _daily(self, *, days=40, min_ratio=None, min_amount=None, min_breadth=None):
        """One verdict per day: did a basket surge, why, and where it ranked."""
        if type(days) is not int or not 1 <= days <= 120:
            raise ValueError('radar daily days must be between 1 and 120')
        bar_tbl, cat_tbl, codes, mr, ma, mb = self._daily_ctx('daily', min_ratio=min_ratio, min_amount=min_amount, min_breadth=min_breadth)
        empty = dict(state='unavailable', watermark=None, as_of=None, days=[], available=False, min_breadth=mb)
        if bar_tbl is None or cat_tbl is None:
            return empty
        cache, ck = getattr(self, '_wm_cache', {}), ('daily', self._wm(bar_tbl, 'date'), tuple(codes), days, mr, ma, mb)
        if ck in cache:
            return cache[ck]
        # Pull extra 65 sessions internally so CFAR guard-band plateau detection has a clean pre-regime baseline.
        fetch_days = min(days + 65, 220)
        tail = ("SELECT wm.watermark, f.code, f.code_name, f.d, f.amount, f.baseline, f.ratio, f.year_pct,"
                " f.open, f.high, f.low, f.close, f.prev_close, f.close_20d, f.volume,"
                " f.active, b.scored, b.active_count, b.total_amount, b.total_all_amount, b.baseline_all_amount"
                " FROM wm LEFT JOIN (flagged f JOIN by_day b ON f.d = b.d) ON TRUE"
                " ORDER BY f.d DESC, f.active DESC, f.amount DESC")
        rows = self._query_daily(bar_tbl, cat_tbl, codes, mr, ma, trim_days=fetch_days, extra_sql=tail)
        wm = _iso(rows[0]['watermark']) if rows else None
        if wm is None:
            return empty
        grouped = {}
        for r in rows:
            if r['code'] is None:
                continue
            day = _iso(r['d'])
            e = grouped.setdefault(day, dict(
                date=day, verdict='signal' if int(r['active_count']) >= mb else 'clear', reason='',
                funds=[], active_count=int(r['active_count']), scored=int(r['scored']),
                total_amount=float(r['total_amount']),
                total_all_amount=float(r['total_all_amount'] or 0.0),
                baseline_all_amount=float(r['baseline_all_amount'] or 0.0),
            ))
            o, c, pc, c20 = (r.get(k) for k in ('open', 'close', 'prev_close', 'close_20d'))
            ret = ((float(c) - float(pc)) / float(pc)) if (c is not None and pc is not None and float(pc) > 0) else None
            intr = ((float(c) - float(o)) / float(o)) if (c is not None and o is not None and float(o) > 0) else None
            ret20 = ((float(c) - float(c20)) / float(c20)) if (c is not None and c20 is not None and float(c20) > 0) else None
            f_sign = 1 if (ret if ret is not None else (intr if intr is not None else 0.0)) >= 0 else -1
            e['funds'].append(dict(
                code=r['code'], name=r['code_name'] or r['code'],
                amount=float(r['amount']), baseline=float(r['baseline']),
                ratio=float(r['ratio']), year_pct=float(r['year_pct']) if r['year_pct'] is not None else None,
                active=bool(r['active']),
                close=float(c) if c is not None else None,
                return_pct=round(ret, 5) if ret is not None else None,
                intraday_return=round(intr, 5) if intr is not None else None,
                ret_20d=round(ret20, 5) if ret20 is not None else None,
                sign=f_sign,
            ))
        # Compute chronological CFAR waveform regimes (impulse spike vs rectangular TWAP plateau).
        asc_days = sorted(grouped)
        waveforms = compute_waveform_regimes([grouped[d]['total_all_amount'] for d in asc_days])
        wf_by_day = dict(zip(asc_days, waveforms))

        timeline = []
        for day in sorted(grouped, reverse=True)[:days]:
            e = grouped[day]
            active = [f for f in e['funds'] if f['active']]
            top = max(active, key=lambda f: f['ratio']) if active else (max(e['funds'], key=lambda f: f['amount']) if e['funds'] else None)
            w_num = w_den = 0.0
            for f in e['funds']:
                r_val = f['return_pct'] if f['return_pct'] is not None else f['intraday_return']
                if r_val is not None:
                    w_num += f['amount'] * r_val
                    w_den += f['amount']
            basket_ret = (w_num / w_den) if w_den > 0 else None
            e['basket_return'] = round(basket_ret, 5) if basket_ret is not None else None
            e['basket_ratio'] = round(e['total_all_amount'] / e['baseline_all_amount'], 3) if e['baseline_all_amount'] > 0 else None
            e['sign'] = 1 if (basket_ret is None or basket_ret >= 0) else -1
            e['waveform_info'] = wf_by_day[day]
            e['waveform'] = wf_by_day[day]['waveform']
            e['guard_baseline'] = wf_by_day[day]['guard_baseline']
            e['judgment'] = score_national_team(daily=e, min_breadth=mb)
            if e['verdict'] == 'signal':
                detail = (f"最高 {top['name']} {top['ratio']:.1f}×" if top else '') + (f"，位于近一年 {top['year_pct']:.0%} 分位" if top and top['year_pct'] is not None else '')
                e['reason'] = f"{e['active_count']}/{e['scored']} 只核心宽基同步放量，合计 {e['total_amount'] / 1e8:.1f} 亿；{detail} · {e['judgment']['verdict_label']}。"
            else:
                e['reason'] = f"{e['active_count']}/{e['scored']} 只达到放量阈值，未达 {mb} 只同步门槛 · {e['judgment']['verdict_label']}。"
            timeline.append(e)
        signals = [e['date'] for e in timeline if e['verdict'] == 'signal']
        res = dict(state='signal' if signals else 'clear', watermark=wm, as_of=max(signals) if signals else None, days=timeline, available=True, min_breadth=mb)
        cache[ck] = res
        return res

    def handle(self, operation, value):
        specs = {
            'radar.daily': ({'days', 'min_ratio', 'min_amount', 'min_breadth'},
                            lambda v: self._daily(days=v.get('days', 40), min_ratio=v.get('min_ratio'), min_amount=v.get('min_amount'), min_breadth=v.get('min_breadth'))),
            'radar.intraday': ({'day', 'codes'}, lambda v: self._intraday(day=v.get('day', ''), codes=v.get('codes'))),
            'radar.flow': ({'day', 'q', 'limit', 'min_ratio', 'min_amount', 'min_breadth'},
                           lambda v: self._flow(day=v.get('day', ''), q=v.get('q', ''), limit=v.get('limit', 100),
                                                min_ratio=v.get('min_ratio'), min_amount=v.get('min_amount'), min_breadth=v.get('min_breadth'))),
        }
        if operation == 'radar.vix':
            if value in (None, {}):
                return self._vix()
            if isinstance(value, dict) and set(value) == {'force'} and isinstance(value['force'], bool):
                return self._vix(force=value['force'])
            raise ValueError('radar vix accepts no inputs or a boolean force flag')
        if operation == 'radar.board':
            if value is None:
                value = {}
            if not isinstance(value, dict) or set(value) - {'id', 'force'}:
                raise ValueError('radar board accepts optional id and force')
            identity, force = value.get('id'), value.get('force', False)
            if (identity is not None and not isinstance(identity, str)) or not isinstance(force, bool):
                raise ValueError('radar board id must be text and force must be boolean')
            return self.macro.board(identity=identity or None, force=force)
        if operation in specs:
            allowed, fn = specs[operation]
            if not isinstance(value, dict) or set(value) - allowed:
                raise ValueError(f'{operation} received invalid fields')
            return fn(value)
        if operation != 'radar.scan':
            raise ValueError('unsupported radar operation: ' + operation)
        if not isinstance(value, dict) or set(value) - {'q', 'summary_only'} or not isinstance(value.get('q', ''), str) or not isinstance(value.get('summary_only', False), bool):
            raise ValueError('radar scan accepts a text query')
        query = value.get('q', '').strip().casefold()
        summary_only = value.get('summary_only', False)
        if query:
            return self._scan(query, summary_only=summary_only)
        try:
            result = self._scan(query, summary_only=summary_only)
        except Exception as error:
            self._last_scan = (datetime.now(timezone.utc).isoformat(), None, None, str(error)[:200])
            raise
        self._last_scan = (datetime.now(timezone.utc).isoformat(), result['as_of'], Counter(i['status'] for i in result['items']), None)
        return result

    def console(self):
        flow = self._flow_summary()
        if flow['error'] is not None:
            level, summary, facts = 'error', '雷达数据读取失败', [{'label': '错误', 'value': flow['error']}]
        elif flow['state'] == 'unavailable':
            level, summary, facts = 'warn', '数据未入库，尚未扫描', [{'label': '扫描状态', 'value': '尚未扫描'}]
        elif flow['day'] is None:
            level, summary = 'idle', f"已扫描至 {flow['watermark']} · 无国家队信号"
            facts = [{'label': '扫描状态', 'value': '已扫描，无信号'}, {'label': '数据水位', 'value': flow['watermark']}]
        else:
            level, top = 'ok', flow['top']
            summary = f"{flow['day']} · {flow['count']} 只 ETF 放量（已扫描至 {flow['watermark']}）"
            facts = [{'label': '扫描状态', 'value': '已扫描，有信号'}, {'label': '数据水位', 'value': flow['watermark']},
                     {'label': '信号日期', 'value': flow['day']}, {'label': '放量 ETF', 'value': flow['count']},
                     {'label': '合计成交额', 'value': flow['amount']}, {'label': '最高放大', 'value': f"{top['name']} · {top['ratio']:.1f}×"}]
        at = ((flow['watermark'] or flow['day']) + 'T00:00:00+08:00' if (flow['watermark'] or flow['day'])
              else (self._last_scan[0] if self._last_scan else ''))
        return [{'key': 'radar', 'label': '国家队雷达', 'level': level, 'summary': summary, 'facts': facts,
                 'events': [{'at': at, 'label': '国家队雷达', 'detail': flow['error'] or summary, 'level': level}], 'detail': 'radar.flow'}]

    def _scan_rule(self, rule, query, now):
        wd, ms, th, tol = (rule[k] for k in ('window_days', 'min_samples', 'threshold', 'tolerance_seconds'))
        if (type(wd) is not int or wd < 1 or type(ms) is not int or not 1 <= ms <= wd or type(tol) is not int or tol < 1
                or isinstance(th, bool) or not isinstance(th, (int, float)) or not isfinite(th) or th <= 1):
            raise ValueError('radar baseline settings are invalid')
        cat_tbl, quote_tbl, nc = self._ref(rule['catalogue']), self._ref(rule['source']), _qi(rule['name_field'])
        if cat_tbl is None:
            return None, []
        today, cache = now.astimezone(ZoneInfo(rule['timezone'])).date().isoformat(), getattr(self, '_wm_cache', {})
        ck = None
        if quote_tbl is not None:
            wm = self._wm(quote_tbl, 'data_at')
            stale = bool(wm[0] and (now - datetime.fromisoformat(wm[0])).total_seconds() > tol)
            ck = ('scan', rule['id'], query, wm, today, stale)
            if ck in cache:
                exp, cached_out = cache[ck] if (isinstance(cache[ck], tuple) and len(cache[ck]) == 2 and isinstance(cache[ck][0], float)) else (None, cache[ck])
                if stale or (exp is not None and monotonic() < exp):
                    return cached_out
        if self.data.scan(SQLQuery(f"SELECT 1 FROM {cat_tbl} WHERE {nc} IS NULL OR trim(cast({nc} AS VARCHAR))='' LIMIT 1", ())).table.num_rows:
            raise ValueError('radar catalogue names must be non-empty text')
        recent = [d for d in self.data.object(rule['calendar'])['sessions'] if d <= today][-(wd + 1):]
        qc, qp = (f' WHERE (code ILIKE ? OR {nc} ILIKE ?)', ('%' + query + '%', '%' + query + '%')) if query else ('', ())
        if quote_tbl is None or not recent:
            rows = self.data.scan(SQLQuery(f'SELECT code, {nc} AS name FROM {cat_tbl}{qc} ORDER BY code', qp)).table.to_pylist()
            return None, [dict(code=r['code'], name=r['name'], at=None, price=None, volume=None, amount=None,
                               baseline=None, ratio=None, samples=0, status='unavailable') for r in rows]
        start = datetime.combine(date.fromisoformat(recent[0]), time(), ZoneInfo(rule['timezone'])).astimezone(timezone.utc).isoformat()
        sql = (f"WITH cat AS (SELECT code, {nc} AS name FROM {cat_tbl}{qc}),"
               f" obs AS (SELECT q.code, q.data_at, cast(q.data_at AS TIMESTAMPTZ) AS ts, timezone(?, cast(q.data_at AS TIMESTAMPTZ)) AS la,"
               f" q.price, q.volume, q.amount FROM {quote_tbl} q JOIN cat c ON c.code = q.code"
               f" WHERE q.data_at >= ? AND cast(q.data_at AS TIMESTAMPTZ) <= cast(? AS TIMESTAMPTZ)),"
               f" clocks AS (SELECT code, data_at, ts, cast(la AS DATE) AS day,"
               f" date_diff('second', date_trunc('day', la), la) AS clock, price, volume, amount"
               f" FROM obs WHERE cast(la AS DATE) IN ({','.join('?' for _ in recent)})),"
               f" latest_ts AS (SELECT code, max(ts) AS ts FROM clocks GROUP BY code),"
               f" latest AS (SELECT c.* FROM clocks c JOIN latest_ts lt ON c.code = lt.code AND c.ts = lt.ts),"
               f" prior_day AS (SELECT c.code, arg_max(c.amount, c.ts) AS amount FROM clocks c JOIN latest l ON c.code = l.code"
               f" WHERE c.day < l.day AND c.amount IS NOT NULL AND l.clock - c.clock BETWEEN 0 AND ? GROUP BY c.code, c.day),"
               f" base AS (SELECT code, count(*) AS samples, median(amount) AS baseline FROM prior_day GROUP BY code)"
               f" SELECT c.code, c.name, l.data_at AS at, l.price, l.volume, l.amount,"
               f" CASE WHEN l.amount IS NULL THEN NULL ELSE b.baseline END AS baseline,"
               f" CASE WHEN l.amount IS NULL THEN 0 ELSE coalesce(b.samples, 0) END AS samples,"
               f" CASE WHEN l.amount IS NOT NULL AND coalesce(b.samples, 0) >= ? AND b.baseline > 0 THEN l.amount / b.baseline ELSE NULL END AS ratio,"
               f" CASE WHEN l.data_at IS NULL OR l.amount IS NULL THEN 'unavailable'"
               f"      WHEN date_diff('microsecond', l.ts, cast(? AS TIMESTAMPTZ)) > ? * 1000000 THEN 'stale'"
               f"      WHEN coalesce(b.samples, 0) >= ? AND b.baseline > 0 THEN CASE WHEN l.amount / b.baseline >= ? THEN 'surge' ELSE 'normal' END"
               f"      ELSE 'insufficient' END AS status"
               f" FROM cat c LEFT JOIN latest l ON c.code = l.code LEFT JOIN base b ON c.code = b.code"
               f" ORDER BY (status NOT IN ('surge', 'normal')), ratio IS NULL, -coalesce(ratio, 0), c.code")
        rows = self.data.scan(SQLQuery(sql, (*qp, rule['timezone'], start, now.isoformat(), *recent, tol, ms, now.isoformat(), tol, ms, th))).table.to_pylist()
        stamps = [r['at'] for r in rows if r['at']]
        out = (max(stamps, key=datetime.fromisoformat) if stamps else None, rows)
        if ck is not None:
            cache[ck] = out if stale else (monotonic() + 15.0, out)
        return out

    def _scan(self, query, *, summary_only=False):
        now, items, stamps = datetime.now(timezone.utc), [], []
        with self.data.transaction(readonly=True):
            rules = [r for r in self.data.registry().get('radars', []) if all(k in r for k in _SCAN_KEYS)]
            for rule in rules:
                as_of, rows = self._scan_rule(rule, query, now)
                if as_of:
                    stamps.append(as_of)
                items.extend(rows)
        if len(rules) > 1:
            items.sort(key=lambda r: (r['status'] not in ('surge', 'normal'), r['ratio'] is None, -(r['ratio'] or 0), r['code']))
        total_count = len(items)
        surge_items = [r for r in items if r.get('status') == 'surge']
        surge_count = len(surge_items)
        return dict(as_of=max(stamps, key=datetime.fromisoformat) if stamps else None,
                    items=surge_items[:20] if summary_only else items,
                    total_count=total_count, surge_count=surge_count,
                    min_samples=rules[0]['min_samples'] if rules else 5,
                    window_days=rules[0]['window_days'] if rules else 20, threshold=rules[0]['threshold'] if rules else 3)

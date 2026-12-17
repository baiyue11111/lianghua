"""Independent monitoring of standard timestamped observations."""
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from statistics import median
from time import monotonic
from zoneinfo import ZoneInfo

from protocol import DataError, SQLQuery
from collect.macro import (
    MacroRadar,
    _FAIL_TTL,
    _LAG_TTL,
    _SHANGHAI,
    ny_expected_window as _ny_vix_window,
    parse_series_csv as _parse_vix_csv,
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

    def _query_daily(self, bar_tbl, cat_tbl, codes, mr, ma, *, trim_days=None, day='', extra_sql='', extra_params=()):
        cc = f" AND code IN ({','.join('?' for _ in codes)})" if codes else ''
        trim = (', recent AS (SELECT DISTINCT d FROM bars ORDER BY d DESC LIMIT ?)'
                ', cutoff AS (SELECT DISTINCT d FROM bars ORDER BY d DESC LIMIT ?)'
                ', trimmed AS (SELECT b.* FROM bars b WHERE b.d >= (SELECT min(d) FROM cutoff))') if trim_days is not None else ''
        hist = ', list(amount) OVER (PARTITION BY code ORDER BY d ROWS BETWEEN 250 PRECEDING AND 1 PRECEDING) AS history' if trim_days is not None else ''
        pct = ("CASE WHEN s.history IS NULL OR list_count(s.history)=0 THEN NULL"
               " ELSE list_count(list_filter(s.history, x -> x <= s.amount))*1.0/list_count(s.history) END AS year_pct,") if trim_days is not None else ''
        sql = (f"WITH bars AS (SELECT code, cast(date AS DATE) AS d, amount FROM {bar_tbl} WHERE amount IS NOT NULL{cc}),"
               f" wm AS (SELECT max(d) AS watermark FROM bars){trim},"
               f" scored AS (SELECT code, d, amount, median(amount) OVER w AS baseline, count(amount) OVER w AS samples{hist}"
               f" FROM {'trimmed' if trim_days is not None else 'bars'}"
               f" WINDOW w AS (PARTITION BY code ORDER BY d ROWS BETWEEN 21 PRECEDING AND 2 PRECEDING)),"
               f" flagged AS (SELECT s.code, c.code_name, s.d, s.amount, s.baseline, s.samples, s.amount/s.baseline AS ratio, {pct}"
               f" CASE WHEN s.amount >= ? AND s.amount >= s.baseline * ? THEN 1 ELSE 0 END AS active"
               f" FROM scored s{' JOIN recent r ON r.d = s.d' if trim_days is not None else ''} LEFT JOIN {cat_tbl} c ON c.code = s.code"
               f" WHERE s.samples >= 5 AND s.baseline > 0{' AND s.d = cast(? AS DATE)' if day else ''}),"
               f" by_day AS (SELECT d, count(*) AS scored, sum(active) AS active_count,"
               f" sum(CASE WHEN active=1 THEN amount ELSE 0 END) AS total_amount FROM flagged GROUP BY d) {extra_sql}")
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
        try:
            pkt = BaostockDaily({'params': {'interval': 0.05, 'retries': 1}}).collect({
                'codes': codes, 'start': day, 'end': day, 'frequency': '5', 'adjustflag': '3',
                'fields': ['date', 'time', 'code', 'close', 'volume', 'amount']})
        except Exception as error:
            return dict(date=day, signal=False, as_of=None, watermark=day, state='unavailable', items=[],
                        available=True, burst_count=0, scored_count=0, min_breadth=5, error=str(error)[:160])
        by_code = {}
        for row in pkt['records']:
            if row.get('amount') is not None:
                by_code.setdefault(row['code'], []).append(row)
        items = []
        for code in codes:
            rows = by_code.get(code, [])
            if len(rows) < 40 or not (r := analyse([float(x['amount']) for x in rows]))['burst']:
                continue
            ordered = sorted(rows, key=lambda x: x['time'])
            s_pos = {x['time']: i for i, x in enumerate(ordered)}[rows[r['residual_window_start']]['time']]
            items.append(dict(date=day, code=code, name=code, at=rows[r['residual_window_start']]['time'],
                              amount=r['total_amount'], ratio=1 + r['residual_window_share'], baseline=None, samples=len(rows),
                              residual_share=r['residual_window_share'], status='surge', window=[s_pos, s_pos + r['window_buckets']],
                              series=[{'at': x['time'], 'amount': float(x['amount']),
                                       'close': float(x['close']) if x.get('close') is not None else None} for x in ordered]))
        items.sort(key=lambda x: x['residual_share'], reverse=True)
        scored = sum(len(by_code.get(c, [])) >= 40 for c in codes)
        verdict = dict(date=day, signal=len(items) >= 5, as_of=day if items else None, watermark=day,
                       state='signal' if len(items) >= 5 else ('clear' if scored else 'unavailable'),
                       items=items, available=True, burst_count=len(items), scored_count=scored, min_breadth=5)
        cache[key] = (None if (scored > 0 and (target_date < now_cn.date() or now_cn.time() >= time(15, 5))) else now_m + _FAIL_TTL, verdict)
        return verdict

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
        tail = ("SELECT wm.watermark, f.code, f.code_name, f.d, f.amount, f.baseline, f.ratio, f.year_pct,"
                " f.active, b.scored, b.active_count, b.total_amount FROM wm LEFT JOIN (flagged f JOIN by_day b ON f.d = b.d) ON TRUE"
                " ORDER BY f.d DESC, f.active DESC, f.amount DESC")
        rows = self._query_daily(bar_tbl, cat_tbl, codes, mr, ma, trim_days=days, extra_sql=tail)
        wm = _iso(rows[0]['watermark']) if rows else None
        if wm is None:
            return empty
        grouped = {}
        for r in rows:
            if r['code'] is None:
                continue
            day = _iso(r['d'])
            e = grouped.setdefault(day, dict(date=day, verdict='signal' if int(r['active_count']) >= mb else 'clear', reason='',
                                             funds=[], active_count=int(r['active_count']), scored=int(r['scored']), total_amount=float(r['total_amount'])))
            e['funds'].append(dict(code=r['code'], name=r['code_name'] or r['code'], amount=float(r['amount']), baseline=float(r['baseline']),
                                   ratio=float(r['ratio']), year_pct=float(r['year_pct']) if r['year_pct'] is not None else None, active=bool(r['active'])))
        timeline = []
        for day in sorted(grouped, reverse=True):
            e = grouped[day]
            active = [f for f in e['funds'] if f['active']]
            top = max(active, key=lambda f: f['ratio']) if active else (max(e['funds'], key=lambda f: f['amount']) if e['funds'] else None)
            if e['verdict'] == 'signal':
                detail = (f"最高 {top['name']} {top['ratio']:.1f}×" if top else '') + (f"，位于近一年 {top['year_pct']:.0%} 分位" if top and top['year_pct'] is not None else '')
                e['reason'] = f"{e['active_count']}/{e['scored']} 只核心宽基同步放量，合计 {e['total_amount'] / 1e8:.1f} 亿；{detail}。放量是疑点，是否集中买入需看分时证据。"
            else:
                e['reason'] = f"{e['active_count']}/{e['scored']} 只达到放量阈值，未达 {mb} 只同步门槛。"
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
        if not isinstance(value, dict) or set(value) - {'q'} or not isinstance(value.get('q', ''), str):
            raise ValueError('radar scan accepts a text query')
        query = value.get('q', '').strip().casefold()
        if query:
            return self._scan(query)
        try:
            result = self._scan(query)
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
        if quote_tbl is not None:
            wm = self._wm(quote_tbl, 'data_at')
            stale = bool(wm[0] and (now - datetime.fromisoformat(wm[0])).total_seconds() > tol)
            ck = ('scan', rule['id'], query, wm, today, stale)
            if stale and ck in cache:
                return cache[ck]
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
        if stale:
            cache[ck] = out
        return out

    def _scan(self, query):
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
        return dict(as_of=max(stamps, key=datetime.fromisoformat) if stamps else None, items=items,
                    min_samples=rules[0]['min_samples'] if rules else 5,
                    window_days=rules[0]['window_days'] if rules else 20, threshold=rules[0]['threshold'] if rules else 3)

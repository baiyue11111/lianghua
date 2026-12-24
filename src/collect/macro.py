"""Unified concurrent macro & cross-market radar probes (zero disk writes)."""
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
import json
import logging
from math import isfinite
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

from collect import egress
from collect.methods import FredSeries, session
from protocol import DataError, SQLQuery

_SHANGHAI = ZoneInfo('Asia/Shanghai')
_NEW_YORK = ZoneInfo('America/New_York')
_FAIL_TTL = 60.0
_LAG_TTL = 900.0
_POLY_TTL = 300.0

_CBOE_VIX_URL = 'https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv'
_YAHOO_URL = 'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2y&interval=1d'
_POLY_URL = 'https://gamma-api.polymarket.com/events?active=true&closed=false&order=volume24hr&ascending=false&limit=60'
_XWLB_URL = 'https://cn.govopendata.com/xinwenlianbo/{ymd}/'
_SSE_ETF_SHARES_URL = 'https://query.sse.com.cn/commonQuery.do'
_SSE_CORE_ETF_CODES = frozenset({
    '510300', '510310', '510330', '510050', '510500',
    '512500', '512100', '588000', '588080',
})
_SSE_SHARES_CACHE: dict = {}
_SSE_SHARES_LOCK = Lock()
_log = logging.getLogger(__name__)


def fetch_sse_etf_shares(stat_date: str, *, timeout: float = 5.0):
    """Fetch official SSE daily total shares (万份) for flagship broad-based ETFs.

    Settled dates are cached permanently in memory (bounded to 240 dates);
    failures carry a short retry TTL so offline environments degrade cleanly.
    """
    now_cn = datetime.now(_SHANGHAI)
    now_ts = now_cn.timestamp()
    cached = _SSE_SHARES_CACHE.get(stat_date)
    if cached is not None:
        exp, val = cached
        if exp is None or now_ts < exp:
            return val
    with _SSE_SHARES_LOCK:
        cached = _SSE_SHARES_CACHE.get(stat_date)
        if cached is not None:
            exp, val = cached
            if exp is None or now_ts < exp:
                return val
        try:
            resp = session().get(
                _SSE_ETF_SHARES_URL,
                params={
                    'sqlId': 'COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L',
                    'STAT_DATE': stat_date,
                    'isPagination': 'true',
                    'pageHelp.pageSize': 2000,
                    'pageHelp.pageNo': 1,
                    'pageHelp.beginPage': 1,
                    'pageHelp.cacheSize': 1,
                    'pageHelp.endPage': 1,
                },
                headers={'Referer': 'https://www.sse.com.cn/', 'User-Agent': 'Mozilla/5.0'},
                timeout=timeout,
            )
            resp.raise_for_status()
            rows = (resp.json() or {}).get('result') or []
            out = {}
            for row in rows:
                code = str(row.get('SEC_CODE') or '')
                if code in _SSE_CORE_ETF_CODES:
                    try:
                        val = float(row['TOT_VOL'])
                        if isfinite(val) and val > 0:
                            out['sh.' + code] = val
                    except (KeyError, TypeError, ValueError):
                        continue
            if not out:
                _SSE_SHARES_CACHE[stat_date] = (now_ts + _FAIL_TTL, None)
                return None
            settled = stat_date < now_cn.date().isoformat() or now_cn.time() >= time(20, 0)
            if len(_SSE_SHARES_CACHE) >= 240:
                _SSE_SHARES_CACHE.pop(next(iter(_SSE_SHARES_CACHE)), None)
            _SSE_SHARES_CACHE[stat_date] = (None if settled else now_ts + _LAG_TTL, out)
            return out
        except Exception as err:
            _log.warning('SSE ETF shares %s: %s', stat_date, err)
            _SSE_SHARES_CACHE[stat_date] = (now_ts + _FAIL_TTL, None)
            return None


def sse_etf_share_delta(day: str, prev_day: str | None, prev5_day: str | None = None,
                        *, prices: dict[str, float] | None = None) -> dict | None:
    """Compute 1-day and 5-day official SSE flagship ETF share deltas (亿份 & est 亿元)."""
    cur = fetch_sse_etf_shares(day)
    if not cur:
        return None
    prev1 = fetch_sse_etf_shares(prev_day) if prev_day else None
    prev5 = fetch_sse_etf_shares(prev5_day) if prev5_day else None
    if not prev1 and not prev5:
        return None
    common1 = set(cur) & set(prev1) if prev1 else set()
    common5 = set(cur) & set(prev5) if prev5 else set()
    d1_yi = round(sum(cur[c] - prev1[c] for c in common1) / 1e4, 2) if common1 else None
    d5_yi = round(sum(cur[c] - prev5[c] for c in common5) / 1e4, 2) if common5 else None
    est_rmb = None
    if common1 and prices:
        rmb = sum((cur[c] - prev1[c]) * float(prices.get(c) or 0.0) / 1e4 for c in common1 if prices.get(c))
        est_rmb = round(rmb, 1)
    by_code = {c: round((cur[c] - prev1[c]) / 1e4, 2) for c in sorted(common1)} if common1 else {}
    return {
        'date': day,
        'prev_date': prev_day,
        'total_yi': round(sum(cur.values()) / 1e4, 2),
        'delta_1d_yi': d1_yi,
        'delta_5d_yi': d5_yi,
        'est_rmb_1d_yi': est_rmb,
        'funds_count': len(cur),
        'by_code_delta_yi': by_code,
    }


_SINA_5M_URL = 'https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_k=/CN_MarketDataService.getKLineData'
_SINA_5M_CACHE: dict = {}
_SINA_5M_LOCK = Lock()


def fetch_sina_intraday_5m(codes: list[str], day: str, *, datalen: int = 1023, timeout: float = 8.0) -> list[dict] | None:
    """Fetch 5-minute OHLCVA bars for A-share ETFs via Sina (~350ms for 12 ETFs x 22 days).

    One concurrent fetch populates ~21 trading days in memory so switching dates
    across the last month hits RAM in <1ms without touching BaoStock.
    """
    import re as _re
    if not codes or not all(_re.fullmatch(r'(?:sh|sz)\.\d{6}', c) for c in codes):
        return None
    now_ts = datetime.now(_SHANGHAI).timestamp()
    key = tuple(sorted(codes))
    cached = _SINA_5M_CACHE.get(key)
    if cached is not None and now_ts < cached[0]:
        by_day = cached[1]
        return by_day.get(day) if day in by_day else None
    with _SINA_5M_LOCK:
        cached = _SINA_5M_CACHE.get(key)
        if cached is not None and now_ts < cached[0]:
            by_day = cached[1]
            return by_day.get(day) if day in by_day else None

        def _fetch_one(code: str):
            sym = code.replace('.', '')
            resp = session().get(
                _SINA_5M_URL,
                params={'symbol': sym, 'scale': '5', 'ma': 'no', 'datalen': str(datalen)},
                headers={'Referer': 'https://finance.sina.com.cn/', 'User-Agent': 'Mozilla/5.0'},
                timeout=timeout,
            )
            resp.raise_for_status()
            m = _re.search(r'\((\[.*\])\);?$', resp.text.strip(), _re.S)
            rows = json.loads(m.group(1)) if m else []
            out = []
            for r in rows:
                stamp = str(r.get('day') or '')
                if len(stamp) < 16:
                    continue
                d_iso = stamp[:10]
                t_compact = stamp[:19].replace('-', '').replace(':', '').replace(' ', '') + '000'
                try:
                    amt = float(r['amount']) if r.get('amount') is not None else float(r['volume']) * float(r['close'])
                    out.append((d_iso, {
                        'date': d_iso, 'time': t_compact, 'code': code,
                        'open': float(r['open']), 'high': float(r['high']),
                        'low': float(r['low']), 'close': float(r['close']),
                        'volume': float(r['volume']), 'amount': amt,
                    }))
                except (KeyError, TypeError, ValueError):
                    continue
            return out

        by_day: dict[str, list[dict]] = {}
        try:
            with ThreadPoolExecutor(max_workers=min(6, len(codes)), thread_name_prefix='sina5m') as pool:
                for rows in pool.map(_fetch_one, codes):
                    for d_iso, rec in rows:
                        by_day.setdefault(d_iso, []).append(rec)
        except Exception as err:
            _log.warning('Sina 5m fetch failed: %s', err)
            return None
        if not by_day:
            return None
        # Refresh intraday cache every 60s during session, 10 min after close.
        now_cn = datetime.now(_SHANGHAI)
        ttl = 60.0 if (time(9, 25) <= now_cn.time() <= time(15, 10)) else 600.0
        _SINA_5M_CACHE[key] = (now_ts + ttl, by_day)
        return by_day.get(day)

_MACRO_KEYWORDS = (
    'fed', 'fomc', 'rate', 'cut', 'hike', 'recession', 'inflation', 'cpi', 'gdp',
    'tariff', 'china', 'taiwan', 'oil', 'crude', 'treasury', 'debt', 'shutdown', 'ecb', 'boj', 'powell',
)
_POLICY_THEMES = (
    ('资本市场', ('资本市场', '股市', '证券', '上市公司', '投资者', '金融强国')),
    ('货币宽松', ('货币政策', '降准', '降息', '流动性', '央行', '信贷', '社会融资')),
    ('财政化债', ('财政政策', '特别国债', '专项债', '化债', '赤字', '地方债', '财政部')),
    ('内需消费', ('扩大内需', '提振消费', '以旧换新', '促消费', '服务消费', '消费')),
    ('科技产业', ('新质生产力', '人工智能', '芯片', '半导体', '科技创新', '算力', '低空经济', '制造业')),
    ('房地产', ('房地产', '止跌回稳', '保交房', '住房', '城中村改造')),
    ('对外经贸', ('对外开放', '外贸', '出口', '关税', '多边贸易', '产业链', '经贸', '自贸')),
)


def parse_xinwenlianbo_html(html, day_iso, url):
    """Parse one Xinwen Lianbo page from cn.govopendata.com into structured articles."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    articles = soup.select('article.content-section')
    if not articles:
        return None
    entries = []
    for seq, article in enumerate(articles, 1):
        heading = article.find(['h1', 'h2', 'h3'])
        body = article.select_one('.content-body')
        if heading is None or body is None:
            continue
        headline = heading.get_text(strip=True)
        content = '\n'.join(p.get_text().strip() for p in body.find_all('p') if p.get_text().strip())
        if headline and content:
            entries.append({'seq': seq, 'headline': headline, 'content': content})
    return {'date': day_iso, 'url': url, 'articles': entries} if entries else None


def ny_expected_window(now_utc):
    """Return (expected_settled_iso_date, next_settle_epoch) on the US market clock."""
    ny = now_utc.astimezone(_NEW_YORK)
    d = ny.date()
    if ny.weekday() >= 5 or ny.time() < time(17, 0):
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    nxt = ny.date() + (timedelta(days=1) if ny.weekday() < 5 and ny.time() >= time(17, 0) else timedelta(0))
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return d.isoformat(), datetime.combine(nxt, time(17, 5), _NEW_YORK).timestamp()


def parse_series_csv(text, tail_lines=320):
    """Zero-dict tail parser for Cboe (MM/DD/YYYY,...,CLOSE) and FRED (YYYY-MM-DD,VAL)."""
    nl = text.find('\n')
    if nl < 0:
        return []
    header = [h.strip().upper() for h in text[:nl].split(',')]
    if 'CLOSE' in header and 'DATE' in header:
        di, vi = header.index('DATE'), header.index('CLOSE')
    elif len(header) >= 2 and header[0] == 'OBSERVATION_DATE':
        di, vi = 0, 1
    else:
        return []
    body = text[max(nl + 1, len(text) - 24000):]
    lines = body.rsplit('\n', tail_lines)
    if len(lines) > tail_lines or len(text) - 24000 > nl + 1:
        lines = lines[1:]
    pts = []
    for line in lines:
        parts = line.split(',')
        if len(parts) <= max(di, vi):
            continue
        raw_d, raw_v = parts[di].strip(), parts[vi].strip()
        if not raw_v or raw_v == '.' or raw_d.upper() in ('DATE', 'OBSERVATION_DATE'):
            continue
        try:
            iso_d = (f'{raw_d[6:10]}-{raw_d[0:2]}-{raw_d[3:5]}'
                     if len(raw_d) == 10 and raw_d[2] == '/' and raw_d[5] == '/' else date.fromisoformat(raw_d).isoformat())
            val = float(raw_v)
        except ValueError:
            continue
        if isfinite(val):
            pts.append((iso_d, val))
    pts.sort()
    return pts


def parse_yahoo_chart(payload):
    """Extract sorted [(YYYY-MM-DD, close)] from Yahoo Finance v8 chart JSON."""
    data = json.loads(payload) if isinstance(payload, str) else payload
    result = ((data or {}).get('chart') or {}).get('result') or []
    if not result:
        return []
    res = result[0]
    stamps = res.get('timestamp') or []
    closes = ((res.get('indicators') or {}).get('quote') or [{}])[0].get('close') or []
    by_day = {}
    for ts, val in zip(stamps, closes):
        if ts is None or val is None:
            continue
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        if isfinite(v) and v > 0:
            day = datetime.fromtimestamp(int(ts), _NEW_YORK).date().isoformat()
            by_day[day] = v
    return sorted(by_day.items())


def parse_polymarket_events(payload, limit=12):
    """Filter high-volume macro prediction events from Polymarket Gamma API."""
    raw = json.loads(payload) if isinstance(payload, str) else payload
    if not isinstance(raw, list):
        return []
    out = []
    for event in raw:
        if not isinstance(event, dict):
            continue
        title = str(event.get('title') or '').strip()
        slug = str(event.get('slug') or '').strip()
        markets = event.get('markets') or []
        hay = (title + ' ' + ' '.join(str(m.get('question') or '') for m in markets[:4])).casefold()
        if not any(k in hay for k in _MACRO_KEYWORDS):
            continue
        best = None
        for m in markets:
            if not isinstance(m, dict) or m.get('closed'):
                continue
            prices = m.get('outcomePrices')
            outcomes = m.get('outcomes')
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except ValueError:
                    prices = []
            if isinstance(outcomes, str):
                try:
                    outcomes = json.loads(outcomes)
                except ValueError:
                    outcomes = []
            if not isinstance(prices, list) or not prices:
                continue
            try:
                prob = float(prices[0])
            except (TypeError, ValueError):
                continue
            if not (0.0 <= prob <= 1.0):
                continue
            vol = float(m.get('volume24hr') or m.get('volume24Hr') or event.get('volume24hr') or 0.0)
            chg_raw = m.get('oneDayPriceChange')
            chg = float(chg_raw) if chg_raw is not None and isfinite(float(chg_raw)) else None
            cand = {
                'title': str(m.get('question') or title).strip(),
                'event': title,
                'outcome': str(outcomes[0]) if isinstance(outcomes, list) and outcomes else 'Yes',
                'prob': round(prob, 4),
                'change_24h': round(chg, 4) if chg is not None else None,
                'volume_24h': round(vol, 2),
                'url': f'https://polymarket.com/event/{slug}' if slug else None,
            }
            if best is None or cand['volume_24h'] > best['volume_24h']:
                best = cand
        if best is not None:
            out.append(best)
    out.sort(key=lambda item: (abs(item['change_24h'] or 0.0) >= 0.08, item['volume_24h']), reverse=True)
    return out[:limit]


def score_series(pts, *, key, label, unit='', source=None, expected_as_of=None,
                 high_pct=0.85, low_pct=0.20, high_abs=None, low_abs=None,
                 invert=False, positive_only=True, labels=('偏高', '偏低', '常态'),
                 chart='line', signs=None, extras=None):
    """Compute level, delta, trailing-year percentile, regime, and 40-day trend."""
    clean = [point for point in pts if isfinite(point[1]) and (not positive_only or point[1] > 0)]
    if not clean:
        return dict(key=key, label=label, unit=unit, source=source, as_of=None, expected_as_of=expected_as_of,
                    lagging=True, level=None, change=None, pct=None, regime='未知', state='unavailable',
                    chart=chart, days=[], available=False)
    as_of, level = clean[-1]
    ranked = sorted(v for _, v in clean[-250:])
    pct = bisect_right(ranked, level) / len(ranked)
    change = level - clean[-2][1] if len(clean) > 1 else None
    is_high = pct >= high_pct or (high_abs is not None and level >= high_abs)
    is_low = pct <= low_pct or (low_abs is not None and level <= low_abs)
    regime = labels[0] if is_high else (labels[1] if is_low else labels[2])
    stress = is_low if invert else is_high
    tail = []
    for d, v in clean[-40:]:
        point = {'date': d, 'close': round(v, 4), 'pct': round(bisect_right(ranked, v) / len(ranked), 4)}
        if signs is not None and d in signs:
            point['sign'] = int(signs[d])
        if extras is not None and d in extras:
            point.update(extras[d])
        tail.append(point)
    return dict(key=key, label=label, unit=unit, source=source, as_of=as_of, expected_as_of=expected_as_of,
                lagging=bool(expected_as_of and as_of < expected_as_of), level=round(level, 4),
                change=round(change, 4) if change is not None else None, pct=round(pct, 4),
                regime=regime, state='signal' if stress else 'clear', chart=chart, days=tail, available=True)


def compute_net_liquidity(walcl, wtregen, rrp):
    """Fed Net Liquidity (Trillions USD) = (WALCL/1000 - WTREGEN/1000 - RRPONTSYD) / 1000.

    Units verified against FRED: WALCL & WTREGEN are Millions USD; RRPONTSYD is Billions USD.
    Uses exact forward-fill alignment (ASOF semantics) across weekly + daily series.
    """
    if not (walcl and wtregen and rrp):
        return []
    assets, treasury, repo = map(dict, (walcl, wtregen, rrp))
    asset_value = treasury_value = repo_value = None
    out = []
    for day in sorted(assets.keys() | treasury.keys() | repo.keys()):
        asset_value = assets.get(day, asset_value)
        treasury_value = treasury.get(day, treasury_value)
        repo_value = repo.get(day, repo_value)
        if asset_value is not None and treasury_value is not None and repo_value is not None:
            out.append((day, (asset_value / 1000.0 - treasury_value / 1000.0 - repo_value) / 1000.0))
    return out


class MacroRadar:
    """Declarative concurrent macro & cross-market radar board."""

    IDS = ('global_stress', 'fed_liquidity', 'polymarket', 'china_pulse')

    def __init__(self, data):
        self.data = data
        self._http_cache = {}
        self._card_cache = {}
        self._locks = {key: Lock() for key in self.IDS}

    @staticmethod
    def _response(url, headers):
        response = session().get(url, headers={'User-Agent': 'Mozilla/5.0', **headers}, timeout=(3, 5))
        response.raise_for_status()
        return response

    def _http_get(self, url, *, parser, key=None, request=None):
        egress.check()
        key = key or url
        entry = self._http_cache.get(key)
        headers = entry[1] if entry and entry[0] == url else {}
        response = (request or self._response)(url, headers=headers)
        if response.status_code == 304 and headers:
            return entry[2]
        parsed = parser(response.text)
        validators = {h: response.headers[v] for h, v in (
            ('If-None-Match', 'ETag'), ('If-Modified-Since', 'Last-Modified')) if v in response.headers}
        if parsed and validators:
            self._http_cache[key] = (url, validators, parsed)
        else:
            self._http_cache.pop(key, None)
        return parsed

    @staticmethod
    def _run_parallel(tasks):
        with ThreadPoolExecutor(max_workers=len(tasks), thread_name_prefix='macro') as pool:
            futures = {key: pool.submit(task) for key, task in tasks.items()}
            return {key: future.result() for key, future in futures.items()}

    def _fred_series(self, series, today_ny, days=420):
        url = FredSeries.url(series, today_ny - timedelta(days=days), today_ny)
        def _parse(text):
            if text.lstrip().startswith('{'):
                pts = []
                for obs_date, raw_val in FredSeries.parse_rows(text, series):
                    if raw_val in ('', '.'):
                        continue
                    try:
                        v = float(raw_val)
                    except ValueError:
                        continue
                    if isfinite(v):
                        pts.append((obs_date, v))
                return pts
            return parse_series_csv(text)
        try:
            return self._http_get(url, parser=_parse, key=series, request=FredSeries.response)
        except OSError as error:
            _log.warning('FRED %s: %s', series, FredSeries.redact_url(error))
            return []

    def vix_metric(self, *, now_utc=None):
        now_utc = now_utc or datetime.now(timezone.utc)
        expected, _ = ny_expected_window(now_utc)
        try:
            pts = self._http_get(_CBOE_VIX_URL, parser=parse_series_csv)
        except OSError:
            pts = []
        src = 'Cboe' if pts else None
        if not pts or pts[-1][0] < expected:
            fred = self._fred_series('VIXCLS', now_utc.astimezone(_NEW_YORK).date(), days=400)
            if fred and (not pts or fred[-1][0] > pts[-1][0]):
                pts, src = fred, 'FRED'
        return score_series(pts, key='vix', label='VIX 股市波动', source=src, expected_as_of=expected,
                            high_pct=0.90, low_pct=0.20, high_abs=30.0, labels=('高波动', '低波动', '常态'))

    def _global_stress(self, now_utc):
        expected, next_settle = ny_expected_window(now_utc)
        today_ny = now_utc.astimezone(_NEW_YORK).date()
        checked = now_utc.astimezone(_SHANGHAI).isoformat(timespec='seconds')

        def fetch_move():
            try:
                return self._http_get(_YAHOO_URL.format(symbol='%5EMOVE'), parser=parse_yahoo_chart)
            except Exception:
                return []

        res = self._run_parallel({
            'vix': lambda: self.vix_metric(now_utc=now_utc),
            'move': lambda: score_series(fetch_move(), key='move', label='MOVE 美债波动', source='Yahoo ^MOVE',
                                         expected_as_of=expected, high_pct=0.85, high_abs=120.0, labels=('高波动', '低波动', '常态')),
            'hy_oas': lambda: score_series(self._fred_series('BAMLH0A0HYM2', today_ny), key='hy_oas',
                                           label='HY OAS 高收益利差', unit='%', source='FRED',
                                           expected_as_of=expected, high_pct=0.85, high_abs=5.0, labels=('信用承压', '信用宽松', '常态')),
        })
        metrics = [res['vix'], res['move'], res['hy_oas']]
        avail = [m for m in metrics if m['available']]
        stressed = [m for m in avail if m['state'] == 'signal']
        as_of = max((m['as_of'] for m in avail if m['as_of']), default=None)
        lagging = bool(avail and any(m['lagging'] for m in avail))
        if not avail:
            state, summary = 'unavailable', '外部波动与信用数据源暂不可达'
        elif len(stressed) >= 2:
            state = 'signal'
            summary = f"{len(stressed)}/{len(avail)} 项跨资产压力达高位（{'、'.join(m['label'] for m in stressed)}），警惕系统性去杠杆"
        elif len(stressed) == 1:
            state = 'warn'
            summary = f"{stressed[0]['label']} 处近一年 {(stressed[0]['pct'] or 0)*100:.0f}% 高分位，其余暂稳"
        else:
            state = 'clear'
            summary = f"最新 {as_of} · 股/债/信用波动均处常态或低位，跨资产压力可控"
        card = dict(id='global_stress', title='全球波动与信用压力', hint='VIX · MOVE · HY OAS',
                    state=state, summary=summary, as_of=as_of, expected_as_of=expected, lagging=lagging,
                    checked_at=checked, metrics=metrics, events=[],
                    note='VIX（美股波动）、MOVE（美债利率波动）、HY OAS（高收益债信用利差）是跨资产风险厌恶的同一组晴雨表；单一指标可能钝化，多维度同步冲高才是系统性 Risk-Off 信号。')
        ttl = (now_utc.timestamp() + _FAIL_TTL) if not avail else (now_utc.timestamp() + _LAG_TTL if lagging else next_settle)
        return ttl, card

    def _fed_liquidity(self, now_utc):
        expected, next_settle = ny_expected_window(now_utc)
        today_ny = now_utc.astimezone(_NEW_YORK).date()
        checked = now_utc.astimezone(_SHANGHAI).isoformat(timespec='seconds')
        series_ids = ('WALCL', 'WTREGEN', 'RRPONTSYD', 'DFEDTARU', 'T10Y2Y', 'DTWEXBGS', 'NFCI')
        raw = self._run_parallel({sid: (lambda s=sid: self._fred_series(s, today_ny)) for sid in series_ids})
        net_liq = compute_net_liquidity(raw['WALCL'], raw['WTREGEN'], raw['RRPONTSYD'])
        metrics = [
            score_series(net_liq, key='net_liq', label='美联储净流动性', unit='万亿美元', source='FRED (WALCL-TGA-RRP)',
                         high_pct=0.80, low_pct=0.20, invert=True, labels=('宽松', '收紧', '中性')),
            score_series(raw['DFEDTARU'], key='fed_rate', label='联邦基金目标上限', unit='%', source='FRED DFEDTARU',
                         high_pct=0.90, low_pct=0.10, labels=('高利率', '低利率', '常态')),
            score_series(raw['T10Y2Y'], key='curve_10y2y', label='美债 10Y-2Y 利差', unit='%', source='FRED T10Y2Y',
                         high_pct=0.85, low_pct=0.15, low_abs=0.0, invert=True, positive_only=False, labels=('陡峭', '倒挂/偏平', '常态')),
            score_series(raw['DTWEXBGS'], key='dxy_broad', label='美元广义指数', source='FRED DTWEXBGS',
                         high_pct=0.85, low_pct=0.20, labels=('强美元抽水', '弱美元宽松', '常态')),
            score_series(raw['NFCI'], key='nfci', label='金融条件 NFCI', source='FRED NFCI',
                         high_pct=0.85, low_pct=0.20, high_abs=0.0, positive_only=False, labels=('金融偏紧', '金融宽松', '常态')),
        ]
        avail = [m for m in metrics if m['available']]
        tight = [m for m in avail if m['state'] == 'signal']
        as_of = max((m['as_of'] for m in avail if m['as_of']), default=None)
        if not avail:
            state, summary = 'unavailable', 'FRED 美联储流动性序列暂不可达'
        elif len(tight) >= 2:
            state = 'signal'
            summary = f"{len(tight)}/{len(avail)} 项指向美元流动性收紧（{'、'.join(m['label'] for m in tight)}）"
        elif len(tight) == 1:
            state = 'warn'
            summary = f"最新 {as_of} · {tight[0]['label']}偏紧，其余流动性指标中性"
        else:
            state = 'clear'
            nl = metrics[0]
            head = f"净流动性 {nl['level']:.2f} 万亿美元" if nl['available'] else f"最新 {as_of}"
            summary = f"{head} · 美联储流动性与金融条件平稳"
        card = dict(id='fed_liquidity', title='美联储与全球流动性', hint='净流动性 · 利率 · 曲线 · 美元',
                    state=state, summary=summary, as_of=as_of, expected_as_of=expected,
                    lagging=bool(as_of and as_of < expected), checked_at=checked, metrics=metrics, events=[],
                    note='合并美联储净流动性（总资产 WALCL − 财政部账户 TGA − 隔夜逆回购 RRP）、政策利率、10Y-2Y 收益率曲线、广义美元指数与 NFCI，统一刻画全球美元流动性闸门。')
        ttl = (now_utc.timestamp() + _FAIL_TTL) if len(avail) < len(metrics) else (now_utc.timestamp() + _LAG_TTL if card['lagging'] else next_settle)
        return ttl, card

    def _polymarket(self, now_utc):
        checked = now_utc.astimezone(_SHANGHAI).isoformat(timespec='seconds')
        try:
            events = self._http_get(_POLY_URL, parser=parse_polymarket_events)
        except Exception:
            events = None
        if events is None:
            card = dict(id='polymarket', title='宏观事件赔率', hint='Polymarket Gamma',
                        state='unavailable', summary='Polymarket 公开接口暂不可达', as_of=None,
                        expected_as_of=None, lagging=False, checked_at=checked, metrics=[], events=[],
                        note='追踪 Polymarket 高流动性宏观合约（FOMC 利率、衰退、关税、地缘），24 小时隐含概率变动 ≥ 8% 触发突变提醒。')
            return now_utc.timestamp() + _FAIL_TTL, card
        movers = [e for e in events if abs(e.get('change_24h') or 0.0) >= 0.08]
        if movers:
            top = movers[0]
            state = 'signal'
            summary = f"{len(movers)} 个宏观合约 24h 剧烈变动 · {top['title'][:34]}（{top['prob']*100:.0f}%，{top['change_24h']*100:+.1f}%）"
        elif events:
            top = events[0]
            state = 'clear'
            summary = f"跟踪 {len(events)} 个高成交宏观事件 · 焦点：{top['title'][:32]}（{top['prob']*100:.0f}%）"
        else:
            state, summary = 'clear', '当前活跃池中无匹配的高成交宏观合约'
        card = dict(id='polymarket', title='宏观事件赔率', hint='Polymarket Gamma · 实时概率',
                    state=state, summary=summary, as_of=checked[:10], expected_as_of=checked[:10],
                    lagging=False, checked_at=checked, metrics=[], events=events,
                    note='真金白银下注的前瞻事件概率市场，覆盖美联储利率决议、美国衰退、关税与地缘冲突；单日概率变动 ≥ 8 个百分点提示预期重定价。')
        return now_utc.timestamp() + _POLY_TTL, card

    def _china_breadth_metrics(self):
        if self.data is None:
            return [], None
        sources = {s['id']: s for s in self.data.registry().get('sources', [])}
        src = sources.get('daily') or sources.get('daily_factors')
        if src is None:
            return [], None
        try:
            ref = self.data.source(src.get('storage_id', src['id']), 'bars')
        except DataError:
            return [], None
        if not ref or not ref.startswith('lake:'):
            return [], None
        tbl = '"' + ref[5:].replace('"', '""') + '"'
        since = (date.today() - timedelta(days=420)).isoformat()
        sql = f'''WITH raw AS (
                SELECT code, cast(date AS DATE) AS d, close, amount FROM {tbl}
                WHERE close IS NOT NULL AND close > 0 AND amount IS NOT NULL AND amount > 0 AND date >= ?),
            ma AS (
                SELECT code, d, close, amount,
                    avg(close) OVER (PARTITION BY code ORDER BY d ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
                    count(close) OVER (PARTITION BY code ORDER BY d ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS n20,
                    lag(close) OVER (PARTITION BY code ORDER BY d) AS prev_close,
                    ntile(20) OVER (PARTITION BY d ORDER BY amount DESC) AS amt_bucket
                FROM raw)
            SELECT d, count(*) AS stocks, sum(amount) / 1e12 AS amt_tril,
                avg(CASE WHEN n20 >= 20 AND close >= ma20 THEN 1.0 WHEN n20 >= 20 THEN 0.0 END) * 100.0 AS above_ma20,
                sum(CASE WHEN prev_close > 0 AND close > prev_close THEN 1 ELSE 0 END) * 100.0 / count(*) AS adv_pct,
                sum(CASE WHEN amt_bucket = 1 THEN amount ELSE 0 END) * 100.0 / nullif(sum(amount), 0) AS top5_pct
            FROM ma GROUP BY d ORDER BY d'''
        try:
            rows = self.data.scan(SQLQuery(sql, (since,))).table.to_pylist()
        except Exception:
            return [], None
        if not rows:
            return [], None
        iso = lambda v: v.isoformat() if hasattr(v, 'isoformat') else str(v)
        ma20 = [(iso(r['d']), float(r['above_ma20'])) for r in rows if r['above_ma20'] is not None]
        amt = [(iso(r['d']), float(r['amt_tril'])) for r in rows if r['amt_tril'] is not None]
        top5 = [(iso(r['d']), float(r['top5_pct'])) for r in rows if r['top5_pct'] is not None]
        adv_signs = {iso(r['d']): (1 if float(r['adv_pct']) >= 50.0 else -1) for r in rows if r['adv_pct'] is not None}
        adv_extras = {iso(r['d']): {'adv_pct': round(float(r['adv_pct']), 1)} for r in rows if r['adv_pct'] is not None}
        metrics = [
            score_series(ma20, key='cn_above_ma20', label='A股站上 MA20 占比', unit='%', source='本地 cn_a',
                         high_pct=0.90, low_pct=0.10, high_abs=80.0, low_abs=20.0, invert=True, labels=('过热', '冰点超卖', '中性')),
            score_series(amt, key='cn_turnover', label='全市场日成交额', unit='万亿', source='本地 cn_a',
                         high_pct=0.90, low_pct=0.15, labels=('放量活跃', '地量冷清', '常态'),
                         chart='volume_bar', signs=adv_signs, extras=adv_extras),
            score_series(top5, key='cn_crowd_top5', label='前 5% 成交拥挤度', unit='%', source='本地 cn_a',
                         high_pct=0.90, low_pct=0.15, labels=('高度抱团', '分散轮动', '常态')),
        ]
        return metrics, iso(rows[-1]['d'])

    def _xinwenlianbo_events(self, now_utc):
        now_cn = now_utc.astimezone(_SHANGHAI)
        expected_day = now_cn.date() if now_cn.time() >= time(20, 0) else (now_cn.date() - timedelta(days=1))
        expected_iso = expected_day.isoformat()
        latest = None
        if self.data is not None:
            try:
                ref = self.data.source('xinwenlianbo', 'records')
                if ref and ref.startswith('lake:'):
                    tbl = '"' + ref[5:].replace('"', '""') + '"'
                    rows = self.data.scan(SQLQuery(f'SELECT * FROM {tbl} ORDER BY date DESC LIMIT 1', ())).table.to_pylist()
                    if rows:
                        latest = rows[0]
            except Exception:
                pass
            if latest is None:
                root = getattr(self.data, 'root', None)
                if root is not None:
                    fp = Path(root) / 'source' / 'xinwenlianbo' / 'records.json'
                    if fp.is_file():
                        try:
                            data = json.loads(fp.read_text('utf-8'))
                            recs = sorted(data.get('records') or [], key=lambda r: str(r.get('date') or ''), reverse=True)
                            if recs:
                                latest = recs[0]
                        except Exception:
                            pass
        local_day = str((latest or {}).get('date') or '')[:10]
        # Fetch latest broadcast online whenever local cache is missing or behind today's 20:00 release.
        if not local_day or local_day < expected_iso:
            for offset in range(3):
                day = expected_day - timedelta(days=offset)
                day_iso = day.isoformat()
                if local_day and day_iso <= local_day:
                    break
                url = _XWLB_URL.format(ymd=day.strftime('%Y%m%d'))
                try:
                    fetched = self._http_get(url, key='xinwenlianbo', parser=lambda text, d=day_iso, u=url: parse_xinwenlianbo_html(text, d, u))
                except Exception:
                    fetched = None
                if fetched and fetched.get('articles'):
                    latest = fetched
                    break
        if not latest:
            return None, expected_iso, []
        latest_day = str(latest.get('date') or '')[:10] or None
        articles = latest.get('articles') or []
        if isinstance(articles, str):
            try:
                articles = json.loads(articles)
            except ValueError:
                articles = []
        url = latest.get('url')
        events, seen = [], set()
        for theme, words in _POLICY_THEMES:
            matched = [a for a in articles if any(w in (str(a.get('headline') or '') + str(a.get('content') or '')) for w in words)]
            if matched:
                head = str(matched[0].get('headline') or '').strip()
                seen.add(head)
                events.append({
                    'title': f'[{theme}] {head}',
                    'event': f'新闻联播 {latest_day or ""}'.strip(),
                    'outcome': f'命中 {len(matched)} 篇',
                    'prob': None, 'change_24h': None, 'volume_24h': len(matched), 'url': url,
                })
        # Fill remaining slots up to 8 with lead headlines so the user always sees the full latest broadcast.
        for a in articles:
            if len(events) >= 8:
                break
            head = str(a.get('headline') or '').strip()
            if not head or head in seen:
                continue
            seen.add(head)
            events.append({
                'title': f'[要闻] {head}',
                'event': f'新闻联播 {latest_day or ""}'.strip(),
                'outcome': f"第 {a.get('seq', len(events) + 1)} 条",
                'prob': None, 'change_24h': None, 'volume_24h': 1, 'url': url,
            })
        return latest_day, expected_iso, events

    def _china_pulse(self, now_utc):
        checked = now_utc.astimezone(_SHANGHAI).isoformat(timespec='seconds')
        res = self._run_parallel({
            'breadth': self._china_breadth_metrics,
            'news': lambda: self._xinwenlianbo_events(now_utc),
        })
        metrics, breadth_day = res['breadth']
        news_day, expected_news, news_events = res['news']
        avail = [m for m in metrics if m['available']]
        as_of = breadth_day or news_day
        news_lag = bool(news_day and news_day < expected_news)
        if not avail and not news_events:
            state, summary = 'unavailable', '本地 A 股日线与新闻联播数据尚未就绪'
        elif avail:
            ma = avail[0]
            hot = ma['level'] is not None and ma['level'] >= 80
            cold = ma['level'] is not None and ma['level'] <= 20
            state = 'signal' if (hot or cold) else 'clear'
            tag = '极端过热' if hot else ('冰点超卖' if cold else '温度中性')
            theme_cnt = sum(1 for e in news_events if not e['title'].startswith('[要闻]'))
            news_note = f" · 联播 {news_day}（{theme_cnt} 政策主题 / 共 {len(news_events)} 条）" if news_day else ' · 联播暂不可达'
            summary = f"{breadth_day} · 站上MA20 {ma['level']:.1f}%（{tag}）{news_note}"
        else:
            state, summary = 'clear', f'新闻联播 {news_day} · 共 {len(news_events)} 条要闻（A 股宽度暂缺）'
        card = dict(id='china_pulse', title='国内政策与 A 股温度', hint='A股宽度 · 拥挤度 · 新闻联播',
                    state=state, summary=summary, as_of=as_of, expected_as_of=expected_news, lagging=news_lag,
                    checked_at=checked, metrics=metrics, events=news_events,
                    note='合并本地 A 股全市场宽度（站上 MA20 占比、总成交额、前 5% 成交拥挤度）与每日新闻联播最新一期文字稿（每晚 20:00 后自动拉取最新期）。')
        return now_utc.timestamp() + (_LAG_TTL if news_lag else 1800.0), card

    def card(self, identity, *, force=False):
        if identity not in self.IDS:
            raise ValueError('unknown radar board id: ' + str(identity))
        now = datetime.now(timezone.utc)
        previous = self._card_cache.get(identity)
        if previous and not force and now.timestamp() < previous[0]:
            return previous[1]
        with self._locks[identity]:
            cached = self._card_cache.get(identity)
            if cached is not previous:
                return cached[1]
            build = getattr(self, '_' + identity)
            self._card_cache[identity] = result = build(now)
            return result[1]

    def board(self, *, identity=None, force=False):
        if identity is not None:
            return {'cards': [self.card(identity, force=force)], 'ids': list(self.IDS)}
        res = self._run_parallel({cid: (lambda c=cid: self.card(c, force=force)) for cid in self.IDS})
        return {'cards': [res[cid] for cid in self.IDS], 'ids': list(self.IDS)}

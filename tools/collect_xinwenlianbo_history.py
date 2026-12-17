"""Backfill Xinwen Lianbo into a backtest-ready daily Parquet series.

One row per broadcast day: full article list (JSON) + policy-theme hit counts
computed with the SAME keyword table the radar uses, so a backtest sees the
identical signal the live board shows. Incremental: existing dates are kept.

    python tools/collect_xinwenlianbo_history.py --start 2026-11-01 --end 2026-12-09
    python tools/collect_xinwenlianbo_history.py --start 2024-01-01 --end 2026-12-09 --workers 6

Output: data/source/xinwenlianbo/broadcast_daily.parquet (NOT under data/parquet/,
so DataStore._reconcile() never touches it).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from collect.macro import _POLICY_THEMES, parse_xinwenlianbo_html  # noqa: E402

OUT = ROOT / 'data' / 'source' / 'xinwenlianbo' / 'broadcast_daily.parquet'
URL = 'https://cn.govopendata.com/xinwenlianbo/{ymd}/'


def fetch_day(day: date):
    """Fetch + parse one broadcast. Returns a row dict or None on a real miss."""
    from collect.methods import session
    url = URL.format(ymd=day.strftime('%Y%m%d'))
    resp = session().get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=(3, 10))
    resp.raise_for_status()
    parsed = parse_xinwenlianbo_html(resp.text, day.isoformat(), url)
    if not parsed or not parsed.get('articles'):
        return None
    articles = parsed['articles']
    # Upstream pages sometimes embed an error block as a fake article while the
    # real broadcast is still present. Drop those noise sections before scoring.
    articles = [
        a for a in articles
        if not any(bad in str(a.get('headline') or '')
                   for bad in ('对不起', '网络原因', '无此页面'))
    ]
    if not articles:
        return None
    theme_hits = {theme: 0 for theme, _ in _POLICY_THEMES}  # stable 7-key schema
    for theme, words in _POLICY_THEMES:
        matched = sum(
            1 for a in articles
            if any(w in (str(a.get('headline') or '') + str(a.get('content') or '')) for w in words)
        )
        if matched:
            theme_hits[theme] = matched
    return {
        'date': day.isoformat(),
        'url': url,
        'n_articles': len(articles),
        'theme_hits': json.dumps(theme_hits, ensure_ascii=False),
        'n_themes': sum(1 for v in theme_hits.values() if v > 0),
        'headlines': json.dumps([a['headline'] for a in articles], ensure_ascii=False),
        'articles': json.dumps(articles, ensure_ascii=False),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--workers', type=int, default=5)
    args = ap.parse_args()

    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    days = []
    d = start
    while d <= end:
        days.append(d)
        d += timedelta(days=1)

    import pandas as pd
    existing = {}
    if OUT.exists():
        old = pd.read_parquet(OUT)
        existing = dict(zip(old['date'], old['articles']))
        print(f'existing rows: {len(existing)} (incremental)')

    todo = [d for d in days if d.isoformat() not in existing]
    print(f'window {start}..{end}: {len(days)} days, {len(todo)} to fetch, workers={args.workers}')

    rows = []
    failed = []
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(fetch_day, d): d for d in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            d = futs[fut]
            try:
                row = fut.result()
                if row:
                    rows.append(row)
                else:
                    failed.append(d.isoformat())
            except Exception as exc:
                failed.append(d.isoformat())
                if len(failed) <= 5:
                    print(f'  FAIL {d}: {type(exc).__name__} {str(exc)[:60]}')
            if i % 50 == 0:
                print(f'  {i}/{len(todo)} ... {time.perf_counter()-t0:.0f}s')

    # Keep ALL previously stored dates (including those outside this window),
    # then overlay freshly fetched rows. Incremental backfill must never shrink
    # the backtest series.
    if OUT.exists():
        base = pd.read_parquet(OUT)
        keep = base[~base['date'].isin({r['date'] for r in rows})]
        all_rows = pd.concat([keep, pd.DataFrame(rows)], ignore_index=True)
    else:
        all_rows = pd.DataFrame(rows)

    df = all_rows.drop_duplicates(subset='date').sort_values('date').reset_index(drop=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT, index=False)

    elapsed = time.perf_counter() - t0
    print(f'\nDONE in {elapsed:.1f}s | fetched={len(rows)} failed={len(failed)} total_rows={len(df)}')
    print(f'output: {OUT} ({OUT.stat().st_size/1024:.1f} KB)')
    print(f'date range: {df["date"].min()} .. {df["date"].max()}')
    if failed:
        print(f'failed dates ({len(failed)}): {failed[:20]}')


if __name__ == '__main__':
    main()

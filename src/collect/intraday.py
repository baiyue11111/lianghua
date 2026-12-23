"""Detect institutional ETF entry/exit footprints from daily + intraday flow.

A daily turnover surge alone cannot tell a state-team basket from retail
turnover, nor buying support from rally distribution: both lift volume.
Two orthogonal measurements resolve both questions cleanly:

1. *Timing residual* (intraday U-shape anomaly): state-team execution hits a
   short 15-minute window across multiple flagship broad-based ETFs at once,
   net of the normal U-shaped intraday curve (exempting opening/closing
   auctions).
2. *Signed order flow* (Bulk Volume Classification, Easley-López de Prado-
   O'Hara 2012, plus Chaikin Close-Location Value): classifies burst and daily
   volume into buyer-initiated (entry/support) vs seller-initiated
   (exit/distribution), then fuses daily + intraday evidence through a
   calibrated 3-class probability model (entry% / exit% / neutral%).

Pure calculation, no I/O: safe to import from both the runtime radar and local
strategy probes.
"""
from __future__ import annotations

from math import erf, exp, isfinite, sqrt, tanh

# 8 half-hour buckets of the A-share session, research-calibrated U shape.
U_SHAPE_8 = [.215, .140, .115, .090, .095, .100, .105, .155]

# Broad-based basket the radar watches (registry national_team rule).
WATCHLIST = (
    "sh.510300", "sh.510310", "sz.159919", "sh.510330", "sh.510050",
    "sh.510500", "sh.512500", "sh.512100", "sz.159845", "sh.588000",
    "sh.588080", "sz.159915",
)

_SQRT2 = sqrt(2.0)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _sigmoid(x: float) -> float:
    x = _clamp(x, -20.0, 20.0)
    return 1.0 / (1.0 + exp(-x))


def _bvc_polarity(ret: float, sigma: float) -> float:
    """Bulk Volume Classification polarity: 2 * Phi(ret / sigma) - 1 in [-1, 1]."""
    scale = max(sigma, 1e-4)
    return erf(ret / (scale * _SQRT2))


def clv(high: float | None, low: float | None, close: float | None) -> float:
    """Chaikin Close-Location Value in [-1, 1]: +1 close at high, -1 at low."""
    if high is None or low is None or close is None:
        return 0.0
    if not (isfinite(high) and isfinite(low) and isfinite(close)):
        return 0.0
    span = high - low
    if span <= 1e-9:
        return 0.0
    return _clamp((2.0 * close - high - low) / span, -1.0, 1.0)


def u_shape_buckets(count: int) -> list[float]:
    """Expand the 8-bucket U shape to `count` equal buckets, normalised to 1."""
    per_bucket = count // len(U_SHAPE_8)
    if per_bucket < 1:
        raise ValueError('bucket count must be a multiple of 8')
    per = [v / per_bucket for v in U_SHAPE_8 for _ in range(per_bucket)]
    total = sum(per)
    return [v / total for v in per]


def bucket_shares(amounts: list[float]) -> list[float]:
    total = sum(amounts)
    if total <= 0:
        return [0.0] * len(amounts)
    return [a / total for a in amounts]


def analyse(amounts: list[float], *, baseline: list[float] | None = None,
            window: int = 3, exempt_edges: int = 2,
            threshold: float = 0.10,
            opens: list[float | None] | None = None,
            highs: list[float | None] | None = None,
            lows: list[float | None] | None = None,
            closes: list[float | None] | None = None,
            volumes: list[float | None] | None = None) -> dict:
    """Return burst timing and directional BVC flow metrics for one session.

    `baseline` is the expected share per bucket (default: U shape). The first
    and last `exempt_edges` buckets are opening/closing auctions — structurally
    heavy, so a burst there is excluded rather than reported.
    """
    if not amounts or window < 1 or window > len(amounts):
        raise ValueError('invalid amounts or window')
    n = len(amounts)
    base = baseline or u_shape_buckets(n)
    if len(base) != n:
        raise ValueError('baseline length must match amounts')
    shares = bucket_shares(amounts)
    residual = [observed - expected for observed, expected in zip(shares, base)]
    inner = range(exempt_edges, n - exempt_edges - window + 1)
    best_start = max(inner, key=lambda i: sum(residual[i:i + window]), default=None)
    best = sum(residual[best_start:best_start + window]) if best_start is not None else 0.0
    raw_starts = range(n - window + 1)
    raw_start = max(raw_starts, key=lambda i: sum(shares[i:i + window]))

    out = {
        'total_amount': sum(amounts),
        'raw_window_share': sum(shares[raw_start:raw_start + window]),
        'raw_window_start': raw_start,
        'residual_window_share': round(best, 4),
        'residual_window_start': best_start,
        'burst': best >= threshold,
        'threshold': threshold,
        'window_buckets': window,
        'window_return': None,
        'day_return': None,
        'bvc_window': 0.0,
        'bvc_day': 0.0,
        'clv': 0.0,
        'flow_score': 0.0,
        'flow_direction': 'neutral',
        'bar_signs': [1] * n,
        'vwap': [None] * n,
    }
    if not closes or len(closes) != n:
        return out

    valid_c = [c for c in closes if c is not None and isfinite(c) and c > 0]
    if len(valid_c) < 2:
        return out

    # Per-bar open fallback: previous close -> current close.
    eff_open: list[float | None] = []
    prev_c: float | None = None
    for i in range(n):
        o_i = opens[i] if (opens and i < len(opens) and opens[i] is not None and isfinite(opens[i]) and opens[i] > 0) else None
        c_i = closes[i] if (closes[i] is not None and isfinite(closes[i]) and closes[i] > 0) else None
        eff_open.append(o_i if o_i is not None else (prev_c if prev_c is not None else c_i))
        if c_i is not None:
            prev_c = c_i

    # Per-bar return & A-share red/green sign (+1 red up/flat, -1 green down).
    bar_rets: list[float] = []
    bar_signs: list[int] = []
    prev_c = None
    for i in range(n):
        c_i, o_i = closes[i], eff_open[i]
        if c_i is not None and o_i is not None and o_i > 0:
            delta = c_i - o_i
            if abs(delta) <= 1e-9 and prev_c is not None and prev_c > 0:
                ret = (c_i - prev_c) / prev_c
                sign = 1 if c_i >= prev_c else -1
            else:
                ret = delta / o_i
                sign = 1 if delta >= 0 else -1
        else:
            ret, sign = 0.0, 1
        bar_rets.append(ret)
        bar_signs.append(sign)
        if c_i is not None and c_i > 0:
            prev_c = c_i

    # Session return volatility for BVC scaling (robust floor prevents divide-by-noise).
    mean_r = sum(bar_rets) / n
    var_r = sum((r - mean_r) ** 2 for r in bar_rets) / max(n - 1, 1)
    sigma = max(sqrt(var_r), 0.0012)

    # Cumulative session VWAP (exact amount/volume when volume available, else amount-weighted close).
    vwap: list[float | None] = []
    cum_amt = cum_vol = cum_pv = 0.0
    use_vol = bool(volumes and len(volumes) == n and any(v and v > 0 for v in volumes))
    for i in range(n):
        a_i = max(0.0, float(amounts[i]))
        c_i = closes[i]
        v_i = float(volumes[i]) if (use_vol and volumes[i] is not None and isfinite(volumes[i]) and volumes[i] > 0) else 0.0
        cum_amt += a_i
        if use_vol:
            cum_vol += v_i
            vwap.append(round(cum_amt / cum_vol, 4) if cum_vol > 0 else c_i)
        else:
            if c_i is not None and isfinite(c_i) and c_i > 0:
                cum_pv += a_i * c_i
            vwap.append(round(cum_pv / cum_amt, 4) if cum_amt > 0 and cum_pv > 0 else c_i)

    # BVC across whole session & inside burst window.
    def _weighted_bvc(indices) -> float:
        num = den = 0.0
        for idx in indices:
            w = max(0.0, float(amounts[idx]))
            num += w * _bvc_polarity(bar_rets[idx], sigma)
            den += w
        return num / den if den > 0 else 0.0

    bvc_day = _weighted_bvc(range(n))
    w_start = best_start if best_start is not None else raw_start
    w_end = min(n, w_start + window)
    bvc_win = _weighted_bvc(range(w_start, w_end))

    # Window price return (anchor just before burst window -> last bar of burst window).
    anchor_c = closes[w_start - 1] if (w_start > 0 and closes[w_start - 1] and closes[w_start - 1] > 0) else eff_open[w_start]
    end_c = closes[w_end - 1]
    win_ret = ((end_c - anchor_c) / anchor_c) if (anchor_c and end_c and anchor_c > 0) else 0.0

    first_p = eff_open[0] or valid_c[0]
    last_p = valid_c[-1]
    day_ret = (last_p - first_p) / first_p if first_p and first_p > 0 else 0.0

    hi_vals = [h for h in (highs or closes) if h is not None and isfinite(h) and h > 0]
    lo_vals = [l for l in (lows or closes) if l is not None and isfinite(l) and l > 0]
    sess_clv = clv(max(hi_vals) if hi_vals else None, min(lo_vals) if lo_vals else None, last_p)

    # Burst directional polarity: BVC inside burst (55%) + window return (30%) + session CLV (15%).
    flow = _clamp(0.55 * bvc_win + 0.30 * tanh(win_ret / 0.004) + 0.15 * sess_clv, -1.0, 1.0)
    direction = 'entry' if flow >= 0.12 else ('exit' if flow <= -0.12 else 'neutral')

    out.update({
        'window_return': round(win_ret, 5),
        'day_return': round(day_ret, 5),
        'bvc_window': round(bvc_win, 4),
        'bvc_day': round(bvc_day, 4),
        'clv': round(sess_clv, 4),
        'flow_score': round(flow, 4),
        'flow_direction': direction,
        'bar_signs': bar_signs,
        'vwap': vwap,
    })
    return out


def _sync_coherence(items: list[dict]) -> float:
    """Fraction of bursting ETFs whose burst starts cluster within a 45-min window."""
    starts = [int(it['window'][0]) for it in items if isinstance(it.get('window'), (list, tuple)) and it['window']]
    if len(starts) < 2:
        return 0.0
    # 9 five-minute buckets = 45 minutes.
    best = max(sum(1 for s in starts if abs(s - anchor) <= 9) for anchor in starts)
    return best / len(starts)


def score_national_team(daily: dict | None = None, intraday: dict | None = None,
                        *, min_breadth: int = 5) -> dict:
    """Fuse daily + intraday ETF evidence into calibrated Entry/Exit confidence (0-100%).

    Returns a probabilistic 3-class verdict:
      entry_confidence + exit_confidence + neutral_confidence == 100.
    """
    has_daily = isinstance(daily, dict) and bool(daily.get('scored') or daily.get('funds'))
    has_intra = isinstance(intraday, dict) and int(intraday.get('scored_count') or 0) > 0

    if not has_daily and not has_intra:
        return {
            'direction': 'neutral',
            'entry_confidence': 0,
            'exit_confidence': 0,
            'neutral_confidence': 100,
            'confidence': 0,
            'verdict_label': '数据不足，暂无法判定',
            'basis': 'none',
            'summary': '日线与分时均未就绪，尚不能给出进出场置信度。',
            'factors': [],
        }

    factors: list[dict] = []

    # 1. Daily presence & direction
    daily_act = 0.0
    daily_dir = 0.0
    daily_dir_available = False
    daily_detail = ''
    if has_daily:
        funds = list(daily.get('funds') or ())
        scored = max(int(daily.get('scored') or len(funds) or 1), 1)
        active_cnt = int(daily.get('active_count') or 0)
        # Soft breadth credit for near-threshold funds (>= 1.15x) avoids brittle cliff drops.
        soft_cnt = active_cnt + 0.35 * sum(
            1 for f in funds if not f.get('active') and float(f.get('ratio') or 0) >= 1.15
        )
        breadth_d = _clamp(soft_cnt / max(min_breadth, 1), 0.0, 1.0)
        tot_all = float(daily.get('total_all_amount') or sum(float(f.get('amount') or 0) for f in funds))
        base_all = float(daily.get('baseline_all_amount') or sum(float(f.get('baseline') or 0) for f in funds))
        basket_ratio = (tot_all / base_all) if base_all > 0 else 1.0
        ratio_score = _clamp((basket_ratio - 1.0) / 1.1, 0.0, 1.0)
        pcts = [float(f['year_pct']) for f in funds if f.get('year_pct') is not None]
        top_pct = max(pcts) if pcts else 0.5
        ext_score = _clamp((top_pct - 0.70) / 0.30, 0.0, 1.0)
        daily_act = 0.50 * breadth_d + 0.30 * ratio_score + 0.20 * ext_score

        # Daily directional flow (weighted by turnover across active funds, or full basket).
        dir_pool = [f for f in funds if f.get('active')] or funds
        num = den = 0.0
        for f in dir_pool:
            amt = max(float(f.get('amount') or 0), 0.0)
            f_clv = f.get('clv')
            f_intr = f.get('intraday_return')
            f_ret = f.get('return_pct')
            if f_clv is None and f_intr is None and f_ret is None:
                continue
            daily_dir_available = True
            c_part = float(f_clv or 0.0)
            i_part = tanh(float(f_intr or 0.0) / 0.012)
            r_part = tanh(float(f_ret or 0.0) / 0.018)
            # Counter-cyclical prior: Huijin tends to absorb deep drawdowns and trim sharp rallies.
            ret20 = float(f.get('ret_20d') or 0.0)
            prior = 0.0
            if ret20 <= -0.05 and c_part >= -0.05:
                prior = 0.14
            elif ret20 >= 0.08 and c_part <= 0.05:
                prior = -0.14
            score_f = _clamp(0.45 * c_part + 0.35 * i_part + 0.20 * r_part + prior, -1.0, 1.0)
            num += amt * score_f
            den += amt
        if den > 0:
            daily_dir = _clamp(num / den, -1.0, 1.0)

        daily_detail = f'{active_cnt}/{scored} 只放量 · 篮子 {basket_ratio:.2f}×（{tot_all / 1e8:.0f} 亿）'
        factors.append({'label': '日线量能与广度', 'score': round(daily_act * 100), 'detail': daily_detail})

    # 2. Intraday presence & direction
    intra_act = 0.0
    intra_dir = 0.0
    intra_dir_available = False
    intra_detail = ''
    if has_intra:
        items = list(intraday.get('items') or ())
        scored_i = max(int(intraday.get('scored_count') or 1), 1)
        burst_cnt = int(intraday.get('burst_count') if intraday.get('burst_count') is not None else len(items))
        mb_i = max(int(intraday.get('min_breadth') or min_breadth or 5), 1)
        breadth_i = _clamp(burst_cnt / mb_i, 0.0, 1.0)
        shares = [float(it.get('residual_share') or 0) for it in items if it.get('residual_share') is not None]
        intensity = _clamp((sum(shares) / len(shares)) / 0.25, 0.0, 1.0) if shares else (0.55 if burst_cnt >= mb_i else 0.0)
        sync = _sync_coherence(items)
        intra_act = 0.55 * breadth_i + 0.25 * intensity + 0.20 * sync

        num = den = 0.0
        for it in items:
            fs = it.get('flow_score')
            if fs is None:
                continue
            intra_dir_available = True
            w = max(float(it.get('amount') or 1.0), 1.0)
            num += w * float(fs)
            den += w
        if den > 0:
            intra_dir = _clamp(num / den, -1.0, 1.0)

        sync_txt = f' · 时段共振 {sync * 100:.0f}%' if len(items) >= 2 else ''
        intra_detail = f'{burst_cnt}/{scored_i} 只分时集中{sync_txt}'
        factors.append({'label': '分时脉冲与共振', 'score': round(intra_act * 100), 'detail': intra_detail})

    # 3. Fuse activity probability P(active)
    if has_daily and has_intra:
        basis = 'daily+intraday'
        raw = 0.42 * daily_act + 0.58 * intra_act
        if daily_act >= 0.45 and intra_act >= 0.45:
            raw = min(1.0, raw + 0.14)
        p_active = (0.96 * _sigmoid(5.2 * (raw - 0.40))) if raw > 0.05 else 0.04 * (raw / 0.05)
    elif has_intra:
        basis = 'intraday'
        p_active = (0.82 * _sigmoid(5.0 * (intra_act - 0.42))) if intra_act > 0.05 else 0.04 * (intra_act / 0.05)
    else:
        basis = 'daily'
        p_active = (0.72 * _sigmoid(5.0 * (daily_act - 0.46))) if daily_act > 0.05 else 0.04 * (daily_act / 0.05)

    # 4. Fuse directional polarity D in [-1, 1]
    if intra_dir_available and daily_dir_available:
        polarity = _clamp(0.30 * daily_dir + 0.70 * intra_dir, -1.0, 1.0)
    elif intra_dir_available:
        polarity = intra_dir
    elif daily_dir_available:
        polarity = daily_dir
    else:
        # Pure amount-only fixtures (no OHLC): slight positive prior matching historical buy bias,
        # but never exceeds moderate split so missing price data stays honest.
        polarity = 0.25 if p_active >= 0.4 else 0.0

    dir_tag = '偏买盘承接' if polarity >= 0.12 else ('偏卖盘派发' if polarity <= -0.12 else '多空均衡')
    factors.append({
        'label': 'BVC 量价方向',
        'score': round((polarity + 1.0) * 50),
        'detail': f'{dir_tag}（净流向 {polarity:+.2f}）',
    })

    # 5. Calibrated 3-class probabilities
    p_entry_cond = _sigmoid(3.2 * polarity)
    entry_conf = int(round(100.0 * p_active * p_entry_cond))
    exit_conf = int(round(100.0 * p_active * (1.0 - p_entry_cond)))
    if entry_conf + exit_conf > 100:
        if entry_conf >= exit_conf:
            entry_conf = 100 - exit_conf
        else:
            exit_conf = 100 - entry_conf
    neutral_conf = max(0, 100 - entry_conf - exit_conf)

    # 6. Clear human-readable verdict (directional verdict requires clear polarity >= 0.15)
    if polarity >= 0.15 and entry_conf >= 48 and entry_conf >= exit_conf + 15:
        direction = 'entry'
        confidence = entry_conf
        verdict_label = f'高确信度 · 国家队进场（{entry_conf}%）' if entry_conf >= 70 else f'疑似国家队进场（{entry_conf}%）'
    elif polarity <= -0.15 and exit_conf >= 48 and exit_conf >= entry_conf + 15:
        direction = 'exit'
        confidence = exit_conf
        verdict_label = f'高确信度 · 国家队离场（{exit_conf}%）' if exit_conf >= 70 else f'疑似国家队离场（{exit_conf}%）'
    elif entry_conf + exit_conf >= 55:
        direction = 'neutral'
        confidence = max(entry_conf, exit_conf)
        verdict_label = f'大资金放量调仓/分歧（买 {entry_conf}% · 卖 {exit_conf}%）'
    else:
        direction = 'neutral'
        confidence = neutral_conf
        verdict_label = f'无显著进出场迹象（观望 {neutral_conf}%）'

    basis_note = '日线+分时综合' if basis == 'daily+intraday' else ('仅日线初判' if basis == 'daily' else '仅分时判定')
    parts = [p for p in (daily_detail, intra_detail, f'量价{dir_tag}') if p]
    summary = f'{verdict_label} · {basis_note}：' + '；'.join(parts)

    return {
        'direction': direction,
        'entry_confidence': entry_conf,
        'exit_confidence': exit_conf,
        'neutral_confidence': neutral_conf,
        'confidence': confidence,
        'verdict_label': verdict_label,
        'basis': basis,
        'polarity': round(polarity, 4),
        'summary': summary,
        'factors': factors,
    }

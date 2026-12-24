"""Detect institutional ETF entry (impulse rescue) vs exit (rectangular TWAP plateau).

Core domain & signal-processing insight for China's National Team (Central Huijin):
  1. Never infer buy vs sell from daily price color alone! During panic selloffs
     (-2% ~ -4%), the National Team absorbs liquidity with sharp *impulse spikes*
     (1-3 days of extreme turnover + afternoon 15-min multi-ETF sweeps). Daily
     close is often negative even while primary-market shares surge (+50~70亿份).
  2. National Team exits rarely dump in one day; instead they follow an
     Almgren-Chriss / TWAP uniform liquidation schedule across 1-4+ weeks,
     leaving a *rectangular boxcar plateau* in daily turnover: sustained elevation
     above the pre-regime CFAR guard-band baseline ([t-65, t-15]) with low
     day-to-day coefficient of variation (flat top, CV <= 0.35) while prices sit
     at neutral/elevated levels and ETF shares steadily shrink.
  3. When official exchange primary-market ETF share deltas (SSE TOT_VOL) are
     available post-close, net creation (+shares) vs net redemption (-shares)
     provides direct ledger confirmation alongside waveform & intraday evidence.

Pure calculation, no I/O: safe to import from both runtime radar and strategies.
"""
from __future__ import annotations

from math import exp, isfinite, sqrt
from statistics import median

# 8 half-hour buckets of the A-share session, research-calibrated U shape.
U_SHAPE_8 = [.215, .140, .115, .090, .095, .100, .105, .155]

# Broad-based basket the radar watches (registry national_team rule).
WATCHLIST = (
    "sh.510300", "sh.510310", "sz.159919", "sh.510330", "sh.510050",
    "sh.510500", "sh.512500", "sh.512100", "sz.159845", "sh.588000",
    "sh.588080", "sz.159915",
)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else (hi if value > hi else value)


def _sigmoid(x: float) -> float:
    x = _clamp(x, -20.0, 20.0)
    return 1.0 / (1.0 + exp(-x))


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
    """Return burst timing, chart bar signs, VWAP, and intraday concentration metrics."""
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
        'afternoon_burst': bool(best >= threshold and best_start is not None and best_start >= n // 2),
        'bar_signs': [1] * n,
        'vwap': [None] * n,
    }
    if not closes or len(closes) != n:
        return out

    valid_c = [c for c in closes if c is not None and isfinite(c) and c > 0]
    if len(valid_c) < 2:
        return out

    # Standard A-share red/green bar signs (+1 close>=open, -1 close<open) & session VWAP.
    eff_open: list[float | None] = []
    bar_signs: list[int] = []
    prev_c: float | None = None
    for i in range(n):
        o_i = opens[i] if (opens and i < len(opens) and opens[i] is not None and isfinite(opens[i]) and opens[i] > 0) else None
        c_i = closes[i] if (closes[i] is not None and isfinite(closes[i]) and closes[i] > 0) else None
        ref_o = o_i if o_i is not None else (prev_c if prev_c is not None else c_i)
        eff_open.append(ref_o)
        if c_i is not None and ref_o is not None:
            delta = c_i - ref_o
            if abs(delta) <= 1e-9 and prev_c is not None:
                bar_signs.append(1 if c_i >= prev_c else -1)
            else:
                bar_signs.append(1 if delta >= 0 else -1)
        else:
            bar_signs.append(1)
        if c_i is not None:
            prev_c = c_i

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

    w_start = best_start if best_start is not None else raw_start
    w_end = min(n, w_start + window)
    anchor_c = closes[w_start - 1] if (w_start > 0 and closes[w_start - 1] and closes[w_start - 1] > 0) else eff_open[w_start]
    end_c = closes[w_end - 1]
    win_ret = ((end_c - anchor_c) / anchor_c) if (anchor_c and end_c and anchor_c > 0) else 0.0
    first_p = eff_open[0] or valid_c[0]
    day_ret = (valid_c[-1] - first_p) / first_p if first_p and first_p > 0 else 0.0

    out.update({
        'window_return': round(win_ret, 5),
        'day_return': round(day_ret, 5),
        'bar_signs': bar_signs,
        'vwap': vwap,
    })
    return out


def compute_waveform_regimes(amounts: list[float], *, window: int = 10,
                             guard: int = 12, ref_window: int = 50,
                             elev_mult: float = 1.30) -> list[dict]:
    """Classify each chronological day's turnover waveform via CFAR guard-band CUSUM.

    Separates:
      - *impulse*: sharp isolated spike above recent median (high CV, short persistence)
      - *plateau*: rectangular multi-day elevated boxcar above the pre-regime guard
        baseline (high 10d persistence >= 70%, low CV <= 0.38, consecutive CUSUM run)
      - *normal*: ordinary ambient turnover
    """
    n = len(amounts)
    out: list[dict] = []
    streak = 0
    for i in range(n):
        amt = max(0.0, float(amounts[i]))
        # CFAR guard-band baseline: excludes [i-guard .. i-1] so a multi-week
        # rectangular plateau never inflates its own noise floor.
        ref_end = max(1, i - guard)
        ref_start = max(0, ref_end - ref_window)
        ref_slice = [a for a in amounts[ref_start:ref_end] if a > 0]
        if len(ref_slice) < 5:
            ref_slice = [a for a in amounts[max(0, i - 21):max(1, i)] if a > 0] or [amt or 1.0]
        guard_base = float(median(ref_slice))

        recent_slice = [a for a in amounts[max(0, i - 21):max(1, i)] if a > 0] or [guard_base]
        recent_base = float(median(recent_slice))

        win = [max(0.0, float(x)) for x in amounts[max(0, i - window + 1):i + 1]]
        mean_w = sum(win) / len(win) if win else 0.0
        med_w = float(median(win)) if win else 0.0
        max_w = max(win) if win else 0.0
        if len(win) >= 5 and mean_w > 0:
            var_w = sum((x - mean_w) ** 2 for x in win) / max(len(win) - 1, 1)
            cv_w = sqrt(var_w) / mean_w
        else:
            cv_w = 1.0

        prev5 = [a for a in amounts[max(0, i - 5):i] if a > 0]
        prev5_med = float(median(prev5)) if prev5 else recent_base
        prev1 = float(amounts[i - 1]) if i > 0 and amounts[i - 1] > 0 else recent_base

        elev_ratio = sum(1 for x in win if x >= guard_base * elev_mult) / max(len(win), 1)
        plateau_ratio = mean_w / guard_base if guard_base > 0 else 1.0
        spike_ratio = amt / recent_base if recent_base > 0 else 1.0
        jump_5d = amt / prev5_med if prev5_med > 0 else 1.0
        jump_1d = amt / prev1 if prev1 > 0 else 1.0
        peak_flatness = (max_w / med_w) if med_w > 0 else 9.9
        # A genuine rectangular plateau is elevated vs pre-regime AND NOT cooling down from a bigger spike wave.
        not_cooling = mean_w >= recent_base * 0.88

        if amt >= guard_base * elev_mult and jump_1d < 1.85:
            streak += 1
        elif streak > 0 and amt >= guard_base * 1.05 and elev_ratio >= 0.7 and jump_1d < 1.85:
            streak += 1
        else:
            streak = 0

        # Impulse score (0..1): sharp short-term jump above prior 5d/20d or previous day.
        sharp_mag = max(
            _clamp((spike_ratio - 1.35) / 1.25, 0.0, 1.0),
            _clamp((jump_5d - 1.40) / 1.10, 0.0, 1.0),
            _clamp((jump_1d - 1.55) / 1.05, 0.0, 1.0),
        )
        impulse_score = round(sharp_mag, 4)

        # Plateau score (0..1): high 10d persistence + flat rectangular top (low CV & no needle spike) + sustained run.
        is_flat_box = len(win) >= 6 and cv_w <= 0.34 and peak_flatness <= 1.65 and not_cooling and jump_5d < 1.45
        if is_flat_box:
            persist_s = _clamp((elev_ratio - 0.55) / 0.35, 0.0, 1.0)
            flat_s = _clamp((0.38 - cv_w) / 0.20, 0.0, 1.0)
            level_s = _clamp((plateau_ratio - 1.30) / 0.90, 0.0, 1.0)
            run_s = _clamp((streak - 4) / 6.0, 0.0, 1.0)
            plateau_score = round(persist_s * (0.45 * flat_s + 0.30 * level_s + 0.25 * run_s), 4)
        else:
            plateau_score = 0.0

        # A sharp jump day (impulse) is NEVER misclassified as a flat rectangular plateau.
        if impulse_score >= 0.32 and (jump_5d >= 1.45 or jump_1d >= 1.60 or spike_ratio >= 1.50):
            waveform = 'impulse'
        elif plateau_score >= 0.45 and streak >= 6:
            waveform = 'plateau'
        elif impulse_score >= 0.35:
            waveform = 'impulse'
        else:
            waveform = 'normal'

        out.append({
            'waveform': waveform,
            'guard_baseline': round(guard_base, 2),
            'plateau_ratio': round(plateau_ratio, 3),
            'spike_ratio': round(spike_ratio, 3),
            'elev_10d': round(elev_ratio, 3),
            'cv_10d': round(cv_w, 3),
            'plateau_days': streak,
            'plateau_score': plateau_score,
            'impulse_score': impulse_score,
        })
    return out


def _sync_coherence(items: list[dict]) -> float:
    """Fraction of bursting ETFs whose burst starts cluster within a 45-min window."""
    starts = [int(it['window'][0]) for it in items if isinstance(it.get('window'), (list, tuple)) and it['window']]
    if len(starts) < 2:
        return 0.0
    best = max(sum(1 for s in starts if abs(s - anchor) <= 9) for anchor in starts)
    return best / len(starts)


def score_national_team(daily: dict | None = None, intraday: dict | None = None,
                        shares: dict | None = None, *, min_breadth: int = 5) -> dict:
    """Fuse Waveform (Impulse vs Rectangular Plateau) + Intraday + Official ETF Shares.

    Returns calibrated 3-class probabilities:
      entry_confidence + exit_confidence + neutral_confidence == 100.
    """
    has_daily = isinstance(daily, dict) and bool(daily.get('scored') or daily.get('funds'))
    has_intra = isinstance(intraday, dict) and int(intraday.get('scored_count') or 0) > 0
    has_shares = isinstance(shares, dict) and (shares.get('delta_1d_yi') is not None or shares.get('delta_5d_yi') is not None)

    if not has_daily and not has_intra and not has_shares:
        return {
            'direction': 'neutral',
            'waveform': 'normal',
            'entry_confidence': 0,
            'exit_confidence': 0,
            'neutral_confidence': 100,
            'confidence': 0,
            'verdict_label': '数据不足，暂无法判定',
            'basis': 'none',
            'summary': '日线、分时与份额数据均未就绪，尚不能给出进出场置信度。',
            'factors': [],
        }

    factors: list[dict] = []
    entry_ev = 0.0
    exit_ev = 0.0
    waveform = 'normal'

    # 1. Daily waveform + breadth + market regime context (NEVER treat down-day surge as exit!)
    daily_note = ''
    if has_daily:
        funds = list(daily.get('funds') or ())
        scored = max(int(daily.get('scored') or len(funds) or 1), 1)
        active_cnt = int(daily.get('active_count') or 0)
        soft_cnt = active_cnt + 0.35 * sum(
            1 for f in funds if not f.get('active') and float(f.get('ratio') or 0) >= 1.15
        )
        breadth_d = _clamp(soft_cnt / max(min_breadth, 1), 0.0, 1.0)
        tot_all = float(daily.get('total_all_amount') or sum(float(f.get('amount') or 0) for f in funds))
        base_all = float(daily.get('baseline_all_amount') or sum(float(f.get('baseline') or 0) for f in funds))
        basket_ratio = (tot_all / base_all) if base_all > 0 else 1.0
        pcts = [float(f['year_pct']) for f in funds if f.get('year_pct') is not None]
        top_pct = max(pcts) if pcts else 0.5

        wf = daily.get('waveform_info') if isinstance(daily.get('waveform_info'), dict) else {}
        waveform = str(wf.get('waveform') or ('impulse' if active_cnt >= min_breadth else 'normal'))
        p_score = float(wf.get('plateau_score') or 0.0)
        i_score = float(wf.get('impulse_score') or _clamp((basket_ratio - 1.25) / 1.2, 0.0, 1.0))
        cv_10d = wf.get('cv_10d')
        elev_10d = wf.get('elev_10d')
        p_days = int(wf.get('plateau_days') or 0)
        p_ratio = float(wf.get('plateau_ratio') or basket_ratio)

        # Market position / pullback context:
        #   - Down day / 20d pullback + volume spike = classic National Team rescue buying!
        #   - Elevated / positive 20d trend + rectangular plateau = classic National Team TWAP exit!
        basket_ret = daily.get('basket_return')
        ret20_vals = [float(f['ret_20d']) for f in funds if f.get('ret_20d') is not None]
        avg_ret20 = (sum(ret20_vals) / len(ret20_vals)) if ret20_vals else 0.0
        dip_context = 1.0 if (basket_ret is not None and basket_ret <= -0.008) or avg_ret20 <= -0.03 else 0.65
        high_context = 1.0 if avg_ret20 >= 0.02 else (0.70 if avg_ret20 >= -0.02 else 0.25)

        # Entry daily evidence: sharp impulse spike + multi-ETF breadth (boosted on dips, NEVER inverted on dips!).
        spike_mag = _clamp((basket_ratio - 1.15) / 1.15, 0.0, 1.0)
        ext_mag = _clamp((top_pct - 0.72) / 0.28, 0.0, 1.0)
        daily_entry = (0.45 * breadth_d + 0.35 * max(i_score, spike_mag) + 0.20 * ext_mag) * (0.85 + 0.15 * dip_context)
        # If the waveform is a pure low-CV multi-week rectangle (not a spike), dampen impulse entry.
        if waveform == 'plateau' and i_score < 0.45:
            daily_entry *= 0.45

        # Exit daily evidence: rectangular multi-day plateau (high persistence + flat top + non-panic regime).
        daily_exit = p_score * high_context

        entry_ev += 0.42 * daily_entry
        exit_ev += 0.50 * daily_exit

        if waveform == 'plateau':
            daily_note = f'矩形平台（连续 {p_days} 日 · 均量 {p_ratio:.2f}× · CV {cv_10d:.2f}）'
            wf_score = round(p_score * 100)
        elif waveform == 'impulse' or active_cnt >= min_breadth:
            ctx = '下跌日放量托底' if (basket_ret is not None and basket_ret <= -0.008) else '同步脉冲放量'
            daily_note = f'尖峰脉冲（{ctx} · {active_cnt}/{scored} 只 · {basket_ratio:.2f}×）'
            wf_score = round(daily_entry * 100)
        else:
            daily_note = f'常态波动（{active_cnt}/{scored} 只放量 · {basket_ratio:.2f}×）'
            wf_score = round(max(daily_entry, daily_exit) * 100)
        factors.append({'label': '成交量形态', 'score': wf_score, 'detail': daily_note})

    # 2. Intraday 5-min burst signature (concentrated 15-min sweeps = rescue buying; uniform TWAP = plateau exit)
    intra_note = ''
    if has_intra:
        items = list(intraday.get('items') or ())
        scored_i = max(int(intraday.get('scored_count') or 1), 1)
        burst_cnt = int(intraday.get('burst_count') if intraday.get('burst_count') is not None else len(items))
        mb_i = max(int(intraday.get('min_breadth') or min_breadth or 5), 1)
        breadth_i = _clamp(burst_cnt / mb_i, 0.0, 1.0)
        shares_r = [float(it.get('residual_share') or 0) for it in items if it.get('residual_share') is not None]
        intensity = _clamp((sum(shares_r) / len(shares_r)) / 0.25, 0.0, 1.0) if shares_r else (0.55 if burst_cnt >= mb_i else 0.0)
        sync = _sync_coherence(items)
        afternoon = sum(1 for it in items if it.get('afternoon_burst')) / max(len(items), 1) if items else 0.0
        intra_burst = 0.50 * breadth_i + 0.25 * intensity + 0.15 * sync + 0.10 * afternoon

        # Concentrated 15-min afternoon sweeps across 5+ flagship ETFs are the signature of rescue buying.
        # Conversely, a daily rectangular plateau with NO intraday panic spikes (uniform TWAP) reinforces exit.
        if waveform == 'plateau' and burst_cnt <= 2:
            exit_ev += 0.22
            intra_note = f'分时均匀无急拉（{burst_cnt}/{scored_i} 只集中 · 符合 TWAP 匀速派发）'
        else:
            entry_ev += 0.38 * intra_burst
            sync_txt = f' · 共振 {sync * 100:.0f}%' if len(items) >= 2 else ''
            intra_note = f'{burst_cnt}/{scored_i} 只分时集中{sync_txt}'
        factors.append({'label': '分时脉冲与共振', 'score': round(intra_burst * 100), 'detail': intra_note})

    # 3. Official SSE primary-market ETF share creation / redemption ground truth (when available)
    share_note = ''
    if has_shares:
        d1 = shares.get('delta_1d_yi')  # 亿份 (single day)
        d5 = shares.get('delta_5d_yi')  # 亿份 (5-day cumulative)
        rmb1 = shares.get('est_rmb_1d_yi')  # 亿元 (optional)
        # Positive creation (+shares) = direct buying confirmation; negative redemption (-shares) = direct exit confirmation!
        s1_buy = _clamp((float(d1) - 8.0) / 35.0, 0.0, 1.0) if d1 is not None else 0.0
        s5_buy = _clamp((float(d5) - 20.0) / 80.0, 0.0, 1.0) if d5 is not None else 0.0
        s1_sell = _clamp((-float(d1) - 8.0) / 35.0, 0.0, 1.0) if d1 is not None else 0.0
        s5_sell = _clamp((-float(d5) - 20.0) / 80.0, 0.0, 1.0) if d5 is not None else 0.0

        share_buy = max(s1_buy, 0.85 * s5_buy)
        share_sell = max(s1_sell, 0.85 * s5_sell)

        if share_buy >= 0.20:
            entry_ev += 0.45 * share_buy
            exit_ev *= max(0.15, 1.0 - 0.85 * share_buy)
        if share_sell >= 0.20:
            exit_ev += 0.48 * share_sell
            entry_ev *= max(0.15, 1.0 - 0.85 * share_sell)

        parts = []
        if d1 is not None:
            rmb_txt = f'（约 {rmb1:+.0f} 亿）' if rmb1 is not None else ''
            parts.append(f'当日 {d1:+.1f} 亿份{rmb_txt}')
        if d5 is not None:
            parts.append(f'近 5 日 {d5:+.1f} 亿份')
        share_note = '沪市宽基份额 ' + ' · '.join(parts)
        factors.append({'label': '交易所份额核验', 'score': round(max(share_buy, share_sell) * 100), 'detail': share_note})

    # 4. Calibrate into coherent 3-class probabilities (entry + exit + neutral == 100)
    basis_parts = [k for k, ok in (('daily', has_daily), ('intraday', has_intra), ('shares', has_shares)) if ok]
    basis = '+'.join(basis_parts)
    # Honest confidence ceiling scales with evidence completeness (daily-only <= 74%, full <= 96%).
    cap = 0.96 if has_shares else (0.90 if (has_daily and has_intra) else 0.74)

    p_entry_raw = cap * _sigmoid(5.4 * (entry_ev - 0.36)) if entry_ev > 0.06 else 0.04 * (entry_ev / 0.06)
    p_exit_raw = cap * _sigmoid(5.4 * (exit_ev - 0.34)) if exit_ev > 0.06 else 0.04 * (exit_ev / 0.06)

    # Soft normalize if both raw probs sum above cap so probabilities stay coherent.
    total_raw = p_entry_raw + p_exit_raw
    if total_raw > cap:
        scale = cap / total_raw
        p_entry_raw *= scale
        p_exit_raw *= scale

    entry_conf = int(round(100.0 * p_entry_raw))
    exit_conf = int(round(100.0 * p_exit_raw))
    if entry_conf + exit_conf > 100:
        if entry_conf >= exit_conf:
            entry_conf = 100 - exit_conf
        else:
            exit_conf = 100 - entry_conf
    neutral_conf = max(0, 100 - entry_conf - exit_conf)

    # 5. Clear human-readable verdict
    if entry_conf >= 45 and entry_conf >= exit_conf + 15:
        direction = 'entry'
        confidence = entry_conf
        verdict_label = f'高确信度 · 国家队进场（{entry_conf}%）' if entry_conf >= 70 else f'疑似国家队进场（{entry_conf}%）'
    elif exit_conf >= 45 and exit_conf >= entry_conf + 15:
        direction = 'exit'
        confidence = exit_conf
        verdict_label = f'高确信度 · 国家队离场（{exit_conf}%）' if exit_conf >= 70 else f'疑似国家队离场（{exit_conf}%）'
    elif entry_conf + exit_conf >= 55:
        direction = 'neutral'
        confidence = max(entry_conf, exit_conf)
        verdict_label = f'多空换手/调仓信号混合（进 {entry_conf}% · 离 {exit_conf}%）'
    else:
        direction = 'neutral'
        confidence = neutral_conf
        verdict_label = f'无显著进出场迹象（观望 {neutral_conf}%）'

    basis_cn = {
        'daily+intraday+shares': '日线形态+分时+交易所份额',
        'daily+shares': '日线形态+交易所份额',
        'daily+intraday': '日线形态+分时',
        'daily': '仅日线形态初判',
        'intraday': '仅分时判定',
        'shares': '交易所份额判定',
        'intraday+shares': '分时+交易所份额',
    }.get(basis, basis)
    details = [p for p in (daily_note, intra_note, share_note) if p]
    summary = f'{verdict_label} · {basis_cn}：' + '；'.join(details)

    return {
        'direction': direction,
        'waveform': waveform,
        'entry_confidence': entry_conf,
        'exit_confidence': exit_conf,
        'neutral_confidence': neutral_conf,
        'confidence': confidence,
        'verdict_label': verdict_label,
        'basis': basis,
        'summary': summary,
        'factors': factors,
    }

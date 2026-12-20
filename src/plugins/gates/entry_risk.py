"""Stage 2 插件：任意日入场与最长水下解套门禁（防范“买在历史高点”的起始点敏感性）。"""

from __future__ import annotations

ID = "entry_risk"
NAME = "入场择时与水下风险"
PHASE = "post"
ORDER = 45

_HORIZON_LABELS = {"63": "3个月(63日)", "126": "6个月(126日)", "252": "1年(252日)"}


def run(ctx) -> dict:
    report = ctx.validation_report or {}
    stab = report.get("stability") or {}
    er = stab.get("entry_risk")
    if not isinstance(er, dict) or not er.get("horizons"):
        return {
            "status": "warn",
            "summary": "观测区间不足，无法评估任意日入场与水下解套风险",
            "details": ["需至少 63 个交易日的逐日净值以计算入场胜率与水下周期。"],
        }

    max_uw = int(er.get("max_underwater_days") or 0)
    span = er.get("max_underwater_span")
    recovered = er.get("recovered", True)
    horizons = er.get("horizons") or {}

    details = []
    if span and len(span) == 2:
        rec_txt = "已解套" if recovered else "截至期末尚未解套"
        details.append(f"最长水下解套：{max_uw} 个交易日（{span[0]} ~ {span[1]}，{rec_txt}）")
    else:
        details.append(f"最长水下解套：{max_uw} 个交易日")

    for key in ("63", "126", "252"):
        h = horizons.get(key)
        if not h:
            continue
        lbl = _HORIZON_LABELS.get(key, f"{key}日")
        details.append(
            f"任意日买入持有{lbl}（n={h['samples']}）："
            f"胜率 {h['win_rate'] * 100:.1f}% · 中位 {h['median'] * 100:+.1f}% · "
            f"最差5% {h['p05'] * 100:+.1f}% · 极端最差 {h['min'] * 100:+.1f}%"
        )

    h252 = horizons.get("252")
    if h252:
        summary = (
            f"最长水下 {max_uw} 日 · 持1年胜率 {h252['win_rate'] * 100:.0f}% · "
            f"最差5% {h252['p05'] * 100:+.1f}%"
        )
    else:
        h_last = next(reversed(horizons.values()))
        summary = (
            f"最长水下 {max_uw} 日 · 持{h_last['days']}日胜率 {h_last['win_rate'] * 100:.0f}% · "
            f"最差5% {h_last['p05'] * 100:+.1f}%"
        )

    if max_uw > 504 or (h252 and (h252["win_rate"] < 0.55 or h252["p05"] < -0.30)):
        return {"status": "fail", "summary": summary, "details": details}
    if max_uw > 315 or (h252 and (h252["win_rate"] < 0.70 or h252["p05"] < -0.20)):
        return {"status": "warn", "summary": summary, "details": details}
    return {"status": "pass", "summary": summary, "details": details}

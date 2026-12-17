"""Stage 2 插件：年度与滚动夏普稳定性门禁。"""

from __future__ import annotations

ID = "stability"
NAME = "跨年稳定性"
PHASE = "post"
ORDER = 40


def run(ctx) -> dict:
    report = ctx.validation_report
    stab = report.get("stability") if report else None
    if not stab or not stab.get("years"):
        reason = (report or {}).get("stability_reason") or "观测区间不足，无法按年检验"
        return {"status": "warn", "summary": reason, "details": []}
    years = stab["years"]
    pos = stab["positive_years"]
    total = len(years)
    worst = stab.get("worst_year")
    rolling = stab.get("rolling_sharpe") or {}
    details = [
        f"{y['year']}年：收益 {y['return'] * 100:+.1f}%"
        + (f"，年化夏普 {y['sharpe']:.2f}" if y.get("sharpe") is not None else "")
        for y in years
    ]
    if rolling.get("median") is not None:
        details.append(f"滚动 252 日夏普：中位 {rolling['median']:.2f} / 最低 {rolling['min']:.2f}")
    worst_txt = f"最差 {worst['year']}年 {worst['return'] * 100:+.1f}%" if worst else ""
    summary = f"正收益 {pos}/{total} 年" + (f" · {worst_txt}" if worst_txt else "")

    ratio = pos / total
    if ratio < 0.5 or (worst and worst["return"] < -0.35):
        return {"status": "fail", "summary": summary, "details": details}
    if ratio < 0.65 or (worst and worst["return"] < -0.20):
        return {"status": "warn", "summary": summary, "details": details}
    return {"status": "pass", "summary": summary, "details": details}

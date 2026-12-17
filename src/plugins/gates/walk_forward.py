"""Stage 2 插件：滚动步进样本外门禁（Walk-Forward OOS，与实盘自动对账共用同一套标准）。"""

from __future__ import annotations

ID = "walk_forward"
NAME = "步进样本外（Walk-Forward）"
PHASE = "post"
ORDER = 25


def run(ctx) -> dict:
    report = ctx.validation_report or {}
    wf = report.get("walk_forward")
    if not isinstance(wf, dict):
        return {
            "status": "warn",
            "summary": "回测周期不足，无法执行步进样本外验证",
            "details": ["需至少 315 个交易日（约 1.5 年）的逐日净值才能划分样本内/样本外窗口。"],
        }

    is_sr = wf.get("is_sharpe")
    oos_sr = wf.get("oos_sharpe")
    wfe = wf.get("wfe")
    oos_ret = wf.get("oos_return")
    ndq = wf.get("nasdaq_oos")
    beats = wf.get("beats_nasdaq", True)
    span = wf.get("span") or []
    stitched = wf.get("stitched_intervals", 1)

    details = []
    if len(span) == 2:
        prefix = f"（已自动拼接 {stitched} 段完整周期）" if stitched > 1 else ""
        details.append(f"样本外区间：{span[0]} ~ {span[1]}{prefix}")
    if is_sr is not None and oos_sr is not None:
        details.append(f"样本内夏普 {is_sr:.2f}（门槛 > 0.30）· 样本外夏普 {oos_sr:.2f}（门槛 > 0.80）")
    if wfe is not None:
        details.append(f"步进效率 WFE：{wfe * 100:.0f}%（门槛 ≥ 50%）")
    if oos_ret is not None:
        if ndq is not None:
            details.append(f"样本外收益 {oos_ret * 100:+.1f}% vs 纳指 {ndq * 100:+.1f}%（{'跑赢' if beats else '跑输'}）")
        else:
            details.append(f"样本外收益 {oos_ret * 100:+.1f}%")

    summary = (
        f"OOS 收益 {oos_ret * 100:+.1f}% · 夏普 {oos_sr:.2f} · WFE {wfe * 100:.0f}%"
        if (oos_ret is not None and oos_sr is not None and wfe is not None)
        else "步进验证完成"
    )
    if wf.get("passed"):
        return {"status": "pass", "summary": summary, "details": details}
    if oos_sr is not None and oos_sr > 0.50 and wfe is not None and wfe >= 0.30:
        return {"status": "warn", "summary": summary, "details": details}
    return {"status": "fail", "summary": summary, "details": details}

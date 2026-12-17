"""Stage 2 插件：多重检验与过拟合门禁（全局 DSR + PBO）。"""

from __future__ import annotations

ID = "overfitting"
NAME = "过拟合检验（DSR / PBO）"
PHASE = "post"
ORDER = 30


def run(ctx) -> dict:
    report = ctx.validation_report
    if not report:
        return {"status": "warn", "summary": "暂无统计检验结果", "details": []}
    dsr_fam_obj = report.get("dsr_family") or {}
    dsr_glob_obj = report.get("dsr_global") or {}
    dsr = dsr_fam_obj.get("dsr") if dsr_fam_obj.get("dsr") is not None else dsr_glob_obj.get("dsr")
    dsr_global = dsr_glob_obj.get("dsr")
    pbo_obj = report.get("pbo")
    pbo_val = pbo_obj.get("pbo") if isinstance(pbo_obj, dict) else None
    pbo_n = pbo_obj.get("candidates", 0) if isinstance(pbo_obj, dict) else 0
    pbo_reliable = pbo_val is not None and pbo_n >= 4
    ledger = report.get("ledger") or {}
    fam_trials = ledger.get("family_trials", 1)
    trials = ledger.get("trials", 0)

    details = [f"本策略族试验次数：{fam_trials}（全库历史存档：{trials}）"]
    if dsr is not None:
        details.append(f"策略族通缩夏普 DSR：{dsr * 100:.2f}%（门槛 ≥ 95%）")
    if dsr_global is not None:
        details.append(f"全库保守参考 DSR：{dsr_global * 100:.2f}%（含历史全部尝试）")
    if pbo_reliable:
        details.append(f"回测过拟合概率 PBO：{pbo_val * 100:.2f}%（{pbo_n} 候选，门槛 ≤ 30%）")
    elif pbo_val is not None:
        details.append(f"PBO：{pbo_val * 100:.2f}%（仅 {pbo_n} 个候选 < 4，统计噪音大，仅供参考）")
    elif report.get("pbo_reason"):
        details.append(f"PBO：{report['pbo_reason']}")

    dsr_txt = f"DSR {dsr * 100:.1f}%" if dsr is not None else "DSR N/A"
    pbo_txt = (f"PBO {pbo_val * 100:.1f}%" if pbo_reliable
               else f"PBO 样本不足(n={pbo_n})" if pbo_val is not None else "PBO 待补充")
    summary = f"{dsr_txt} · {pbo_txt}（族内 N={fam_trials}）"

    if (dsr is not None and dsr < 0.50) or (pbo_reliable and pbo_val > 0.50):
        return {"status": "fail", "summary": summary, "details": details}
    if (dsr is None or dsr < 0.95) or (pbo_reliable and pbo_val > 0.30):
        return {"status": "warn", "summary": summary, "details": details}
    return {"status": "pass", "summary": summary, "details": details}

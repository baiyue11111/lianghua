"""Stage 2 插件：基准超额门禁（对比纳斯达克人民币总回报，含后半段防吃老本检验）。"""

from __future__ import annotations

ID = "beat_nasdaq"
NAME = "跑赢纳斯达克（人民币总回报）"
PHASE = "post"
ORDER = 35


def run(ctx) -> dict:
    bench = ctx.benchmark_comparison
    if not bench:
        return {"status": "warn", "summary": "缺少同期纳斯达克基准数据", "details": []}
    strat_ret = bench["strategy_return"]
    bench_ret = bench["benchmark_return"]
    excess = strat_ret - bench_ret
    recent_strat = bench.get("recent_strategy_return")
    recent_bench = bench.get("recent_benchmark_return")
    recent_excess = (recent_strat - recent_bench) if (recent_strat is not None and recent_bench is not None) else None

    details = [
        f"全区间（{bench['start']} ~ {bench['end']}）：策略 {strat_ret * 100:+.1f}% vs 纳指 {bench_ret * 100:+.1f}%（超额 {excess * 100:+.1f}%）",
    ]
    if recent_excess is not None:
        details.append(
            f"后半段（{bench['mid']} 起）：策略 {recent_strat * 100:+.1f}% vs 纳指 {recent_bench * 100:+.1f}%（超额 {recent_excess * 100:+.1f}%）"
        )
    summary = f"超额 {excess * 100:+.1f}%（策略 {strat_ret * 100:+.1f}% vs 纳指 {bench_ret * 100:+.1f}%）"
    if excess <= 0:
        return {"status": "fail", "summary": summary, "details": details}
    if recent_excess is not None and recent_excess <= 0:
        return {"status": "warn", "summary": f"全期跑赢但后半段跑输（{recent_excess * 100:+.1f}%）", "details": details}
    return {"status": "pass", "summary": summary, "details": details}

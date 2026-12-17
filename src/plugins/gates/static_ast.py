"""Stage 0 插件：静态代码与 AST 污点门禁（G1 净值反馈 / G2 / 策略契约）。"""

from __future__ import annotations

from core.gate import static_gate

ID = "static_ast"
NAME = "静态 AST 护栏"
PHASE = "pre"
ORDER = 10


def run(ctx) -> dict:
    path = ctx.strategy_path
    if path is None or not path.is_file():
        return {"status": "fail", "summary": "策略源码文件缺失（已移除或改名）", "details": []}
    res = static_gate(path, config=ctx.config_path)
    # Catch cross-file inheritance from NAV-track base classes in _ridge.py
    try:
        src = path.read_text(encoding="utf-8")
    except OSError:
        src = ""
    import re
    inherited_nav = bool(re.search(r"\b(?:FilteredTrack|RollingTrack|LinearTrack|EarlyTrack|Track)\b", src))
    details = [
        f"[{f['severity'].upper()}] {f['rule']} L{f['line']}: {f['message']}"
        for f in res["findings"] if f["severity"] != "info"
    ]
    high = res["high"]
    if inherited_nav and high == 0:
        high += 1
        details.insert(0, "[HIGH] G1-INHERITED-NAV-TRACK: inherits from NAV-track base class in _ridge.py")
    if high > 0:
        return {
            "status": "fail",
            "summary": f"{high} 项高危违规（G1 净值反馈/配置）",
            "details": details[:20],
        }
    if res["medium"] > 0:
        return {
            "status": "warn",
            "summary": f"{res['medium']} 项中危提示",
            "details": details[:20],
        }
    return {"status": "pass", "summary": "无净值反馈与契约违规", "details": []}

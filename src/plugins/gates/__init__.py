"""可插拔策略门禁目录。

每个非下划线开头的 .py 模块即一个独立门禁插件，需声明：
  - ID: str
  - NAME: str
  - PHASE: "pre" | "post"
  - ORDER: int
  - run(ctx) -> {"status": "pass"|"warn"|"fail", "summary": str, "details": list[str]}

新增门禁只需在此目录放一个 .py 文件，流水线引擎自动发现并按序执行，
前端流水线小框自动渲染，无需修改内核或前端代码。
"""

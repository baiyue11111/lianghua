"""可插拔动态组合权重配置器目录。

每个非下划线开头的 .py 模块即一个独立配置器插件，需声明：
  - ID: str
  - NAME: str
  - DESCRIPTION: str
  - allocate(returns: np.ndarray, *, window: int = 60) -> np.ndarray
    输入 (T, K) 收益矩阵，输出 (T, K) 严格因果权重矩阵（t 日权重仅用 0..t-1 收益）。
"""

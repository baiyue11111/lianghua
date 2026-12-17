"""冻结样本外：触碰锁定区间的回测必须显式确认，且每个配置只能确认一次。

`data/holdout.json` 形如 `{"start": "2025-07-01"}`。文件不存在时锁不生效。
参数搜索永远不允许触碰锁定区间；单次回测需在配置里写 `"holdout": true`，
同一策略、同一配置只花费一次，之后拒绝重复检验，防止看着样本外结果反复调参。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path


def request_hash(request) -> str:
    """不含 run_id 的请求指纹。样本外检验不需要加载数据就能判定'同一个配置'。"""
    body = {
        "strategy_id": request.strategy_id, "dataset_id": request.dataset_id,
        "parameters": dict(request.parameters), "start": request.start.isoformat(),
        "end": request.end.isoformat(), "initial_cash": str(request.initial_cash),
        "market": request.market, "price_basis": request.price_basis,
        "settlement": request.settlement_parameters, "evaluation": request.evaluation_parameters,
    }
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(text.encode()).hexdigest()


class Holdout:
    def __init__(self, path, data):
        from protocol import TableDef
        self._data = data
        self.start: str | None = None
        target = Path(path)
        if target.is_file():
            start = json.loads(target.read_text(encoding="utf-8")).get("start")
            self.start = date.fromisoformat(start).isoformat()
        self._table = TableDef(
            "holdout_spends",
            {"strategy_id": "VARCHAR", "config_hash": "VARCHAR",
             "run_id": "VARCHAR", "spent_at": "VARCHAR"},
            ("strategy_id", "config_hash"), storage="parquet")
        data.define(self._table)

    def spends(self):
        from protocol import TableQuery
        return self._data.scan(TableQuery("holdout_spends")).table.to_pylist()

    def check(self, request, config_hash: str, opt_in: bool, search: bool) -> None:
        from backend import BacktestError
        from protocol import TableWrite
        if self.start is None or request.end.date() < date.fromisoformat(self.start):
            return
        if search:
            raise BacktestError("holdout_locked",
                                f"参数搜索不得触碰样本外区间（{self.start} 起）；请把截止日期提前到该日之前。")
        if not opt_in:
            raise BacktestError(
                "holdout_locked",
                f"区间触碰样本外 {self.start} 起的数据；确认这是最终检验后在配置中加 \"holdout\": true。")
        if any(row["strategy_id"] == request.strategy_id and row["config_hash"] == config_hash
               for row in self.spends()):
            raise BacktestError("holdout_spent", "这个配置的样本外检验已经用过一次，不能重复检验。")
        import pyarrow as pa
        self._data.write(TableWrite("holdout_spends", pa.Table.from_pylist([{
            "strategy_id": request.strategy_id, "config_hash": config_hash,
            "run_id": request.run_id, "spent_at": datetime.now().isoformat()}])))

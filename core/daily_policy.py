from core.common import digest, require
from core.sandbox import Worker
from core.strategy import has_monthly_hook, MonthlyPreparation

# 半小时策略在回测和每日计划中均按决策日启动新进程。种子同时决定 random 和 Python 哈希顺序。
DAILY_POLICY = "fresh_process_per_decision_date_v1"


class DailyStrategy:
    def __init__(self, source, limits, scratch, seed, execution_mode):
        self.source, self.limits, self.scratch = source, limits, scratch
        self.seed, self.execution_mode = seed, execution_mode
        self.stderr = bytearray()
        self.remaining = limits["output_bytes"]
        self.preparations = []
        self.month = MonthlyPreparation() if has_monthly_hook(source) else None

    def exchange(self, mode, payload, seed):
        limits = {**self.limits, "output_bytes": self.remaining}
        require(self.remaining > 0, "研究日志/返回内容超过输出上限")
        with Worker(self.source, mode, limits, self.scratch, seed, self.execution_mode) as worker:
            try:
                return worker.exchange(payload)
            finally:
                self.remaining -= worker.received
                self.stderr.extend(worker.stderr)

    def prepare(self, history, params, effective):
        value = self.exchange("prepare_month", dict(history=history, params=params, effective=effective), self.seed)
        self.preparations.append(dict(effective=effective, history_through=history[-1]["date"] if history else None,
                                      prepared_sha256=digest(value) if value is not None else None))
        return value

    def decide(self, history, holding, params):
        day_seed = int(digest([self.seed, history[-1]["date"]])[:8], 16)
        payload = dict(history=history, holding=holding, params=params)
        if self.month is not None:
            payload["prepared"] = self.month.get(history, params, self.prepare)
        return self.exchange("strategy", payload, day_seed)


def paper_decision():
    """由冻结的平台快照执行一次收盘决策，沿用研究时的策略契约与解释器配置。"""
    import json
    import sys
    from decimal import Decimal
    from core.strategy import get_account_snapshot, validate_decision

    request = json.load(sys.stdin)
    cash, reserved_cash, position, _, _ = request["account"]
    holding = get_account_snapshot(position, Decimal(cash - reserved_cash).scaleb(-4), position)
    worker = DailyStrategy(request["source"], request["limits"], request["scratch"],
                           request["seed"], request["execution_mode"])
    print(json.dumps(validate_decision(worker.decide(request["history"], holding, request["params"]))))

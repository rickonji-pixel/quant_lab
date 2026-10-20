from decimal import Decimal

def decide(history, holding, params):
    lookback = params["drop_days"]
    window = params["hold_days"]
    threshold = Decimal(params["drop_threshold"])
    # 每个触发只使用当时及此前价格；从历史重建窗口，不依赖进程全局状态。
    for i in range(len(history)-1, max(lookback-1, len(history)-window-1), -1):
        change = Decimal(history[i]["close"]) / Decimal(history[i-lookback]["close"]) - 1
        if change <= -threshold:
            return {"target": 1, "reason": "最近5个信号日内曾出现3日累计下跌至少2%，处于反弹观察持仓窗口；再触发则重新计时"}
    return {"target": 0, "reason": "最近5个信号日内无3日累计下跌至少2%的触发，反弹观察窗口结束，空仓"}

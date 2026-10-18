from decimal import Decimal

def decide(history, holding, params):
    window = params["window"]
    if len(history) < window:
        return {"target": 0, "reason": "不足20个交易日，等待前置历史"}
    prices = [Decimal(row["close"]) for row in history[-window:]]
    above = prices[-1] > sum(prices) / Decimal(window)
    return {"target": 1 if above else 0, "reason": "后复权收盘高于20日均线，持有" if above else "后复权收盘不高于20日均线，空仓"}

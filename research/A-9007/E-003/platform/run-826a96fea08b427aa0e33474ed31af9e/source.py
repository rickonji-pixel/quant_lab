from decimal import Decimal

def decide(history, holding, params):
    window = params["window"]
    if len(history) < window:
        return {"target": 1 if holding["has_position"] else 0, "reason": "前置历史不足，维持实际持仓"}
    prices = [Decimal(row["close"]) for row in history[-window:]]
    ma = sum(prices) / Decimal(window)
    band = Decimal(params["band"])
    if prices[-1] > ma * (Decimal(1) + band):
        return {"target": 1, "reason": "后复权收盘超过20日均线1%，持有"}
    if prices[-1] < ma * (Decimal(1) - band):
        return {"target": 0, "reason": "后复权收盘低于20日均线1%，空仓"}
    return {"target": 1 if holding["has_position"] else 0, "reason": "位于20日均线正负1%缓冲区内，维持实际持仓以减少反复换手"}

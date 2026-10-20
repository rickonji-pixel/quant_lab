from decimal import Decimal
from statistics import median

def sell_pressure(history, i, params):
    window = params["volume_window"]
    if i < max(window, 1):
        return False
    today = history[i]
    previous = history[i-1]
    close = Decimal(today["close"])
    high = Decimal(today["high"])
    low = Decimal(today["low"])
    spread = high-low
    typical_volume = median(Decimal(r["volume"]) for r in history[i-window:i])
    if spread <= 0 or typical_volume <= 0:
        return False
    return (close < Decimal(previous["close"])
            and Decimal(today["volume"]) >= Decimal(str(params["volume_multiple"]))*typical_volume
            and (close-low)/spread <= Decimal(str(params["close_fraction"])))

def decide(history, holding, params):
    start = max(params["volume_window"], len(history)-params["avoid_days"])
    for i in range(start, len(history)):
        if sell_pressure(history, i, params):
            return {"target": 0, "reason": "近5个信号日出现下跌、放量且收在当日底部四分之一，暂时避让卖压；再次触发重新计时"}
    return {"target": 1, "reason": "近期无放量低收的下跌信号，维持默认持有；避让窗口结束则恢复买入"}

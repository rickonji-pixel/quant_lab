"""工程样例：收盘价大于最近五日均价时希望持有；不代表有效策略。"""
def decide(history, holding, params):
    window = params.get("window", 5)
    if type(window) is not int or not 2 <= window <= 20:
        raise ValueError("均线窗口只接受 2 至 20 的整数")
    if len(history) < window:
        return {"target": 0, "reason": "历史不足，等待"}
    prices = [float(x["close"]) for x in history[-window:]]
    average = sum(prices) / window
    return {"target": int(prices[-1] > average), "reason": f"后复权收盘 {prices[-1]:.4f}，{window} 日均价 {average:.4f}"}

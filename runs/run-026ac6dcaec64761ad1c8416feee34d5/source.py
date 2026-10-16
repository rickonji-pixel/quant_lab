"""教学分析：比较均线上、下两组日期的后续价格变化，不计算账户收益。"""
import csv
from datetime import date
from pathlib import Path


def analyze(data, params, output_dir):
    window = params.get("window", 5)
    horizon = params.get("horizon", 5)
    start = params["signal_start"]
    date.fromisoformat(start)
    if type(window) is not int or not 2 <= window <= 20:
        raise ValueError("均线窗口只接受 2 至 20 的整数")
    if type(horizon) is not int or not 1 <= horizon <= 20:
        raise ValueError("观察期只接受 1 至 20 个交易日")

    prices = [float(row["close"]) for row in data]
    groups = {"above_ma": [], "at_or_below_ma": []}
    rows = []
    for i in range(window - 1, len(data) - horizon):
        if data[i]["date"] < start:
            continue
        average = sum(prices[i-window+1:i+1]) / window
        above = prices[i] > average
        # 分析历史规律可以观察后续价格；策略函数不能这样读取未来。
        change = prices[i+horizon] / prices[i] - 1
        groups["above_ma" if above else "at_or_below_ma"].append(change)
        rows.append({"date": data[i]["date"], "close": prices[i], "ma": average,
                     "above_ma": above, "future_date": data[i+horizon]["date"],
                     "forward_change": change})

    summary = {}
    for name, values in groups.items():
        summary[name] = {"days": len(values),
                         "mean_change": sum(values)/len(values) if values else None,
                         "up_fraction": sum(x > 0 for x in values)/len(values) if values else None}
    with (Path(output_dir) / "observations.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["date", "close", "ma", "above_ma", "future_date", "forward_change"])
        writer.writeheader()
        writer.writerows(rows)
    return {"window": window, "horizon": horizon, "signal_start": start,
            "sample_days": len(rows), "groups": summary,
            "meaning": "每个符合条件的交易日作为样本，不是只统计上穿事件；观察窗口重叠，不是独立试验。价格变化不含费用和账户约束，不能当作策略收益。"}

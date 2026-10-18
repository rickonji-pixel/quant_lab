import csv
from pathlib import Path
from statistics import mean

def analyze(data, params, output_dir):
    by_date = {r["date"]: r for r in data}
    indices = {r["date"]: i for i,r in enumerate(data)}
    rows = []
    for candidate in params["candidates"]:
        pending = None
        for fill in candidate["fills"]:
            if fill["side"] == "sell":
                pending = fill
            elif pending is not None:
                first, last = pending["date"], fill["date"]
                start_price = float(by_date[first]["open"])
                end_price = float(by_date[last]["open"])
                intervening = [float(r["close"]) for r in data[indices[first]:indices[last]]]
                rows.append({"candidate":candidate["name"],"source_run":candidate["run_id"],
                             "sell_date":first,"rebuy_date":last,
                             "flat_trading_days":indices[last]-indices[first],
                             "adjusted_open_change":end_price/start_price-1,
                             "lowest_intervening_close_change":min(intervening)/start_price-1,
                             "actual_sell_price":pending["price"],"actual_rebuy_price":fill["price"]})
                pending = None
    with (Path(output_dir)/"flat_intervals.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    summary = {}
    for candidate in params["candidates"]:
        selected = [r for r in rows if r["candidate"] == candidate["name"]]
        summary[candidate["name"]] = {
            "closed_flat_intervals":len(selected),
            "positive_market_intervals":sum(r["adjusted_open_change"]>0 for r in selected),
            "negative_market_intervals":sum(r["adjusted_open_change"]<0 for r in selected),
            "mean_market_move_while_flat":mean(r["adjusted_open_change"] for r in selected),
            "flat_days":sum(r["flat_trading_days"] for r in selected)}
    return {"summary":summary,"intervals":rows,
            "meaning":"用平台已成交的卖出、再买入日期解释空仓区间的价格变化，不计算新账户或替代回测。正值表示这次卖出到买回之间市场净上涨，期间仍可能有下跌；均值不按资金加权，不是账户损失或可实现收益。实际成交价含滑点；后复权开盘变化不含费用和分红税。不得把事后谷底当可交易退出或入场信号。"}

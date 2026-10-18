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
            and Decimal(today["volume"]) >= Decimal(params["volume_multiple"])*typical_volume
            and (close-low)/spread <= Decimal(params["close_fraction"]))

import csv
from pathlib import Path
from statistics import mean

def describe(values):
    return {"n":len(values),"mean":mean(values) if values else None,
            "median":median(values) if values else None,
            "positive_count":sum(v>0 for v in values)}

def analyze(data, params, output_dir):
    events=[sell_pressure(data,i,params) for i in range(len(data))]
    window=params["volume_window"]; horizon=params["avoid_days"]
    rows=[]; triggered=[]; nontriggered=[]; intervals=[]; start_flat=None
    for i in range(window,len(data)):
        if data[i]["date"]<params["signal_start"]:
            continue
        median_volume=median(Decimal(r["volume"]) for r in data[i-window:i])
        span=Decimal(data[i]["high"])-Decimal(data[i]["low"])
        flat=any(events[max(window,i-horizon+1):i+1])
        forward=None
        if i+1+horizon<len(data):
            forward=float(data[i+1+horizon]["open"])/float(data[i+1]["open"])-1
            (triggered if events[i] else nontriggered).append(forward)
        rows.append({"date":data[i]["date"],"negative_close":Decimal(data[i]["close"])<Decimal(data[i-1]["close"]),
                     "volume_ratio":float(Decimal(data[i]["volume"])/median_volume) if median_volume else None,
                     "close_location":float((Decimal(data[i]["close"])-Decimal(data[i]["low"]))/span) if span>0 else None,
                     "event":events[i],"intended_target":0 if flat else 1,"next_5day_open_change":forward})
        if flat and start_flat is None:
            start_flat=i
        if not flat and start_flat is not None:
            complete=i+1<len(data)
            intervals.append({"exit_signal_date":data[start_flat]["date"],
                              "sell_open_date":data[start_flat+1]["date"] if start_flat+1<len(data) else None,
                              "rebuy_signal_date":data[i]["date"],
                              "rebuy_open_date":data[i+1]["date"] if complete else None,
                              "intended_flat_days":i-start_flat,
                              "complete":complete,
                              "market_open_change_while_avoiding":float(data[i+1]["open"])/float(data[start_flat+1]["open"])-1 if complete else None})
            start_flat=None
    if start_flat is not None:
        intervals.append({"exit_signal_date":data[start_flat]["date"],
                          "sell_open_date":data[start_flat+1]["date"] if start_flat+1<len(data) else None,
                          "rebuy_signal_date":None,"rebuy_open_date":None,
                          "intended_flat_days":len(data)-start_flat,"complete":False,
                          "market_open_change_while_avoiding":None})
    with (Path(output_dir)/"pressure_observations.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    complete_moves=[r["market_open_change_while_avoiding"] for r in intervals if r["complete"]]
    quarters={str(q):describe([r["next_5day_open_change"] for r in rows if r["event"] and r["next_5day_open_change"] is not None and (int(r["date"][5:7])-1)//3+1==q]) for q in range(1,5)}
    return {"params":params,"signal_days":len(rows),"event_days":sum(r["event"] for r in rows),
            "intended_flat_signal_days":sum(r["intended_target"]==0 for r in rows),
            "event_forward_5day":describe(triggered),"nonevent_forward_5day":describe(nontriggered),
            "quarter_event_forward":quarters,"intended_flat_intervals":intervals,
            "intended_interval_market_moves":describe(complete_moves),
            "meaning":"唯一固定规则，无参数扫描。后续5日和理论避让区间仅观察后复权开盘价格，不建账户，不含费用及分红税。负的避让区间变化支持避开下跌，正值表示错过上涨；事件窗口可重叠，区间仍可能相关。理论空仓日不保证真实成交，正式收益、仓位、费用和交易由平台账户回测给出。分析仅用于解释同一候选，不根据结果修改规则或样本。"}

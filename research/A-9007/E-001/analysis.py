import csv
from pathlib import Path
from statistics import mean, median

def describe(values):
    return {"n": len(values), "mean": mean(values) if values else None,
            "median": median(values) if values else None,
            "positive_fraction": mean([v > 0 for v in values]) if values else None}

def analyze(data, params, output_dir):
    window, horizon = params["window"], params["horizon"]
    prices = [float(r["close"]) for r in data]
    rows = []
    groups = {"above": [], "not_above": []}
    quarters = {str(q): {"above": [], "not_above": []} for q in range(1,5)}
    states = []
    for i in range(window - 1, len(data)):
        if data[i]["date"] < params["signal_start"]:
            continue
        ma = mean(prices[i-window+1:i+1])
        state = "above" if prices[i] > ma else "not_above"
        states.append(state)
        if i + 1 + horizon >= len(data):
            continue
        change = float(data[i+1+horizon]["open"]) / float(data[i+1]["open"]) - 1
        q = str((int(data[i]["date"][5:7])-1)//3+1)
        groups[state].append(change)
        quarters[q][state].append(change)
        rows.append({"signal_date": data[i]["date"], "group": state,
                     "close_to_ma": prices[i]/ma-1,
                     "entry_date": data[i+1]["date"], "exit_date": data[i+1+horizon]["date"],
                     "forward_open_change": change})
    with (Path(output_dir)/"observations.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    return {"params": params, "groups": {k:describe(v) for k,v in groups.items()},
            "quarter_groups": {q:{k:describe(v) for k,v in group.items()} for q,group in quarters.items()},
            "signal_days": len(states), "above_days": states.count("above"),
            "state_changes": sum(a != b for a,b in zip(states, states[1:])),
            "meaning": "单一20日窗口与5日观察期，未搜索参数。信号收盘后，观察下一开盘至5个交易日后开盘的后复权价格变化；无账户、无费用及分红税，不是策略收益。每日窗口重叠，样本不独立；季度只作开发历史诊断。"}

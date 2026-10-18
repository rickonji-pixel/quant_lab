import csv
from decimal import Decimal
from pathlib import Path
from statistics import mean, median

def describe(rows):
    values = [r["forward_open_change"] for r in rows]
    trimmed = list(values)
    if trimmed:
        trimmed.remove(max(trimmed))
    return {"count":len(values),"mean":mean(values) if values else None,
            "median":median(values) if values else None,
            "positive_count":sum(v>0 for v in values),
            "mean_without_largest":mean(trimmed) if trimmed else None}

def analyze(data, params, output_dir):
    n,h=params["drop_days"],params["hold_days"]
    threshold=Decimal(params["drop_threshold"])
    prices=[Decimal(r["close"]) for r in data]
    all_rows=[]; events=[]; primary=[]; last_selected=None; truncated=0
    for i in range(n,len(data)):
        if data[i]["date"]<params["signal_start"]:
            continue
        drop=prices[i]/prices[i-n]-1
        trigger=drop<=-threshold
        if i+1+h>=len(data):
            truncated+=int(trigger)
            continue
        entry=float(data[i+1]["open"]); exit_price=float(data[i+1+h]["open"])
        row={"signal_date":data[i]["date"],"drop_change":float(drop),"trigger":trigger,
             "entry_date":data[i+1]["date"],"exit_date":data[i+1+h]["date"],
             "forward_open_change":exit_price/entry-1,
             "minimum_close_change":min(float(r["close"]) for r in data[i+1:i+1+h])/entry-1,
             "primary_nonoverlap":False}
        if trigger:
            if last_selected is None or i-last_selected>=h:
                row["primary_nonoverlap"]=True
                last_selected=i
                primary.append(row)
            events.append(row)
        all_rows.append(row)
    broad=describe(all_rows); primary_stats=describe(primary)
    criteria={"at_least_8_nonoverlap_events":len(primary)>=8,
              "mean_above_unconditional_5day_mean":primary_stats["mean"] is not None and primary_stats["mean"]>broad["mean"],
              "median_positive":primary_stats["median"] is not None and primary_stats["median"]>0,
              "mean_excluding_best_positive":primary_stats["mean_without_largest"] is not None and primary_stats["mean_without_largest"]>0}
    quarters={str(q):describe([r for r in primary if (int(r["signal_date"][5:7])-1)//3+1==q]) for q in range(1,5)}
    with (Path(output_dir)/"event_observations.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=list(all_rows[0])); w.writeheader(); w.writerows(all_rows)
    return {"params":params,"unconditional":broad,"all_trigger_events":describe(events),
            "primary_nonoverlap_events":primary_stats,"quarter_primary":quarters,
            "gate_criteria":criteria,"advance_to_account_backtest":all(criteria.values()),
            "primary_events":primary,"year_end_triggers_without_full_horizon":truncated,
            "meaning":"只分析一组预先固定参数，无网格搜索。观察触发后次日开盘至5个交易日后开盘的后复权价格变化，不含费用和分红税，不是账户收益。主样本按时间顺序贪心保留相距至少5个交易日的触发，价格观察区间不重叠但仍可能相关；无条件均值来自重叠窗口，仅作描述比较。过滤条件只是是否值得花一次账户回测的门槛，不是显著性检验或alpha证据。实际策略遇重复触发会延长持仓，事件均值不能替代它的回测。"}

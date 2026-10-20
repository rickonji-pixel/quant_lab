"""Import the fixed connected-tool receipts; no credentials or network in research."""
from datetime import datetime, timedelta
from pathlib import Path
from core.common import digest, read_json, require
from core.data import save_version


def iso(day):
    return datetime.strptime(day, "%Y%m%d").date().isoformat()


def import_fixed(root):
    source = Path(root) / "data" / "source"
    if not source.is_dir():
        source = Path(__file__).resolve().parents[1] / "tests/fixtures/tushare-600036/source"
    names = ("daily", "adj_factor", "trade_cal", "dividend", "stk_limit", "suspend_d")
    documents = {n: read_json(source / (n+".json")) for n in names}
    rows = {n: d["rows"] for n,d in documents.items()}
    # Fixed before running the examples, never selected by performance.
    begin, end, symbol = "20231201", "20241231", "600036.SH"
    caps = {"daily":6000, "adj_factor":6000, "trade_cal":120000, "dividend":2000, "stk_limit":7800, "suspend_d":5000}
    for name in names:
        require(len(rows[name]) < caps[name], "响应达到接口条数上限，必须分页核实，不能按完整数据导入")
        require(documents[name]["provider"] == "Tushare via connected MCP", "来源声明错误")
        req = documents[name]["request"]
        if name != "trade_cal":
            require(req["ts_code"] == symbol and all(r["ts_code"] == symbol for r in rows[name]), "来源标的不一致")
        else:
            require(req["exchange"] == "SSE", "交易所日历不匹配")
        if name != "dividend":
            require(req["start_date"] == begin and req["end_date"] == end, "源请求未覆盖预定期间")
    rawcal = rows["trade_cal"]
    calendar_dates = sorted(r["cal_date"] for r in rawcal)
    first = datetime.strptime(begin, "%Y%m%d")
    expected = [(first+timedelta(days=i)).strftime("%Y%m%d") for i in range((datetime.strptime(end, "%Y%m%d")-first).days+1)]
    require(calendar_dates == expected, "交易日历有缺失、重复或覆盖不完整")
    calendar = sorted(iso(r["cal_date"]) for r in rawcal if r["is_open"] == 1)
    require(all(r["is_open"] in (0,1) for r in rawcal), "无效开市状态")
    limits = {r["trade_date"]: r for r in rows["stk_limit"]}
    require(len(limits) == len(rows["stk_limit"]), "涨跌停数据重复")
    require(set(limits) == {r["trade_date"] for r in rows["daily"]}, "涨跌停数据未逐日覆盖")
    bars = []
    for r in sorted(rows["daily"], key=lambda x:x["trade_date"]):
        day = iso(r["trade_date"])
        bars.append({"date":day, **{k:str(r[k]) for k in ("open","high","low","close")}, "volume":str(r["vol"]), "amount":str(r["amount"]),
                     "available_date":day, "up_limit":str(limits[r["trade_date"]]["up_limit"]), "down_limit":str(limits[r["trade_date"]]["down_limit"])})
    factors = [{"date":iso(r["trade_date"]), "factor":str(r["adj_factor"]), "effective_date":iso(r["trade_date"]), "available_date":iso(r["trade_date"])}
               for r in sorted(rows["adj_factor"],key=lambda x:x["trade_date"])]
    events = []
    for r in rows["dividend"]:
        if r["div_proc"] != "实施" or not r["ex_date"] or not begin <= r["ex_date"] <= end:
            continue
        require(not any(r[k] for k in ("stk_div", "stk_bo_rate", "stk_co_rate")), "真实样例出现送转股，需核定到账和税费后再支持")
        require(r["cash_div_tax"] and r["imp_ann_date"] and r["record_date"] and r["pay_date"], "分红信息不完整")
        events.append({"id":"cash-"+r["ex_date"],"type":"cash_dividend","announced_date":iso(r["imp_ann_date"]),"record_date":iso(r["record_date"]),
                       "ex_date":iso(r["ex_date"]),"pay_date":iso(r["pay_date"]),"cash_per_share":str(r["cash_div_tax"])})
    require(len(events) == 1 and events[0]["cash_per_share"] == "1.972" and events[0]["ex_date"] == "2024-07-11", "数据与实施前核定的 2024 年公司事件不一致，需人工复核")
    bundle = {"metadata": {"symbol":symbol,"frequency":"1d","price_type":"raw","volume_unit":"hand_100_shares","amount_unit":"thousand_CNY",
                            "kind":"real","source":"Tushare connected MCP; fixed sample selected 2026-10-16 before backtest",
                            "source_sha256":{n:digest(documents[n]) for n in names}, "retrieved_at_utc":documents["daily"]["retrieved_at_utc"],
                            "event_coverage":"reviewed", "event_evidence":"Tushare implemented dividends + factor discontinuity reconciliation; CMB 2024 dividend announcement https://s3gw.cmbimg.com/lb50.01-cmbweb-prd/CIOAMananger/20240703/bbb6b765-eda2-453e-9966-68061a7ff02b.pdf",
                            "history_availability":"retrospective_assumption", "availability_note":"Downloaded retrospectively; daily price/factor assigned to that day's close for engineering replay. No vintage snapshots prove historical availability or revisions; not independent strategy evidence."},
              "calendar":calendar,"bars":bars,"factors":factors,"events":events,"suspensions":rows["suspend_d"]}
    return save_version(root,bundle)

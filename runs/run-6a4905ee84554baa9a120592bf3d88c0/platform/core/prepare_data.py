"""Developer-only, bounded Tushare fetching and receipt import for one daily symbol."""
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from core.common import LabError, digest, dumps, immutable_text, number, read_json, require, today_utc
from core.data import save_version, validate

FIELDS = {
    "daily": "ts_code,trade_date,open,high,low,close,vol,amount",
    "adj_factor": "ts_code,trade_date,adj_factor",
    "trade_cal": "exchange,cal_date,is_open",
    "dividend": "ts_code,end_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div_tax,record_date,ex_date,pay_date,imp_ann_date",
    "stk_limit": "ts_code,trade_date,up_limit,down_limit",
    "suspend_d": "ts_code,trade_date,suspend_timing,suspend_type",
}
CAPS = {"daily": 6000, "adj_factor": 6000, "trade_cal": 120000,
        "dividend": 2000, "stk_limit": 7800, "suspend_d": 5000}


def request_plan(symbol, start, end):
    require(isinstance(symbol, str) and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", symbol), "仅支持沪深单标的代码，例如 600036.SH")
    begin, finish = date.fromisoformat(start), date.fromisoformat(end)
    require(begin.isoformat() == start and finish.isoformat() == end, "日期格式须为 YYYY-MM-DD")
    require(0 <= (finish-begin).days <= 1830, "一次准备范围为 1 至 1831 个自然日；不自动扩大范围")
    params = {"ts_code": symbol, "start_date": begin.strftime("%Y%m%d"), "end_date": finish.strftime("%Y%m%d")}
    return [{"api_name": name, "params": ({"ts_code": symbol} if name == "dividend" else
             {"exchange": "SSE" if symbol.endswith(".SH") else "SZSE", "start_date": params["start_date"], "end_date": params["end_date"]}
             if name == "trade_cal" else dict(params)), "fields": fields.split(",")}
            for name, fields in FIELDS.items()]


def tushare_http(api_name, params, fields):
    """Token stays in this developer process, never in receipts or exception text."""
    token = os.environ.get("TUSHARE_TOKEN")
    require(token, "实际联网取数需要环境变量 TUSHARE_TOKEN；也可用 --plan 配合已连接的 Tushare 工具，然后 --receipts 导入")
    body = json.dumps({"api_name": api_name, "token": token, "params": params, "fields": ",".join(fields)}).encode()
    request = Request("https://api.tushare.pro", data=body, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(16*1024*1024+1)
        require(len(raw) <= 16*1024*1024, "Tushare 响应超过 16 MiB，停止，不截取导入")
        reply = json.loads(raw)
        require(isinstance(reply, dict) and reply.get("code") == 0, "Tushare 请求未成功；请检查权限、额度和参数（不回显服务端消息或凭据）")
        data = reply["data"]
        columns, items = data["fields"], data["items"]
        require(isinstance(columns, list) and len(set(columns)) == len(columns) and set(fields) <= set(columns), "Tushare 返回字段不完整或重复")
        require(isinstance(items, list) and all(isinstance(row, list) and len(row) == len(columns) for row in items), "Tushare 返回行格式错误")
        return [dict(zip(columns, row)) for row in items]
    except LabError:
        raise
    except (URLError, OSError, ValueError, KeyError, TypeError):
        raise LabError("Tushare 联网或响应解析失败；未保存数据版本，凭据与原始错误不写入日志") from None


def fetch_documents(symbol, start, end, fetcher=tushare_http, provider="Tushare HTTPS API"):
    documents = {}
    for call in request_plan(symbol, start, end):
        rows = fetcher(call["api_name"], call["params"], call["fields"])
        documents[call["api_name"]] = {"provider": provider, "retrieved_at_utc": today_utc(),
                                      "request": call["params"], "rows": rows}
    return documents


def compact_date(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{8}", value), "来源日期须为 YYYYMMDD")
    return date.fromisoformat(value).isoformat()


def build_bundle(symbol, start, end, documents):
    plan = request_plan(symbol, start, end)
    require(set(documents) == set(FIELDS), "必须提供行情、因子、日历、分红、涨跌停、停牌六份响应")
    rows = {}
    for call in plan:
        name, params = call["api_name"], call["params"]
        doc = documents[name]
        require(set(doc) == {"provider", "retrieved_at_utc", "request", "rows"}, "响应信封字段错误；不得保存凭据")
        require(doc["provider"] in ("Tushare HTTPS API", "Tushare via connected MCP"), "来源必须声明为 Tushare 实际响应")
        require(isinstance(doc["retrieved_at_utc"], str) and doc["retrieved_at_utc"], "缺少取数时间")
        require(doc["request"] == params, f"{name} 原请求与指定标的、日期或交易所不一致")
        rs = doc["rows"]
        require(isinstance(rs, list) and len(rs) < CAPS[name], f"{name} 响应达到接口上限或格式错误；不能按完整数据导入")
        require(all(isinstance(r, dict) and set(call["fields"]) <= set(r) for r in rs), f"{name} 缺少必要字段")
        if name != "trade_cal":
            require(all(r["ts_code"] == symbol for r in rs), f"{name} 混入其他标的")
        else:
            require(all(r["exchange"] == params["exchange"] for r in rs), "日历交易所不一致")
        if name != "dividend":
            key = "cal_date" if name == "trade_cal" else "trade_date"
            require(all(start <= compact_date(r[key]) <= end for r in rs), f"{name} 返回日期超出请求")
        rows[name] = rs

    begin, finish = date.fromisoformat(start), date.fromisoformat(end)
    expected = [(begin+timedelta(days=i)).isoformat() for i in range((finish-begin).days+1)]
    require(sorted(compact_date(r["cal_date"]) for r in rows["trade_cal"]) == expected, "交易日历缺失、重复或覆盖不完整")
    require(all(type(r["is_open"]) is int and r["is_open"] in (0, 1) for r in rows["trade_cal"]), "日历开市状态错误")
    calendar = sorted(compact_date(r["cal_date"]) for r in rows["trade_cal"] if r["is_open"])
    limits = {r["trade_date"]: r for r in rows["stk_limit"]}
    require(len(limits) == len(rows["stk_limit"]), "涨跌停日期重复")
    require(set(limits) == {r["trade_date"] for r in rows["daily"]}, "涨跌停未完整覆盖行情")
    bars = []
    for r in sorted(rows["daily"], key=lambda x: x["trade_date"]):
        day = compact_date(r["trade_date"])
        bars.append({"date": day, **{k: str(r[k]) for k in ("open", "high", "low", "close")},
                     "volume": str(r["vol"]), "amount": str(r["amount"]), "available_date": day,
                     **{k: str(limits[r["trade_date"]][k]) for k in ("up_limit", "down_limit")}})
    factors = [{"date": compact_date(r["trade_date"]), "factor": str(r["adj_factor"]),
                "effective_date": compact_date(r["trade_date"]), "available_date": compact_date(r["trade_date"])}
               for r in sorted(rows["adj_factor"], key=lambda x: x["trade_date"])]
    events = []
    for r in rows["dividend"]:
        if r["div_proc"] != "实施":
            continue
        dated = [compact_date(r[k]) for k in ("record_date", "ex_date", "pay_date") if r[k]]
        require(dated, "已实施分红缺少登记/除息/支付日期，无法核定是否影响本范围")
        if max(dated) < start or min(dated) > end:
            continue
        # Tushare commonly leaves the two component rates null when the total
        # stock dividend is explicitly zero. Require that explicit total.
        require(r["stk_div"] is not None, "范围内送转股总额不完整")
        require(not any(number(r[k]) for k in ("stk_div", "stk_bo_rate", "stk_co_rate") if r[k] is not None), "当前通用入口不支持送转股；需核定到账、碎股和税费")
        require(all(r[k] for k in ("cash_div_tax", "record_date", "ex_date", "pay_date", "imp_ann_date")), "范围内现金分红信息不完整")
        require(all(start <= d <= end for d in dated), "分红登记、除息或支付跨越数据边界；由人重新指定覆盖范围，不自动扩展")
        events.append({"id": "cash-"+r["ex_date"], "type": "cash_dividend", "announced_date": compact_date(r["imp_ann_date"]),
                       "record_date": compact_date(r["record_date"]), "ex_date": compact_date(r["ex_date"]),
                       "pay_date": compact_date(r["pay_date"]), "cash_per_share": str(r["cash_div_tax"])})
    bundle = {"metadata": {"symbol": symbol, "frequency": "1d", "price_type": "raw", "kind": "real",
                "volume_unit": "hand_100_shares", "amount_unit": "thousand_CNY", "source": "Tushare parameterized daily preparation v1",
                "source_sha256": {n: digest(d) for n, d in documents.items()}, "receipt_set": digest(documents),
                "retrieved_at_utc": documents["daily"]["retrieved_at_utc"], "requested_start": start, "requested_end": end,
                "event_coverage": "reviewed", "event_evidence": "Automatic implemented-dividend coverage and factor reconciliation; not a full manual corporate-action audit. Unsupported or unexplained changes block preparation.",
                "history_availability": "retrospective_assumption", "availability_note": "Retrospective download; today's published history is not proof of availability or revisions at each past close."},
              "calendar": calendar, "bars": bars, "factors": factors, "events": sorted(events, key=lambda x: x["ex_date"]),
              "suspensions": rows["suspend_d"]}
    return validate(bundle)


def prepare_data(root, symbol, start, end, documents):
    bundle = build_bundle(symbol, start, end, documents)
    receipts = Path(root) / "data" / "receipts" / digest(documents)
    for name, doc in documents.items():
        path = receipts / (name+".json")
        if path.exists():
            require(read_json(path) == doc, "已保存原始响应发生变化")
        else:
            immutable_text(path, dumps(doc)+"\n")
    return {"data_version": save_version(root, bundle), "symbol": symbol, "start": start, "end": end,
            "rows": len(bundle["bars"]), "events": len(bundle["events"]), "receipts": str(receipts)}


def load_documents(directory):
    return {name: read_json(Path(directory) / (name+".json")) for name in FIELDS}

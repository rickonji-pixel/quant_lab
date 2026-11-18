"""由研究宿主显式发布模拟盘意图，策略进程不接触行情服务或券商凭据。"""
from pathlib import Path
import sys
from types import SimpleNamespace

from core import data
from core.common import read_json, require
from core.native import trade_root
from core.research import Platform


def confirm_next_session(symbol, decision, execution, receipt=None):
    from datetime import date, timedelta
    from core.prepare_data import tushare_http
    start, end = date.fromisoformat(decision), date.fromisoformat(execution)
    require(start < end and (end-start).days <= 31, "决策日和执行日超出相邻交易日范围")
    exchange = {"SH": "SSE", "SZ": "SZSE"}[symbol.split(".")[-1]]
    compact = lambda day: day.strftime("%Y%m%d")
    params = dict(exchange=exchange, start_date=compact(start), end_date=compact(end))
    if receipt:
        saved = read_json(receipt)
        require(saved.get("provider") in ("Tushare HTTPS API", "Tushare via connected MCP") and saved.get("retrieved_at_utc"),
                "须提供平台保存的 Tushare 交易日历回执")
        require(saved["request"]["exchange"] == exchange and
                saved["request"]["start_date"] <= params["start_date"] <= params["end_date"] <= saved["request"]["end_date"],
                "交易日历回执的市场或覆盖范围不符")
        rows = saved["rows"]
    else:
        rows = tushare_http("trade_cal", params, ["exchange", "cal_date", "is_open"])
    dates = {}
    for row in rows:
        day = row["cal_date"]
        if params["start_date"] <= day <= params["end_date"]:
            require(row["exchange"] == exchange and day not in dates and str(row["is_open"]) in ("0", "1"),
                    "交易日历记录无效或重复")
            dates[day] = int(row["is_open"])
    expected = {compact(start+timedelta(days=i)) for i in range((end-start).days+1)}
    require(set(dates) == expected and sorted(d for d in dates if dates[d]) == [compact(start), compact(end)],
            "须由独立交易日历确认决策日、执行日为相邻开市日")


def plan(root, args):
    request = read_json(args.input)
    candidate = Platform(root).dispatch(args.task, "load_release", release_id=args.release)["release"]["candidate"]["input"]
    scope = candidate["scope"]
    require(candidate.get("backtest_engine", {}).get("name") == "cpp_backtest" and
            candidate["rules"]["model"] == "opening_window_v4", "模拟盘要求正式 C++ 半小时回测的冻结版本")
    require(data.load_version(root, candidate["data_version"])["metadata"]["kind"] == "real",
            "工程样例的冻结记录不能用于模拟盘")
    bundle = data.load_version(root, args.data_version)
    require(bundle["metadata"]["kind"] == "real" and bundle["metadata"]["symbol"] == scope["symbol"] == request["symbol"],
            "提供的策略、行情及模拟执行单元必须属于同一标的")
    day = request["decision_date"]
    require(day in bundle["calendar"] and scope["history_start"] <= day < request["trading_day"]
            and not any(day < d < request["trading_day"] for d in bundle["calendar"]), "决策日和执行日之间不能跳过已有行情")
    require(any(r["date"] <= scope["history_start"] for r in bundle["bars"])
            or scope["history_start"] <= bundle["calendar"][0] <= scope["start"], "缺少冻结策略需要的预热历史")
    confirm_next_session(scope["symbol"], day, request["trading_day"], getattr(args, "calendar_receipt", None))
    request["history"] = data.view(bundle, scope["history_start"], day)
    sys.path.insert(0, str(trade_root() / "adapters/python"))
    from quant_bridge.prepare import publish
    settings = SimpleNamespace(lab_repo=root, workspace=root, task=args.task, release=args.release,
                               broker_config=Path(args.broker_config), socket=Path(args.socket), paper=True,
                               execution_model="opening_window_v4", opening_offset_ticks=0, output=Path(args.output))
    return publish(settings, request)

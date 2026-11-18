"""研究平台只翻译 C++ 成交明细和账户快照，策略每天收到的账户也由 C++ 发来。"""
import csv
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from core import data
from core.common import dumps, require
from core.native import pinned_binary


def iso(day):
    return day[:4] + "-" + day[4:6] + "-" + day[6:]


def rows(directory, name):
    with (directory / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def yuan(units):
    return format(Decimal(units).scaleb(-4), ".2f")


def read_result(directory, bundle, rules, trace):
    bars = {bar["date"]: bar for bar in bundle["bars"]}
    symbol = bundle["metadata"]["symbol"]
    decimals = Decimal(rules["price_tick"])
    daily = []
    for row in rows(directory, "daily.csv"):
        day = iso(row["day"])
        cash, equity, receivable = (Decimal(row[key]) for key in ("cash", "equity", "receivable"))
        daily.append(dict(date=day, cash=format(cash, ".2f"), equity=format(equity, ".2f"),
                          receivable=format(receivable, ".2f"), market_value=format(equity-cash-receivable, ".2f"),
                          quantity=int(row["quantity_"+symbol]), raw_close=bars[day]["close"]))
    decisions = [dict(date=r["date"], history_end=r["date"], history_rows=r["history_rows"], **r["decision"]) for r in trace]
    window = rules["model"] == "opening_window_v4"
    slices = {}
    if window:
        for row in rows(directory, "minute_fills.csv"):
            slices.setdefault(row["order_id"], []).append(dict(minute=int(row["minute_index"]),
                quantity=int(row["quantity"]), price=str(Decimal(row["price"]).quantize(decimals))))
    orders = []
    for row in rows(directory, "orders.csv"):
        decision_day = iso(row["decision_day"])
        item = dict(id="order-"+row["id"], decision_date=decision_day, side=row["side"], quantity=int(row["quantity"]),
                    status=row["status"], reference_raw_close=bars[decision_day]["close"])
        if row["execution_day"] != "0":
            item.update(execution_date=iso(row["execution_day"]), filled_quantity=int(row["filled_quantity"]))
            if window:
                item["minute_fills"] = slices.get(row["id"], [])
        if row["reason"]:
            item["reason"] = row["reason"]
        if Decimal(row["submitted_limit"]) > 0:
            item["submitted_limit"] = row["submitted_limit"]
        orders.append(item)
    fills = []
    for row in rows(directory, "fills.csv"):
        fill = dict(id="order-"+row["order_id"], date=iso(row["day"]), side=row["side"],
                    quantity=int(row["quantity"]), price=row["price"], notional=row["notional"], fee=row["fee"])
        if window:
            fill["amount_override"] = row["notional"]
        fills.append(fill)
    ledger, quantity = [], 0
    for row in rows(directory, "ledger.csv"):
        delta = int(row["quantity_delta"])
        quantity += delta
        kind = row["kind"]
        entry = dict(date=iso(row["day"]), kind=kind, quantity_delta=delta, quantity_after=quantity,
                     cash_delta=yuan(row["cash_delta_units"]), cash_after=yuan(row["cash_after_units"]))
        if kind == "fill":
            entry["id"] = "order-"+row["order_id"]
        else:
            require(kind in ("dividend_receivable", "dividend_paid", "share_distribution"), "C++ 返回未知的公司事件")
            entry["id"] = ("pay-" if kind == "dividend_paid" else "ex-") + row["action_id"]
            if kind == "share_distribution":
                entry["kind"] = "split"
            if kind == "dividend_receivable":
                entry.update(eligible_quantity=int(row["eligible_quantity"]), gross=yuan(row["gross_dividend_units"]),
                             assumed_tax=yuan(row["dividend_tax_units"]), receivable=yuan(row["receivable_delta_units"]))
        ledger.append(entry)
    [summary] = rows(directory, "summary.csv")
    def cents(key):
        return format(Decimal(summary[key]), ".2f")
    metrics = dict(initial_equity=cents("initial_cash"), final_equity=cents("final_equity"),
                   net_profit=cents("net_profit"), max_drawdown=str(Decimal(summary["max_daily_drawdown"])),
                   trade_count=int(summary["filled"])+int(summary["partially_filled"]),
                   total_fees=summary["total_fees"] if fills else "0", ending_quantity=daily[-1]["quantity"],
                   ending_cash=cents("ending_cash"), ending_receivable=cents("ending_receivable"))
    metrics["return"] = str(Decimal(summary["total_return"]))
    return dict(daily=daily, decisions=decisions, orders=orders, fills=fills, ledger=ledger, assumptions=rules,
                metrics=metrics,
                evidence_limit="历史行情按所选模型估算成交，分钟成交量不能还原排队。")


def run(bundle, scope, rules, worker, params, scratch, timeout):
    from core.opening_window import require_window_coverage
    require_window_coverage(bundle, scope, rules)
    from core._trade_bridge import run_engine
    binary, sha = pinned_binary()
    history = data.view(bundle, scope["history_start"], scope["end"])
    with TemporaryDirectory(prefix="native-", dir=scratch) as tmp:
        directory = Path(tmp)
        frozen = directory / "bundle.json"
        frozen.write_text(dumps(bundle), encoding="utf-8")
        output = directory / "result"
        trace = run_engine(binary, frozen, directory/"market", output, scope, rules, history, worker, params, timeout)
        require((output/"run.txt").read_text().endswith("status=complete\n"), "C++ 回测未完成")
        result = read_result(output, bundle, rules, trace)
        result["backtest_engine"] = {"name": "cpp_backtest", "sha256": sha}
        return result

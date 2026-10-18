"""Trusted chronological loop; decide callback crosses the process boundary."""
from core.account import Account, quote_price, reconcile
from core.report import metrics
from core.strategy import validate_decision
from core.common import LabError, number, require
from core.data import validate, view


def execution_price(side, raw_open, rules, limit=None):
    price = quote_price(side, raw_open, rules)
    if limit is not None and ((side == "buy" and price > number(limit)) or (side == "sell" and price < number(limit))):
        return None
    return price


def run(bundle, scope, rules, decide, params):
    validate(bundle)
    account = Account(rules)
    public = view(bundle, scope["history_start"], scope["end"])
    raw = {b["date"]: b for b in bundle["bars"]}
    events = [e for e in bundle["events"] if scope["start"] <= e["record_date"] <= scope["end"]]
    for e in bundle["events"]:
        require(not (e["record_date"] < scope["start"] <= e["ex_date"]), "回测起点跨越登记/除权事件，需重新核定范围")
    history, daily, decisions, orders = [], [], [], []
    pending = None
    for row in public:
        day = row["date"]
        if day < scope["start"]:
            history.append(row)
            continue
        bar = raw[day]
        today_events = [e for e in events if e["ex_date"] == day]
        for event in today_events:
            account.ex_event(event, day)
        # Quantities were fixed yesterday. Never silently resize after a gap/event.
        if pending:
            order = pending
            pending = None
            order["execution_date"] = day
            try:
                require(not today_events, "公司事件日取消昨日订单，等待今日收盘重新决定")
                price = execution_price(order["side"], bar["open"], rules, order.get("limit"))
                require(price is not None, "滑点后超过限价，未成交")
                require(number(bar["low"]) <= price <= number(bar["high"]), "成交价超出日内范围，未成交")
                if "up_limit" in bar:
                    require(not (order["side"] == "buy" and number(bar["open"]) >= number(bar["up_limit"])), "开盘涨停，保守不成交")
                    require(not (order["side"] == "sell" and number(bar["open"]) <= number(bar["down_limit"])), "开盘跌停，保守不成交")
                    require(number(bar["down_limit"]) <= price <= number(bar["up_limit"]), "滑点价突破涨跌停")
                account.fill(order["id"], day, order["side"], order["quantity"], price)
                order["status"] = "filled"
            except LabError as exc:
                order.update(status="rejected", reason=str(exc))
        # Payment is conservatively usable only after today's opening execution.
        for event in events:
            if event["type"] == "cash_dividend" and event["pay_date"] == day:
                account.pay(event, day)
            if event["record_date"] == day:
                account.record_eligibility(event)
        history.append(row)
        decision = validate_decision(decide(history, {"quantity": account.quantity, "has_position": bool(account.quantity)}, params))
        decisions.append({"date": day, "history_end": history[-1]["date"], "history_rows": len(history), **decision})
        if decision["target"] == 1 and account.quantity == 0:
            q, side = account.order_quantity(bar["close"]), "buy"
        elif decision["target"] == 0 and account.quantity:
            q, side = account.quantity, "sell"
        else:
            q, side = 0, "hold"
        if side != "hold":
            pending = {"id": f"order-{len(orders)+1}", "decision_date": day, "side": side, "quantity": q,
                       "reference_raw_close": bar["close"], "status": "pending"}
            orders.append(pending)
            if q == 0:
                pending.update(status="rejected", reason="资金不足最小交易单位")
                pending = None
        daily.append(account.mark(day, bar["close"]))
    require(bool(daily), "回测区间没有交易日")
    if pending:
        pending.update(status="expired", reason="区间结束，没有下一交易日执行；期末持仓按市值保留")
    return {"metrics": metrics(account.initial, daily, account.fills), "decisions": decisions, "orders": orders, "fills": account.fills,
            "ledger": account.ledger, "daily": daily, "assumptions": rules,
            "evidence_limit": "工程样例；日线成交为假设，不证明可实现收益。历史可得性见数据说明。"}


def validate_result(result, bundle, scope, rules):
    """Validate a completed result; no strategy callback and no historical matching."""
    require(isinstance(result, dict), "缺少回测结果")
    for key in ("daily", "decisions", "orders", "fills", "ledger"):
        require(isinstance(result.get(key), list), f"回测缺少 {key} 明细")
    days = [d for d in bundle["calendar"] if scope["start"] <= d <= scope["end"]]
    for key in ("daily", "decisions"):
        require([r["date"] for r in result[key]] == days, f"{key} 交易日不完整或顺序错误")
    bars = {r["date"]: r for r in bundle["bars"]}
    history_days = [d for d in bundle["calendar"] if scope["history_start"] <= d <= scope["end"]]
    history_rows = {d: i+1 for i, d in enumerate(history_days)}
    for decision in result["decisions"]:
        validate_decision({k: decision[k] for k in ("target", "reason")})
        require(decision["history_end"] == decision["date"]
                and decision["history_rows"] == history_rows[decision["date"]], "策略历史范围不符")
    for row in result["daily"]:
        require(number(row["raw_close"]) == number(bars[row["date"]]["close"]), "账户估值价格与原始行情不符")
    orders = result["orders"]
    require(len({o["id"] for o in orders}) == len(orders), "订单编号重复")
    require(all(o["status"] in ("filled", "rejected", "expired") for o in orders), "回测仍有未结束订单")
    require({o["id"] for o in orders if o["status"] == "filled"} == {f["id"] for f in result["fills"]}, "订单和成交关联不完整")
    require(result.get("assumptions") == rules, "结果交易假设与输入不符")
    reconcile(rules, result["daily"], result["ledger"], result["fills"])
    require(result.get("metrics") == metrics(rules["initial_cash"], result["daily"], result["fills"]), "结果统计与账户明细不符")

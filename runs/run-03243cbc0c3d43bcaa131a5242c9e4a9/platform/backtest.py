"""Trusted chronological loop; decide callback crosses the process boundary."""
from account import Account, execution_price, metrics
from common import LabError, number, require
from data import validate, view


def validate_decision(value):
    require(isinstance(value, dict) and set(value) == {"target", "reason"}, "策略必须只返回 target 和 reason")
    require(type(value["target"]) is int and value["target"] in (0, 1), "目标只能是整数 0（空仓）或 1（持有）")
    require(isinstance(value["reason"], str) and 0 < len(value["reason"]) <= 1000, "必须提供不超过 1000 字的理由")
    return value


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
    return {"metrics": metrics(account, daily), "decisions": decisions, "orders": orders, "fills": account.fills,
            "ledger": account.ledger, "daily": daily, "assumptions": rules,
            "evidence_limit": "工程样例；日线成交为假设，不证明可实现收益。历史可得性见数据说明。"}

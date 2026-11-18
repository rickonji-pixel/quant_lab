"""Trusted chronological loop; decide callback crosses the process boundary."""
from core.account import Account, quote_price, reconcile, fees
from core.opening_limit import get_opening_limit
from core.opening_minute import MODEL, validate_minutes, match as match_minute
from core.opening_window import MODEL as WINDOW_MODEL, validate_windows, fixed_limit, match as match_window, aggregate
from core.report import metrics
from core.strategy import get_account_snapshot, get_order_side, validate_decision
from core.common import LabError, money, number, require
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
    minutes = validate_minutes(bundle)
    windows = validate_windows(bundle)
    events = [e for e in bundle["events"] if scope["start"] <= e["record_date"] <= scope["end"]]
    # Every run starts flat: pre-start record dates confer no dividend rights.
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
        # 昨日产生目标；新模型在执行时按资金和首分钟代理价格确定买入数量。
        if pending:
            order = pending
            pending = None
            order["execution_date"] = day
            if rules["model"] == WINDOW_MODEL and not today_events:
                require(day in windows, f"缺少{day}半小时分钟行情")
                window = windows[day]
                if window["open_available"] and order["side"] == "buy":
                    order["quantity"] = account.quantity_at_limit(fixed_limit(order, bar, rules))
                pieces, reason = match_window(order, window, bar, rules)
                order["minute_fills"] = pieces
                if pieces:
                    quantity, price, amount = aggregate(pieces)
                    account.fill(order["id"], day, order["side"], quantity, price, amount=amount)
                    order.update(filled_quantity=quantity, status="filled" if quantity == order["quantity"] else "partially_filled_expired")
                    if quantity != order["quantity"]:
                        order["reason"] = "execution_window_ended"
                else:
                    order.update(filled_quantity=0, status="expired", reason=reason)
            elif rules["model"] == MODEL and not today_events:
                require(day in minutes, f"缺少{day}连续竞价首分钟，不能退回日线开盘价")
                minute = minutes[day]
                if order["side"] == "buy" and minute["volume"]:
                    order["quantity"] = account.order_quantity(minute["open"])
                quantity, price, reason = match_minute(order,minute,bar,rules)
                if quantity:
                    account.fill(order["id"],day,order["side"],quantity,price)
                    order.update(filled_quantity=quantity, status="filled" if quantity == order["quantity"] else "partially_filled_expired")
                    if quantity != order["quantity"]:
                        order["reason"] = "execution_window_ended"
                else:
                    order.update(filled_quantity=0,status="rejected" if order["quantity"]<=0 and minute["volume"] else "expired",reason="insufficient_cash_at_execution" if order["quantity"]<=0 and minute["volume"] else reason)
            else:
                _legacy_execute(order, bar, today_events, rules, account, day)
        # Payment is conservatively usable only after today's opening execution.
        for event in events:
            if event["type"] == "cash_dividend" and event["pay_date"] == day:
                account.pay(event, day)
            if event["record_date"] == day:
                account.record_eligibility(event)
        history.append(row)
        snapshot = get_account_snapshot(account.quantity, account.cash, account.quantity)
        decision = validate_decision(decide(history, snapshot, params))
        decisions.append({"date": day, "history_end": history[-1]["date"], "history_rows": len(history), **decision})
        side = get_order_side(decision, account.quantity, account.quantity)
        if side != "hold":
            q = account.quantity
            if side == "buy":
                q = 0 if rules["model"] in (MODEL, WINDOW_MODEL) else account.order_quantity(bar["close"])
            pending = {"id": f"order-{len(orders)+1}", "decision_date": day, "side": side, "quantity": q,
                       "reference_raw_close": bar["close"], "status": "pending"}
            orders.append(pending)
            if q == 0 and rules["model"] not in (MODEL, WINDOW_MODEL):
                pending.update(status="rejected", reason="资金不足最小交易单位")
                pending = None
        daily.append(account.mark(day, bar["close"]))
    require(bool(daily), "回测区间没有交易日")
    if pending:
        pending.update(status="expired", reason="区间结束，没有下一交易日执行；期末持仓按市值保留")
    return {"metrics": metrics(account.initial, daily, account.fills), "decisions": decisions, "orders": orders, "fills": account.fills,
            "ledger": account.ledger, "daily": daily, "assumptions": rules,
            "evidence_limit": ("正式开盘价定限价，半小时逐分钟估算；默认跳过首分钟及跨限价分钟，不代表真实排队成交。" if rules["model"] == WINDOW_MODEL else
                               "首分钟开盘价加滑点及成交量容量估算，不还原盘口或5秒撤改；剩余数量09:31过期。" if rules["model"] == MODEL else "旧模型：日线开盘价加滑点近似成交。")}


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
        validate_decision({k: v for k, v in decision.items() if k not in ("date", "history_end", "history_rows")})
        require(decision["history_end"] == decision["date"]
                and decision["history_rows"] == history_rows[decision["date"]], "策略历史范围不符")
    for row in result["daily"]:
        require(number(row["raw_close"]) == number(bars[row["date"]]["close"]), "账户估值价格与原始行情不符")
    orders = result["orders"]
    require(len({o["id"] for o in orders}) == len(orders), "订单编号重复")
    require(all(o["status"] in ("filled", "partially_filled_expired", "rejected", "expired") for o in orders), "回测仍有未结束订单")
    require({o["id"] for o in orders if o["status"] in ("filled", "partially_filled_expired")} == {f["id"] for f in result["fills"]}, "订单和成交关联不完整")
    by_id = {o["id"]: o for o in orders}
    if rules["model"] == "opening_limit_v2":
        for fill in result["fills"]:
            order = by_id[fill["id"]]
            bar = bars[order["execution_date"]]
            limit = get_opening_limit(order["side"], bar["open"], rules,
                                      upper_limit=bar.get("up_limit"), lower_limit=bar.get("down_limit"), limit=order.get("limit"))
            require(number(order["submitted_limit"]) == limit, "委托限价与开盘规则不一致")
            require(number(fill["price"]) <= limit if order["side"] == "buy" else number(fill["price"]) >= limit, "成交超过委托限价")
    if rules["model"] == MODEL:
        minutes = validate_minutes(bundle)
        for fill in result["fills"]:
            order = by_id[fill["id"]]
            if result.get("backtest_engine"):
                quantity = fill["quantity"]
                minute = minutes[fill["date"]]
                require(0 < quantity == order["filled_quantity"] <= number(minute["volume"])*number(rules["minute_participation"])
                        and number(minute["low"]) <= number(fill["price"]) <= number(minute["high"]), "首分钟成交超出行情量价范围")
            else:
                quantity,price,_ = match_minute(dict(order),minutes[fill["date"]],bars[fill["date"]],rules)
                require(fill["quantity"] == quantity == order["filled_quantity"] and number(fill["price"]) == price, "首分钟成交与执行假设不一致")
            require(order["status"] == ("filled" if quantity == order["quantity"] else "partially_filled_expired"), "部分成交状态不一致")
    if rules["model"] == WINDOW_MODEL:
        windows = validate_windows(bundle)
        fills_by_id = {f["id"]: f for f in result["fills"]}
        for order in orders:
            day = order.get("execution_date")
            if day is None or any(e["ex_date"] == day and scope["start"] <= e["record_date"] <= scope["end"] for e in bundle["events"]):
                continue
            require("minute_fills" in order, "半小时订单缺少分钟成交明细，未成交也须保留空列表")
            if result.get("backtest_engine") and order["status"] == "rejected":
                require(not order["minute_fills"] and order["filled_quantity"] == 0 and order["id"] not in fills_by_id,
                        "风控已拒绝的订单不能有成交")
                continue
            pieces = order["minute_fills"]
            if result.get("backtest_engine"):
                # 审核引擎给出的事实，不在 Python 内重新生成成交。C++ 已在输出前校验撮合全貌。
                indices = [piece["minute"] for piece in pieces]
                require(indices == sorted(set(indices)), "分钟成交切片重复或乱序")
                for piece in pieces:
                    i = piece["minute"]
                    require(type(i) is int and rules["submission_delay_minutes"] <= i < len(windows[day]["minutes"]),
                            "成交切片越过执行窗口")
                    minute = windows[day]["minutes"][i]
                    price = number(piece["price"])
                    cap = number(order["submitted_limit"])
                    require(windows[day]["open_available"] and number(minute["low"]) <= price <= number(minute["high"])
                            and (price <= cap if order["side"] == "buy" else price >= cap)
                            and 0 < piece["quantity"] <= number(minute["volume"])*number(rules["minute_participation"]),
                            "成交切片超出限价、行情或参与量")
            else:
                expected, _ = match_window(dict(order), windows[day], bars[day], rules)
                require(pieces == expected, "分钟成交切片与规则不符")
            if pieces:
                quantity, price, amount = aggregate(pieces)
                fill = fills_by_id.get(order["id"])
                require(fill is not None and fill["quantity"] == order["filled_quantity"] == quantity
                        and number(fill["price"]) == price and number(fill["notional"]) == amount,
                        "半小时累计成交与切片不符")
                require(number(order["submitted_limit"]) == fixed_limit(order, bars[day], rules), "正式开盘价限价不符")
                require(order["status"] == ("filled" if quantity == order["quantity"] else "partially_filled_expired"), "半小时订单终态与成交数量不一致")
            else:
                require((order["status"] == "expired" or (result.get("backtest_engine") and order["status"] == "rejected")) and order["filled_quantity"] == 0
                        and order["id"] not in fills_by_id, "未成交订单不能保留成交或成交终态")
    require(result.get("assumptions") == rules, "结果交易假设与输入不符")
    reconcile(rules, result["daily"], result["ledger"], result["fills"])
    require(result.get("metrics") == metrics(rules["initial_cash"], result["daily"], result["fills"]), "结果统计与账户明细不符")


def _legacy_execute(order, bar, today_events, rules, account, day):
    try:
        require(not today_events, "公司事件日取消昨日订单，等待今日收盘重新决定")
        limit = order.get("limit")
        if rules["model"] == "opening_limit_v2":
            # 9:25先定委托限价、检查资金；9:30的实际成交价格另外估算。
            limit = get_opening_limit(order["side"], bar["open"], rules,
                                      upper_limit=bar.get("up_limit"), lower_limit=bar.get("down_limit"), limit=limit)
            order["submitted_limit"] = str(limit)
            if order["side"] == "buy":
                reserved = money(limit * order["quantity"])
                require(account.cash >= reserved + fees(reserved, "buy", rules), "9:25按委托限价预留资金不足")
        price = execution_price(order["side"], bar["open"], rules, limit)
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

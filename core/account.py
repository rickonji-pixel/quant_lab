"""Account quantities, fees, confirmed fills, corporate events and reconciliation."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from core.common import LabError, money, number, require


def validate_rules(r):
    fields = {"initial_cash", "lot_size", "commission", "minimum_fee", "sell_tax", "transfer_fee", "slippage", "invest_fraction", "dividend_tax", "price_tick", "model"}
    require(r.get("model") in ("next_open_v1", "opening_limit_v2", "opening_book_v3", "opening_window_v4"), "不支持的成交模型")
    if r["model"] == "opening_limit_v2":
        fields.add("opening_offset_ticks")
        offset = r.get("opening_offset_ticks")
        require(type(offset) is int and 0 <= offset < (1 << 63), "开盘限价档数必须为非负整数")
    if r["model"] == "opening_book_v3":
        fields.update({"max_chase", "minute_participation", "retry_seconds", "execution_seconds"})
        require(0 <= number(r.get("max_chase")) < 1, "追价上限必须在[0,1)内")
        require(0 < number(r.get("minute_participation")) <= 1, "分钟成交量参与率必须在(0,1]内")
        require(type(r.get("retry_seconds")) is int and 0 < r["retry_seconds"] <= 60, "重报间隔错误")
        require(r.get("execution_seconds") == 60, "分钟回测只支持首分钟执行窗口")
    if r["model"] == "opening_window_v4":
        fields.update({"max_chase", "minute_participation", "execution_seconds",
                       "crossing_volume_fraction", "submission_delay_minutes"})
        require(0 <= number(r.get("max_chase")) < 1, "价格上限比例非法")
        require(0 < number(r.get("minute_participation")) <= 1, "分钟参与率非法")
        require(0 <= number(r.get("crossing_volume_fraction")) <= 1, "跨限价分钟容量折扣非法")
        require(type(r.get("submission_delay_minutes")) is int and 1 <= r["submission_delay_minutes"] < 30,
                "分钟估算至少跳过下单所在的首分钟")
        require(r.get("execution_seconds") == 1800, "半小时模型固定9:30—10:00")
    require(set(r) == fields, "交易假设字段不完整或有未支持字段")
    require(number(r["initial_cash"]) > 0, "初始现金必须为正")
    require(type(r["lot_size"]) is int and r["lot_size"] > 0, "交易单位必须为正整数")
    for k in ("commission", "sell_tax", "transfer_fee", "slippage", "dividend_tax"):
        require(0 <= number(r[k]) < 1, f"{k} 必须在 0 到 1 之间")
    require(0 < number(r["invest_fraction"]) <= 1, "资金使用比例必须在 0 到 1 之间")
    require(number(r["minimum_fee"]) >= 0 and number(r["price_tick"]) > 0, "最低费用或价格单位错误")
    return r


def fees(notional, side, rules):
    return money(max(number(rules["minimum_fee"]), notional * number(rules["commission"]))) + money(notional * number(rules["transfer_fee"])) + (money(notional * number(rules["sell_tax"])) if side == "sell" else Decimal(0))


def quote_price(side, reference_price, rules):
    require(side in ("buy", "sell"), "买卖方向错误")
    sign = 1 if side == "buy" else -1
    tick = number(rules["price_tick"])
    require(number(reference_price) > 0, "价格参考值必须为正")
    price = number(reference_price) * (1 + sign * number(rules["slippage"]))
    price = (price / tick).to_integral_value(rounding=ROUND_CEILING if side == "buy" else ROUND_FLOOR) * tick
    require(price > 0, "滑点后的价格无效")
    return price


class Account:
    def __init__(self, rules):
        self.rules = validate_rules(rules)
        self.initial = money(rules["initial_cash"])
        self.cash = self.initial
        self.quantity = 0
        self.fee_total = Decimal(0)
        self.receivables = {}
        self.entitlements = {}
        self.ledger = []
        self.fills = []
        self._ids = {}

    def _record(self, entry):
        self.ledger.append({**entry, "cash_after": str(self.cash), "quantity_after": self.quantity})
        require(self.cash >= 0 and self.quantity >= 0, "账户出现负现金或负持仓")
        require(self.initial + sum(number(x["cash_delta"]) for x in self.ledger) == self.cash, "资金流水不平")
        require(sum(x["quantity_delta"] for x in self.ledger) == self.quantity, "持仓流水不平")

    def fill(self, fill_id, day, side, quantity, price, *, amount=None):
        require(type(quantity) is int and quantity > 0, "成交数量必须为正整数")
        require(side in ("buy", "sell") and number(price) > 0, "成交方向或价格错误")
        item = {"id": fill_id, "date": day, "side": side, "quantity": quantity, "price": str(number(price))}
        if amount is not None:
            amount = money(amount)
            require(amount > 0 and 0 <= amount - quantity * number(price) < quantity * Decimal("0.0001"),
                    "累计金额与舍入后的成交均价不符")
            item["amount_override"] = str(amount)
        if fill_id in self._ids:
            require(self._ids[fill_id] == item, "同成交编号内容冲突")
            return False
        notional = money(quantity * number(price)) if amount is None else amount
        fee = fees(notional, side, self.rules)
        if side == "buy":
            require(quantity % self.rules["lot_size"] == 0, "买入数量不满足交易单位")
            require(self.cash >= notional + fee, "现金不足，拒绝整笔订单，不缩量")
            cash_delta, quantity_delta = -notional-fee, quantity
        else:
            require(quantity <= self.quantity, "可卖数量不足")
            require(self.cash + notional >= fee, "卖出所得不足以支付费用")
            cash_delta, quantity_delta = notional-fee, -quantity
        self.cash += cash_delta
        self.quantity += quantity_delta
        self.fee_total += fee
        self._ids[fill_id] = item
        self.fills.append({**item, "notional": str(notional), "fee": str(fee)})
        self._record({"id": fill_id, "date": day, "kind": "fill", "cash_delta": str(cash_delta), "quantity_delta": quantity_delta})
        return True

    def order_quantity(self, raw_close):
        price = quote_price("buy", raw_close, self.rules)
        if self.rules["model"] == "opening_limit_v2":
            # 昨日估量也留出报价余量；仍不能预知明日跳空，执行日不足则明确拒单。
            from core.opening_limit import get_opening_limit
            price = max(price, get_opening_limit("buy", raw_close, self.rules))
        budget = self.cash * number(self.rules["invest_fraction"])
        lot = self.rules["lot_size"]
        q = int(budget / (price * lot)) * lot
        while q > 0 and money(q*price) + fees(money(q*price), "buy", self.rules) > budget:
            q -= lot
        return q

    def quantity_at_limit(self, limit):
        """按最坏成交价格和一次委托费用预算；二分求最大可支付整手数。"""
        price, budget, lot = number(limit), self.cash * number(self.rules["invest_fraction"]), self.rules["lot_size"]
        require(price > 0, "委托限价必须为正")
        left, right = 0, int(budget / price / lot)
        while left < right:
            mid = (left + right + 1) // 2
            amount = money(mid * lot * price)
            if amount + fees(amount, "buy", self.rules) <= budget:
                left = mid
            else:
                right = mid - 1
        return left * lot

    def record_eligibility(self, event):
        key = event["id"]
        require(key not in self.entitlements, "登记事件重复")
        self.entitlements[key] = self.quantity

    def ex_event(self, event, day):
        key = event["id"]
        require(key in self.entitlements, "缺少登记日资格记录")
        q = self.entitlements[key]
        require("ex-"+key not in self._ids, "除权事件重复")
        self._ids["ex-"+key] = event
        if event["type"] == "cash_dividend":
            gross = money(q * number(event["cash_per_share"]))
            tax = money(gross * number(self.rules["dividend_tax"]))
            self.receivables[key] = gross - tax
            self._record({"id": "ex-"+key, "date": day, "kind": "dividend_receivable", "cash_delta": "0", "quantity_delta": 0,
                          "eligible_quantity": q, "gross": str(gross), "assumed_tax": str(tax), "receivable": str(gross-tax)})
        else:
            delta = q * (event["ratio"] - 1)
            self.quantity += delta
            self._record({"id": "ex-"+key, "date": day, "kind": "split", "cash_delta": "0", "quantity_delta": delta})

    def pay(self, event, day):
        key = event["id"]
        require(key in self.receivables, "应收分红不存在或已支付")
        amount = self.receivables.pop(key)
        self.cash += amount
        self._record({"id": "pay-"+key, "date": day, "kind": "dividend_paid", "cash_delta": str(amount), "quantity_delta": 0})

    def mark(self, day, raw_close):
        receivable = sum(self.receivables.values(), Decimal(0))
        market = money(self.quantity * number(raw_close))
        return {"date": day, "cash": str(self.cash), "quantity": self.quantity, "raw_close": str(raw_close), "market_value": str(market),
                "receivable": str(receivable), "equity": str(self.cash + receivable + market)}


def reconcile(rules, daily, ledger, fills):
    """Reconcile saved account facts, without making any execution decisions."""
    cash, quantity, receivables = money(rules["initial_cash"]), 0, {}
    fill_by_id = {x["id"]: x for x in fills}
    require(len(fill_by_id) == len(fills), "成交编号重复")
    seen, matched, index = set(), set(), 0
    for row in daily:
        while index < len(ledger) and ledger[index]["date"] == row["date"]:
            entry = ledger[index]
            require(entry["id"] not in seen, "账本编号重复")
            seen.add(entry["id"])
            delta = number(entry["cash_delta"])
            require(type(entry["quantity_delta"]) is int, "持仓变动必须为整数")
            if entry["kind"] == "fill":
                fill = fill_by_id.get(entry["id"])
                require(fill is not None and fill["date"] == row["date"], "账本缺少对应成交")
                q, side = fill["quantity"], fill["side"]
                require(type(q) is int and q > 0 and side in ("buy", "sell"), "成交内容错误")
                notional = money(q * number(fill["price"]))
                if "amount_override" in fill:
                    notional = number(fill["amount_override"])
                    require(notional == money(notional) and notional > 0
                            and 0 <= notional - q * number(fill["price"]) < q * Decimal("0.0001"),
                            "累计金额与成交均价不一致")
                fee = fees(notional, side, rules)
                require(number(fill["notional"]) == notional and number(fill["fee"]) == fee, "成交金额或费用不符")
                require(delta == (-notional-fee if side == "buy" else notional-fee)
                        and entry["quantity_delta"] == (q if side == "buy" else -q), "成交与账本不符")
                matched.add(entry["id"])
            elif entry["kind"] == "dividend_receivable":
                amount = number(entry["receivable"])
                require(amount >= 0 and number(entry["gross"])-number(entry["assumed_tax"]) == amount
                        and delta == 0 and entry["quantity_delta"] == 0, "应收分红记录不符")
                receivables[entry["id"].removeprefix("ex-")] = amount
            elif entry["kind"] == "dividend_paid":
                key = entry["id"].removeprefix("pay-")
                require(key in receivables and delta == receivables.pop(key)
                        and entry["quantity_delta"] == 0, "分红到账与应收不符")
            else:
                require(entry["kind"] == "split" and delta == 0 and entry["quantity_delta"] >= 0, "不支持的账本记录")
            cash += delta
            quantity += entry["quantity_delta"]
            require(cash >= 0 and quantity >= 0 and cash == number(entry["cash_after"])
                    and quantity == entry["quantity_after"], "资金或持仓流水不平")
            index += 1
        receivable = sum(receivables.values(), Decimal(0))
        market = money(quantity * number(row["raw_close"]))
        require(cash == number(row["cash"]) and quantity == row["quantity"]
                and receivable == number(row["receivable"]) and market == number(row["market_value"])
                and cash+receivable+market == number(row["equity"]), "每日资产与账本不符")
    require(index == len(ledger) and matched == set(fill_by_id), "账本或成交存在未关联记录")


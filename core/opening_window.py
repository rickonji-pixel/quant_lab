"""半小时固定限价成交估算。

信号在昨日收盘产生。正式开盘价只负责确定今天的委托限价；随后按时间顺序
读取30根未复权分钟线，绝不把这些分钟线交给昨日策略。默认跳过第一分钟，
避免把9:30下单到达前的成交量分配给自己。跨越限价的分钟只允许使用显式配置
的折扣容量；默认折扣为0，即不凭一次触价猜测排队成交。
"""
from decimal import Decimal, ROUND_FLOOR
from core.common import number, require, money
from core.account import quote_price
from core.opening_minute import chase_limit

MODEL = "opening_window_v4"
MINUTES = 30


def minute_time(index):
    value = 9 * 60 + 30 + index
    return f"{value // 60:02d}:{value % 60:02d}:00"


def validate_windows(bundle):
    section = bundle.get("execution_window_minutes")
    if section is None:
        return {}
    require(section.get("price_type") == "raw" and section.get("volume_unit") == "share"
            and section.get("auction_excluded") is True and bool(section.get("source")),
            "半小时行情必须注明来源、未复权、股单位并排除集合竞价")
    daily = {b["date"]: b for b in bundle["bars"]}
    windows = {}
    for row in section["bars"]:
        day, index = row["date"], row["index"]
        require(day in daily and type(index) is int and 0 <= index < MINUTES,
                "半小时分钟日期或序号错误")
        require(row.get("start") == minute_time(index) and row.get("end") == minute_time(index + 1),
                "半小时分钟时间区间错误")
        slots = windows.setdefault(day, [None] * MINUTES)
        require(slots[index] is None, "半小时分钟重复")
        volume = row["volume"]
        require(type(volume) is int and 0 <= volume < (1 << 63), "分钟成交量须为非负整数股")
        o, h, l, c = (number(row[k]) for k in ("open", "high", "low", "close"))
        require((volume == 0 and o == h == l == c == 0)
                or (volume > 0 and 0 < l <= min(o, c) <= max(o, c) <= h), "分钟量价关系错误")
        require(not volume or number(daily[day]["low"]) <= l <= h <= number(daily[day]["high"]),
                "分钟价格超出日线")
        slots[index] = row
    availability = section.get("official_open_known_by_0930", {})
    require(set(availability) == set(windows) and all(type(x) is bool for x in availability.values()),
            "须逐日说明正式开盘价是否截至9:30已产生，不能把日线开盘价当成盘前已知")
    for day, slots in windows.items():
        require(all(m is not None for m in slots), f"{day}缺少半小时分钟，零成交也须明确记录")
        total = number(daily[day]["volume"]) * (100 if bundle["metadata"]["volume_unit"] == "hand_100_shares" else 1)
        require(sum(m["volume"] for m in slots) <= total, "半小时成交量超过全天")
    return {day: dict(minutes=slots, open_available=availability[day]) for day, slots in windows.items()}


def require_window_coverage(bundle, scope, rules):
    if rules["model"] != MODEL:
        return
    known = bundle.get("execution_window_minutes", {}).get("official_open_known_by_0930", {})
    missing = [day for day in bundle["calendar"] if scope["start"] <= day <= scope["end"] and day not in known]
    require(not missing, f"半小时撮合缺少 {len(missing)} 个交易日的分钟行情，最早缺失 {missing[:5]}；先补齐数据版本")


def fixed_limit(order, daily, rules):
    """策略额外限价、涨跌停价格都只能收紧委托边界。"""
    side = order["side"]
    price = chase_limit(daily["open"], side, rules)
    bounds = [price]
    if order.get("limit") is not None:
        bounds.append(number(order["limit"]))
    key = "up_limit" if side == "buy" else "down_limit"
    if daily.get(key):
        bounds.append(number(daily[key]))
    return min(bounds) if side == "buy" else max(bounds)


def match(order, window, daily, rules):
    """按分钟返回成交切片；同一委托的费用最终按累计金额计算一次。

    切片只是模型结果，整根在限价内也不是实盘保证；参与率负责约束订单规模。
    均价不能替代累计成交金额：后者用于账户扣款，避免均价舍入引起金额误差。
    """
    if not window["open_available"]:
        return [], "official_open_not_available_at_submission"
    cap = fixed_limit(order, daily, rules)
    order["submitted_limit"] = str(cap)
    left = order["quantity"]
    side = order["side"]
    fills = []
    for index, minute in enumerate(window["minutes"]):
        if index < rules["submission_delay_minutes"] or not minute["volume"] or left <= 0:
            continue
        o, h, l = (number(minute[k]) for k in ("open", "high", "low"))
        # 涨跌停一字价的队列不能靠分钟成交量证明自己排得到。
        if (side == "buy" and daily.get("up_limit") and l >= number(daily["up_limit"])) or (
            side == "sell" and daily.get("down_limit") and h <= number(daily["down_limit"])):
            continue
        inside = h <= cap if side == "buy" else l >= cap
        touches = l <= cap if side == "buy" else h >= cap
        if not touches:
            continue
        discount = Decimal(1) if inside else number(rules["crossing_volume_fraction"])
        capacity = int(minute["volume"] * number(rules["minute_participation"]) * discount)
        quantity = min(left, capacity)
        if side == "buy":
            quantity = quantity // rules["lot_size"] * rules["lot_size"]
        if not quantity:
            continue
        # 全根在界内时，用分钟开盘加不利滑点估价。跨界成交按限价估价。
        price = quote_price(side, o, rules) if inside else cap
        if not l <= price <= h or (price > cap if side == "buy" else price < cap):
            continue
        fills.append(dict(minute=index, quantity=quantity, price=str(price)))
        left -= quantity
    return fills, "" if fills else "no_eligible_window_liquidity"


def aggregate(fills):
    quantity = sum(f["quantity"] for f in fills)
    amount = sum((money(f["quantity"] * number(f["price"])) for f in fills), Decimal(0))
    average = (amount / quantity).quantize(Decimal("0.0001"), rounding=ROUND_FLOOR)
    return quantity, average, amount

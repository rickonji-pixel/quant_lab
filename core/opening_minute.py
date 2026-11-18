"""首分钟成交估算：日线产生信号，独立的未复权分钟数据负责估计执行结果。

一分钟只有开高低收和总量，不能还原卖一价、排队和5秒撤单。因此只做一次
带滑点、固定追价边界和成交量容量的估算；剩余数量到09:31过期。
"""

from decimal import ROUND_FLOOR, ROUND_CEILING
from core.common import number, require
from core.account import quote_price

MODEL = "opening_book_v3"


def validate_minutes(bundle):
    section = bundle.get("execution_minutes")
    if section is None:
        return {}
    require(
        section.get("price_type") == "raw" and section.get("volume_unit") == "share",
        "执行分钟须为未复权价格、成交量单位为股",
    )
    require(
        section.get("auction_excluded") is True and bool(section.get("source")),
        "必须注明分钟来源并明确排除集合竞价",
    )
    daily = {b["date"]: b for b in bundle["bars"]}
    result = {}
    for row in section["bars"]:
        day = row["date"]
        require(day in daily and day not in result, "分钟日期缺日线或重复")
        require(
            row.get("start") == "09:30:00" and row.get("end") == "09:31:00",
            "只接受连续竞价[09:30,09:31)区间",
        )
        volume = row["volume"]
        require(
            type(volume) is int and 0 <= volume < (1 << 63),
            "分钟成交量必须为非负整数股",
        )
        daily_volume = number(daily[day]["volume"]) * (
            100 if bundle["metadata"]["volume_unit"] == "hand_100_shares" else 1
        )
        require(volume <= daily_volume, "首分钟成交量超过全天")
        o, h, l, c = (number(row[k]) for k in ("open", "high", "low", "close"))
        require(
            (volume == 0 and o == h == l == c == 0)
            or (volume > 0 and 0 < l <= min(o, c) <= max(o, c) <= h),
            "分钟量价关系错误",
        )
        require(
            volume == 0
            or number(daily[day]["low"]) <= l <= h <= number(daily[day]["high"]),
            "分钟价格超出日线范围",
        )
        result[day] = row
    return result


def chase_limit(reference, side, rules):
    tick, price = number(rules["price_tick"]), number(reference)
    require(price > 0 and price % tick == 0, "分钟参考价必须在合法档位")
    rate = number(rules["max_chase"])
    return (price * (1 + rate if side == "buy" else 1 - rate) / tick).to_integral_value(
        rounding=ROUND_FLOOR if side == "buy" else ROUND_CEILING
    ) * tick


def match(order, minute, daily, rules):
    """返回(实际成交股数,价格,原因)。成交量上限是容量假设，绝非成交保证。"""
    if minute["volume"] == 0:
        return 0, None, "no_continuous_trade"
    side, reference = order["side"], number(minute["open"])
    cap = chase_limit(reference, side, rules)
    if order.get("limit") is not None:
        cap = (
            min(cap, number(order["limit"]))
            if side == "buy"
            else max(cap, number(order["limit"]))
        )
    order["submitted_limit"] = str(
        cap
    )  # 分钟估算中的最终价格边界，不冒充真实首笔报单限价。
    if (
        side == "buy"
        and daily.get("up_limit")
        and reference >= number(daily["up_limit"])
    ) or (
        side == "sell"
        and daily.get("down_limit")
        and reference <= number(daily["down_limit"])
    ):
        return 0, None, "locked_price_limit"
    price = quote_price(side, reference, rules)
    if (side == "buy" and price > cap) or (side == "sell" and price < cap):
        return 0, None, "chase_limit_exceeded"
    if (
        not number(minute["low"]) <= price <= number(minute["high"])
        or (daily.get("up_limit") and price > number(daily["up_limit"]))
        or (daily.get("down_limit") and price < number(daily["down_limit"]))
    ):
        return 0, None, "outside_first_minute_range"
    capacity = int(minute["volume"] * number(rules["minute_participation"]))
    quantity = min(order["quantity"], capacity)
    if side == "buy":
        quantity = quantity // rules["lot_size"] * rules["lot_size"]
    return quantity, price, "" if quantity else "minute_volume_capacity"

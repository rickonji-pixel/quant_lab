"""开盘集合竞价结束后的限价规则。只定委托价，不决定成交价，也不使用卖一价。"""
from decimal import Decimal
from core.common import number, require


def get_opening_limit(side, raw_open, rules, *, upper_limit=None, lower_limit=None, limit=None):
    """买入开盘价加x档、卖出减x档；当日涨跌停与策略原有限价只会收紧报价。

    回测中的raw_open代表执行日9:25已知的未复权开盘价。滑点是另一项成交假设，
    不能把“给3档价格余量”直接当作“实际每次多付3档”。
    """
    require(side in ("buy", "sell"), "买卖方向错误")
    tick, opening = number(rules["price_tick"]), number(raw_open)
    offset = rules["opening_offset_ticks"]
    require(type(offset) is int and 0 <= offset < (1 << 63), "开盘限价档数必须为非负整数")
    require(tick > 0 and opening > 0 and opening % tick == 0, "开盘价必须为有效价格档位")
    upper = number(upper_limit) if upper_limit is not None else None
    lower = number(lower_limit) if lower_limit is not None else None
    cap = number(limit) if limit is not None else None
    require(upper is None or (upper >= opening and upper % tick == 0), "开盘价超过涨停边界")
    require(lower is None or (0 < lower <= opening and lower % tick == 0), "开盘价低于跌停边界")
    require(cap is None or (cap > 0 and cap % tick == 0), "策略限价必须为有效价格档位")
    price = opening + (1 if side == "buy" else -1) * offset * tick
    if side == "buy":
        price = min(v for v in (price, upper, cap) if v is not None)
    else:
        price = max(v for v in (price, lower, cap, tick) if v is not None)
    require(0 < price * Decimal(10000) < (1 << 63), "开盘委托限价溢出")
    return price

"""Versioned raw data, adjustment factors, explicit event coverage."""
from copy import deepcopy
from pathlib import Path
from core.common import date, digest, immutable_text, dumps, number, read_json, require

ALGORITHM = "raw_times_daily_factor_v1"
BAR_FIELDS = {"date", "open", "high", "low", "close", "volume", "amount", "available_date", "up_limit", "down_limit"}
PUBLIC_FIELDS = {"date", "raw_open", "raw_high", "raw_low", "raw_close", "open", "high", "low", "close", "factor", "volume", "amount"}


def ordered_unique(rows, field, label):
    days = [date(r[field]) for r in rows]
    require(days == sorted(set(days)), f"{label}日期重复或未按升序排列")
    return dict(zip(days, rows))


def validate(bundle):
    m = bundle["metadata"]
    require(m["frequency"] == "1d" and m["price_type"] == "raw", "只支持日线原始行情")
    require(m["volume_unit"] in ("share", "hand_100_shares"), "必须明确原始成交量单位")
    require(m["amount_unit"] in ("CNY", "thousand_CNY"), "必须明确成交额单位")
    require(m["kind"] in ("real", "synthetic"), "必须明确真实或手工数据")
    require(m["event_coverage"] == "reviewed", "公司事件尚未核定，停止执行")
    require(m.get("source") and m.get("event_evidence"), "缺少数据来源或事件核定依据")
    require(m.get("history_availability") in ("verified", "retrospective_assumption"), "缺少历史可得性说明")
    calendar = bundle["calendar"]
    require(calendar and calendar == sorted(set(calendar)), "交易日历为空、重复或无序")
    for d in calendar:
        date(d)
    bars = ordered_unique(bundle["bars"], "date", "行情")
    factors = ordered_unique(bundle["factors"], "date", "复权因子")
    # Stage 1 deliberately blocks suspensions instead of inventing a valuation price.
    require(not bundle.get("suspensions"), "当前版本不支持停牌期间估值，明确阻断")
    require(set(bars) == set(calendar), f"行情与交易日历不一致，缺失={sorted(set(calendar)-set(bars))}，多余={sorted(set(bars)-set(calendar))}")
    require(set(factors) == set(bars), "复权因子必须逐日完整覆盖行情")
    for d, b in bars.items():
        require(set(b) <= BAR_FIELDS, "发现未声明衍生字段；不能把未来标签塞进行情")
        require(date(b["available_date"]) <= d, "行情包含当日尚未可用的输入")
        o, h, l, c = (number(b[k]) for k in ("open", "high", "low", "close"))
        require(0 < l <= min(o, c) <= max(o, c) <= h, "开高低收价格关系错误")
        require(number(b["volume"]) > 0 and number(b["amount"]) >= 0, "成交量必须为正，成交额不得为负")
        if m["kind"] == "real":
            require(0 < number(b["down_limit"]) <= l <= h <= number(b["up_limit"]), "涨跌停价格缺失或不一致")
        f = factors[d]
        require(number(f["factor"]) > 0, "复权因子必须为正")
        require(date(f["effective_date"]) <= d and date(f["available_date"]) <= d, "复权因子包含未来生效/可用信息")
    events = bundle["events"]
    require(len({e["id"] for e in events}) == len(events), "公司事件编号重复")
    effective = set()
    for e in events:
        require(e["type"] in ("cash_dividend", "split"), "不支持的公司事件，停止执行")
        ex = date(e["ex_date"])
        require(ex in bars, "事件生效日不在数据覆盖内")
        require(date(e["announced_date"]) <= date(e["record_date"]) < ex, "公告、登记、除权时点错误")
        require(e["record_date"] in bars, "事件登记日缺行情")
        require(calendar.index(ex) == calendar.index(e["record_date"])+1, "当前仅支持登记后下一交易日除权的事件")
        require(e["ex_date"] not in effective, "同日多项事件暂不支持")
        effective.add(ex)
        if e["type"] == "cash_dividend":
            require(date(e["pay_date"]) >= ex and e["pay_date"] in bars, "分红支付日必须覆盖且不早于除息日")
            require(number(e["cash_per_share"]) > 0, "每股分红必须为正")
        else:
            require(type(e["ratio"]) is int and e["ratio"] >= 2, "只支持整数倍拆股，不支持合股/碎股")
            require(e["list_date"] == ex, "仅支持除权日即可交易的拆股")
    previous = None
    for d, f in factors.items():
        if previous is not None and number(f["factor"]) != previous:
            require(d in effective, "复权因子变化却缺少已核定公司事件")
        previous = number(f["factor"])
    for e in events:
        i = calendar.index(e["ex_date"])
        require(i > 0, "事件前置历史缺失")
        old = number(factors[calendar[i-1]]["factor"])
        new = number(factors[e["ex_date"]]["factor"])
        if e["type"] == "split":
            require(abs(new / old - e["ratio"]) < number("0.0002"), "拆股比例与因子不一致")
        else:
            prev_close = number(bars[calendar[i-1]]["close"])
            require(number(e["cash_per_share"]) < prev_close, "分红金额异常")
            expected = prev_close / (prev_close - number(e["cash_per_share"]))
            require(abs(new / old - expected) < number("0.0002"), "现金分红与复权因子不一致")
    from core.opening_minute import validate_minutes
    validate_minutes(bundle)
    from core.opening_window import validate_windows
    validate_windows(bundle)
    return bundle


def save_version(root, bundle):
    validate(bundle)
    version = digest(bundle)
    path = Path(root) / "data" / f"{version}.json"
    if path.exists():
        require(read_json(path) == bundle, "数据内容指纹冲突")
    else:
        immutable_text(path, dumps(bundle) + "\n")
    return version


def load_version(root, version):
    require(isinstance(version, str) and len(version) == 64 and all(c in "0123456789abcdef" for c in version), "无效数据版本")
    b = read_json(Path(root) / "data" / f"{version}.json")
    require(digest(b) == version, "已保存数据遭到修改")
    return validate(b)


def view(bundle, start, end):
    """Project only allowed fields, never propagate arbitrary input keys."""
    factors = {x["date"]: x for x in bundle["factors"]}
    result = []
    for b in bundle["bars"]:
        if not start <= b["date"] <= end:
            continue
        factor = number(factors[b["date"]]["factor"])
        r = {"date": b["date"], "factor": str(factor), "volume": b["volume"], "amount": b["amount"]}
        for field in ("open", "high", "low", "close"):
            r["raw_" + field] = b[field]
            r[field] = str(number(b[field]) * factor)
        result.append(r)
    return result


def inspect(bundle, start, end, fields=None):
    fields = fields or sorted(PUBLIC_FIELDS)
    require(isinstance(fields, list) and set(fields) <= PUBLIC_FIELDS, "请求字段不在允许范围")
    rows = view(bundle, start, end)
    return {"metadata": deepcopy(bundle["metadata"]), "adjustment_algorithm": ALGORITHM,
            "start": start, "end": end, "rows": len(rows), "missing": [],
            "data": [{k: r[k] for k in fields} for r in rows],
            "events": [e for e in bundle["events"] if start <= e["ex_date"] <= end]}

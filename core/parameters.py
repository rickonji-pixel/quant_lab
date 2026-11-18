"""Declared parameter domains and deterministic, one-at-a-time sensitivity checks."""
from copy import deepcopy
from decimal import ROUND_CEILING, localcontext
import math
from statistics import median

from core.common import digest, dumps, number, require

NO_PARAMETERS = {"version": 1, "complete": True, "note": "本策略没有可调整参数",
                 "fields": [], "constraints": []}
MAX_CASES = 20


def leaves(value, path=()):
    if isinstance(value, dict):
        return [item for key in sorted(value) for item in leaves(value[key], path+(key,))]
    if isinstance(value, list):
        return [item for i, child in enumerate(value) for item in leaves(child, path+(i,))]
    return [(path, value)]


def at(params, path):
    node = params
    for key in path:
        require((isinstance(node, dict) and isinstance(key, str) and key in node)
                or (isinstance(node, list) and type(key) is int and 0 <= key < len(node)), "参数路径不存在")
        node = node[key]
    return node


def path_key(path):
    require(isinstance(path, list) and 1 <= len(path) <= 16
            and all((isinstance(k, str) and bool(k)) or (type(k) is int and k >= 0) for k in path),
            "参数路径须为非空键名/列表下标数组")
    return tuple(path)


def scalar(value):
    return type(value) in (str, bool, int, float) and (type(value) is not float or math.isfinite(value))


def numeric(value):
    require(type(value) in (int, float) and (type(value) is not float or math.isfinite(value)),
            "参数数值必须是有限数字，不能使用字符串或布尔值")
    return number(value)


def precision(*values):
    # Parameter magnitudes and legal steps may be very different. A default
    # 28-digit Decimal remainder can fail even for valid finite JSON numbers.
    return max(50, sum(len(v.as_tuple().digits)+abs(v.adjusted()) for v in values)+10)


def domain_issue(value, field):
    kind = field["type"]
    if kind == "enum":
        return None if any(type(value) is type(x) and value == x for x in field["values"]) else "不在枚举值中"
    if kind == "boolean":
        return None if type(value) is bool else "不是布尔值"
    if type(value) not in (int, float) or (kind == "integer" and type(value) is not int):
        return "数值类型不符"
    n = numeric(value)
    if "min" in field and n < number(field["min"]):
        return "低于最小值"
    if "max" in field and n > number(field["max"]):
        return "高于最大值"
    step = field.get("step", 1 if kind == "integer" else None)
    if step is not None:
        anchor, interval = number(field.get("min", 0)), number(step)
        with localcontext() as ctx:
            ctx.prec = precision(n, anchor, interval)
            if (n-anchor) % interval != 0:
                return "不在声明步长上"
    return None


def constraint_issues(params, spec):
    issues = []
    for item in spec["constraints"]:
        left, right = numeric(at(params, item["left"])), numeric(at(params, item["right"]))
        valid = left < right if item["op"] == "<" else left <= right
        if not valid:
            issues.append(item["description"])
    return issues


def validate(params, spec):
    """Validate a declaration before execution; completeness is still a declaration."""
    require(isinstance(params, dict), "参数必须是对象")
    require(isinstance(spec, dict) and set(spec) == {"version", "complete", "note", "fields", "constraints"}
            and type(spec["version"]) is int and spec["version"] == 1, "参数说明字段或版本错误")
    require(len(dumps(spec).encode()) <= 32768, "参数说明超过32KiB")
    require(type(spec["complete"]) is bool and isinstance(spec["note"], str)
            and 0 < len(spec["note"].strip()) <= 2000, "须明确参数覆盖声明和依据")
    require(isinstance(spec["fields"], list) and len(spec["fields"]) <= 100
            and isinstance(spec["constraints"], list) and len(spec["constraints"]) <= 100, "参数说明列表错误或过大")
    fields = {}
    for f in spec["fields"]:
        require(isinstance(f, dict) and {"path", "type", "description"} <= set(f), "参数说明缺少路径、类型或含义")
        key = path_key(f["path"])
        require(key not in fields, "参数路径重复")
        require(f["type"] in ("integer", "number", "boolean", "enum"), "参数类型不支持")
        require(isinstance(f["description"], str) and 0 < len(f["description"].strip()) <= 1000, "参数含义不能为空")
        extra = {"min", "max", "step"} if f["type"] in ("integer", "number") else ({"values"} if f["type"] == "enum" else set())
        require(set(f) <= {"path", "type", "description"} | extra, "参数说明不能指定检查点或免检")
        if f["type"] == "enum":
            values = f.get("values")
            require(isinstance(values, list) and 1 <= len(values) <= 100 and all(scalar(x) for x in values)
                    and len({dumps(x) for x in values}) == len(values), "枚举值须为不重复的有限标量")
        for name in ("min", "max", "step"):
            if name in f:
                numeric(f[name])
                require(f["type"] != "integer" or type(f[name]) is int, "整数参数的边界和步长须为整数")
        require("step" not in f or number(f["step"]) > 0, "步长须大于零")
        require(not {"min", "max"} <= set(f) or number(f["min"]) <= number(f["max"]), "最小值不能大于最大值")
        require(domain_issue(at(params, key), f) is None, "当前参数不符合声明的类型、范围或步长："+str(list(key)))
        fields[key] = f
    actual = {path for path, _ in leaves(params)}
    require(set(fields) <= actual, "参数说明须指向具体标量，不能指向整个容器")
    # Empty nested containers are not adjustable values, but must not be used
    # to claim that an otherwise opaque parameter object has been covered.
    def empty_container(value):
        return isinstance(value, (dict, list)) and (not value or any(empty_container(x) for x in
               (value.values() if isinstance(value, dict) else value)))
    if params:
        require(not empty_container(params), "参数包含空容器，请显式说明具体参数")
    for item in spec["constraints"]:
        require(isinstance(item, dict) and set(item) == {"left", "op", "right", "description"}
                and item["op"] in ("<", "<=") and isinstance(item["description"], str)
                and 0 < len(item["description"].strip()) <= 1000, "参数关系只支持有说明的 < 或 <= 比较")
        a, b = path_key(item["left"]), path_key(item["right"])
        require(a != b and a in fields and b in fields and
                all(fields[x]["type"] in ("integer", "number") for x in (a, b)), "参数关系须引用两个已声明数值参数")
    require(not constraint_issues(params, spec), "当前参数不满足声明的参数关系")
    return fields, actual


def plan(params, spec=None):
    coverage = {"status": "insufficient", "declared_complete": False, "declared_paths": [],
                "checked_paths": [], "uncovered_paths": [], "untestable_paths": [],
                "boundary": "只核对显式参数及研究员声明，不能证明源码没有未声明的可调常量"}
    result = {"status": "insufficient", "cases": [], "excluded": [], "coverage": coverage,
              "reason": "缺少回测前保存的参数说明；空 params 不能自动视为无需检查"}
    if spec is None:
        coverage["uncovered_paths"] = [list(p) for p, _ in leaves(params)]
        return result
    fields, actual = validate(params, spec)
    coverage.update(declared_complete=spec["complete"], declared_paths=[f["path"] for f in spec["fields"]],
                    uncovered_paths=[list(p) for p in sorted(actual-set(fields), key=repr)], note=spec["note"])
    if not spec["complete"] or set(fields) != actual:
        result["reason"] = "参数覆盖声明不完整或有未说明参数"
        return result
    if not fields:
        coverage["status"] = "declared_no_parameters"
        result.update(status="not_applicable", reason="运行前已明确声明没有可调整参数；未自动证明源码常量的用途")
        return result
    cases = []
    for f in spec["fields"]:
        value = at(params, f["path"])
        if f["type"] == "boolean":
            alternatives = [not value]
        elif f["type"] == "enum":
            alternatives = [x for x in f["values"] if type(x) is not type(value) or x != value]
        else:
            n = number(value)
            step = f.get("step", 1 if f["type"] == "integer" else None)
            with localcontext() as ctx:
                ctx.prec = precision(n, number(step or 1))
                delta = abs(n)/10 or number("0.01")
                if step is not None:
                    delta = max(number(step), (delta/number(step)).to_integral_value(rounding=ROUND_CEILING)*number(step))
                cast = int if f["type"] == "integer" else float
                alternatives = [cast(n-delta), cast(n+delta)]
        count = 0
        for changed in alternatives:
            if type(changed) is float and not math.isfinite(changed):
                result["reason"] = "参数扰动超出有限数值范围"
                return result
            candidate = deepcopy(params)
            node = candidate
            for key in f["path"][:-1]:
                node = node[key]
            node[f["path"][-1]] = changed
            issue = domain_issue(changed, f)
            issues = ([issue] if issue else []) + constraint_issues(candidate, spec)
            case = {"path": f["path"], "from": value, "to": changed, "params": candidate}
            if issues:
                result["excluded"].append({**case, "reasons": issues})
                continue
            if type(changed) is type(value) and changed == value:
                continue
            cases.append(case)
            count += 1
            if len(cases) > MAX_CASES:
                result["reason"] = "合法参数扰动超过平台每次20种上限，整项暂缓，不抽掉不利组合"
                return result
        if count == 0:
            coverage["untestable_paths"].append(f["path"])
    if coverage["untestable_paths"]:
        result["reason"] = "部分参数没有合法的不同取值，无法完成敏感性检查"
        return result
    coverage["status"] = "planned"
    result.update(status="planned", cases=cases,
                  reason="平台逐个参数扰动约10%，按声明步长向上取整；布尔取反，枚举遍历其他值。越界或不满足关系的点全部留档。")
    return result


def behaviour(result):
    daily = result["daily"]
    return {"trade_count": len(result["fills"]), "holding_days": sum(r["quantity"] > 0 for r in daily),
            "trading_days": len(daily),
            "mean_stock_exposure": float(sum(number(r["market_value"])/number(r["equity"]) for r in daily)/len(daily)),
            "decisions_sha256": digest([(r["date"], r["action"] if "action" in r else r["target"]) for r in result["decisions"]]),
            "trades_sha256": digest(result["fills"]),
            "positions_sha256": digest([(r["date"], r["quantity"]) for r in daily])}


def observation(original, changed, baseline_return):
    base, out = behaviour(original), behaviour(changed)
    return {**out, "excess_return": float(number(changed["metrics"]["return"])-number(baseline_return)),
            "trade_count_change": out["trade_count"]-base["trade_count"],
            "holding_days_change": out["holding_days"]-base["holding_days"],
            "same_decisions": out["decisions_sha256"] == base["decisions_sha256"],
            "same_trades": out["trades_sha256"] == base["trades_sha256"],
            "same_positions": out["positions_sha256"] == base["positions_sha256"]}


def summarize(rows):
    values = [r["observation"]["excess_return"] for r in rows]
    if not values:
        return {"tested_cases": 0, "meaning": "没有完成参数扰动，不输出稳健结论"}
    identical = [r["observation"]["same_trades"] and r["observation"]["same_positions"] for r in rows]
    return {"tested_cases": len(rows), "positive_excess_cases": sum(x > 0 for x in values),
            "zero_excess_cases": sum(x == 0 for x in values), "negative_excess_cases": sum(x < 0 for x in values),
            "minimum_excess_return": min(values), "median_excess_return": median(values),
            "identical_trading_cases": sum(identical), "all_trading_unchanged": all(identical),
            "distinct_trading_paths": len({(r["observation"]["trades_sha256"], r["observation"]["positions_sha256"]) for r in rows}),
            "warning": "全部扰动的成交和持仓路径未变：可能是样本内不敏感，也可能参数未生效，不能据此证明稳健" if all(identical) else None,
            "meaning": "仅描述这组事先确定的局部检查；不代表参数已优化或策略普遍稳健"}

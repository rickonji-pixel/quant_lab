"""Deterministic platform-owned review plan. Research requests cannot configure it."""
from copy import deepcopy
from decimal import ROUND_CEILING
import math

from core.common import number

VERSION = "platform_review_v1"
CHECKS = ("search_history", "pbo", "dsr", "sharpe", "periods", "reproduce", "baseline",
          "account_data", "historical_availability", "future_data", "parameters", "cost", "holdout")


def parameter_plan(params):
    """Vary one explicit scalar at a time; never silently drop opaque parameters."""
    if not params:
        return {"status": "not_applicable", "cases": [], "reason": "送审运行没有显式参数；代码内常量不由此项自动判断"}
    cases, issues = [], []
    def visit(value, path):
        if len(cases) > 20:
            return  # bounded planning: reject the whole plan rather than allocating every combination
        if isinstance(value, dict) and value:
            for key in sorted(value):
                visit(value[key], path+[key])
            return
        if isinstance(value, list) and value:
            for index, item in enumerate(value):
                visit(item, path+[index])
            return
        label = ".".join(map(str, path))
        if type(value) is bool:
            alternatives = [not value]
        elif type(value) in (int, float):
            n = number(value)
            delta = max(1, int((abs(n)/10).to_integral_value(rounding=ROUND_CEILING))) if type(value) is int else (abs(n)/10 or number("0.01"))
            alternatives = [type(value)(n-number(delta)), type(value)(n+number(delta))]
        else:
            issues.append(label+" 的类型/取值域不能由当前平台通用规则确定")
            return
        if any(type(x) is float and not math.isfinite(x) for x in alternatives):
            issues.append(label+" 扰动后超出可表示的有限数值范围")
            return
        for changed in alternatives:
            candidate = deepcopy(params)
            node = candidate
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = changed
            cases.append({"path": path, "from": value, "to": changed, "params": candidate})
    visit(params, [])
    if len(cases) > 20:
        issues.append("参数扰动超过平台每次20种上限，不能仅选有利子集；需完善平台检查能力")
    if issues:
        return {"status": "insufficient", "cases": [], "reason": "；".join(issues)}
    return {"status": "planned", "cases": cases,
            "reason": "平台逐个扰动参数：整数上下10%并向上取整、至少1；浮点数上下10%、零值上下0.01；布尔开关取反。其他参数不变。非法组合会明确阻断，不由AI删掉"}


def build(candidate_input, config, statistics):
    return {"version": VERSION, "owner": "platform", "checks": list(CHECKS),
            "parameters": parameter_plan(candidate_input["params"]),
            "cost_stress": deepcopy(config["review_policy"]["cost_stress"]),
            "statistics": deepcopy(statistics), "research_scope": deepcopy(candidate_input["scope"]),
            "holdout_scope": deepcopy(config.get("partition", {}).get("holdout_scope")),
            "adoption_conditions": deepcopy(config["review_policy"]["conditions"])}

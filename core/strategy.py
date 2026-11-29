"""Shared loading and contract checks for strategies and analysis scripts."""
import ast
import inspect
import types

from core.common import digest, require


def load_function(source, name, filename="source.py", arity=3):
    namespace = {"__name__": "candidate", "__file__": filename}
    exec(compile(source, filename, "exec"), namespace)
    return checked_function(namespace.get(name), name, arity)


def checked_function(function, name, arity=3):
    require(isinstance(function, types.FunctionType), f"脚本必须定义普通函数 {name}")
    require(not inspect.iscoroutinefunction(function) and not inspect.isgeneratorfunction(function)
            and not inspect.isasyncgenfunction(function), f"{name} 必须是同步普通函数")
    args = list(inspect.signature(function).parameters.values())
    count = "三" if arity == 3 else "四"
    require(len(args) == arity and all(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            and p.default is p.empty for p in args), f"{name} 必须接收{count}个位置参数，不能有默认值或可变参数")
    return function


def load_strategy(source, filename="source.py"):
    return load_function(source, "decide", filename, 4 if has_monthly_hook(source) else 3)


def has_monthly_hook(source):
    if "prepare_month" not in source:
        return False
    try:
        module = ast.parse(source)
    except SyntaxError:
        return False  # loading the candidate reports the original syntax error
    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "prepare_month"
               for node in module.body)


class MonthlyPreparation:
    """One immutable market replay and one strategy. Expose only the active month's answer."""
    def __init__(self):
        self.key = None
        self.value = None

    def get(self, history, params, prepare):
        effective = history[-1]["date"][:7] + "-01"
        key = (effective, digest(params))
        if self.key != key:
            past = [bar for bar in history if bar["date"] < effective]
            self.value = prepare(past, params, effective)
            self.key = key
        return self.value


def get_account_snapshot(quantity, available_cash, available_quantity):
    """策略收到的是决策时的值快照，现金统一为元的十进制文本。"""
    return {
        "quantity": quantity,
        "has_position": bool(quantity),
        "available_cash": format(available_cash, ".4f"),
        "available_quantity": available_quantity,
    }


def validate_decision(value):
    require(isinstance(value, dict) and set(value) in ({"target", "reason"}, {"action", "reason"}),
            "策略必须只返回 target 和 reason，或 action 和 reason")
    if "target" in value:
        require(type(value["target"]) is int and value["target"] in (0, 1),
                "目标只能是整数 0（空仓）或 1（持有）")
    else:
        require(value["action"] in ("buy", "sell", "hold"), "动作只能是 buy、sell 或 hold")
    require(isinstance(value["reason"], str) and bool(value["reason"].strip())
            and len(value["reason"]) <= 1000, "必须提供非空且不超过 1000 字的理由")
    return value


def get_order_side(decision, quantity, available_quantity):
    """把策略意图映射为本次动作。显式买入允许在已有持仓时发单。"""
    action = decision.get("action")
    if action is None:
        if decision["target"] == 1:
            return "hold" if quantity else "buy"
        action = "sell"
    if action == "sell" and not available_quantity:
        return "hold"
    return action

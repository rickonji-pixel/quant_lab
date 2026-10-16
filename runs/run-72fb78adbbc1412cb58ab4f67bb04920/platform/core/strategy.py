"""Shared loading and contract checks for strategies and analysis scripts."""
import inspect
import types

from core.common import require


def load_function(source, name, filename="source.py"):
    namespace = {"__name__": "candidate", "__file__": filename}
    exec(compile(source, filename, "exec"), namespace)
    function = namespace.get(name)
    require(isinstance(function, types.FunctionType), f"脚本必须定义普通函数 {name}")
    require(not inspect.iscoroutinefunction(function) and not inspect.isgeneratorfunction(function)
            and not inspect.isasyncgenfunction(function), f"{name} 必须是同步普通函数")
    args = list(inspect.signature(function).parameters.values())
    require(len(args) == 3 and all(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            and p.default is p.empty for p in args), f"{name} 必须接收三个位置参数，不能有默认值或可变参数")
    return function


def load_strategy(source, filename="source.py"):
    return load_function(source, "decide", filename)


def validate_decision(value):
    require(isinstance(value, dict) and set(value) == {"target", "reason"}, "策略必须只返回 target 和 reason")
    require(type(value["target"]) is int and value["target"] in (0, 1), "目标只能是整数 0（空仓）或 1（持有）")
    require(isinstance(value["reason"], str) and bool(value["reason"].strip())
            and len(value["reason"]) <= 1000, "必须提供非空且不超过 1000 字的理由")
    return value

"""Shared statistics and comparisons; never runs a strategy or matches orders."""
from decimal import Decimal
from core.common import money, number, require


def metrics(initial_cash, daily, fills):
    require(bool(daily), "缺少每日账户结果")
    initial = money(initial_cash)
    require(initial > 0, "初始资产必须为正")
    peak, drawdown = initial, Decimal(0)
    for row in daily:
        equity = number(row["equity"])
        peak = max(peak, equity)
        drawdown = max(drawdown, (peak-equity)/peak)
    last = daily[-1]
    final = number(last["equity"])
    return {"initial_equity": str(initial), "final_equity": str(final), "net_profit": str(final-initial),
            "return": str((final/initial-1).quantize(Decimal("0.00000001"))),
            "max_drawdown": str(drawdown.quantize(Decimal("0.00000001"))), "trade_count": len(fills),
            "total_fees": str(sum((number(x["fee"]) for x in fills), Decimal(0))),
            "ending_quantity": last["quantity"], "ending_cash": last["cash"], "ending_receivable": last["receivable"]}


def compare(runs, statistics=None):
    require(2 <= len(runs) <= 21, "内部比较最多20个候选加1个基准")
    for run in runs:
        require(run["record"]["status"] == "completed" and run["input"]["operation"] == "run_backtest"
                and run["outcome"]["status"] == "completed", "只比较已完成且材料核验通过的平台账户回测")
    keys = ("scope", "rules", "data_version")
    differences = [k for k in keys if any(r["input"][k] != runs[0]["input"][k] for r in runs[1:])]
    for key, legacy in (("execution_mode", "seatbelt"), ("random_policy", "legacy")):
        if any(r["input"].get(key, legacy) != runs[0]["input"].get(key, legacy) for r in runs[1:]):
            differences.append(key)
    if any(r["input"].get("backtest_engine") != runs[0]["input"].get("backtest_engine") for r in runs[1:]):
        differences.append("backtest_engine")
    if any(r["input"]["platform"] != runs[0]["input"]["platform"] for r in runs[1:]):
        differences.append("platform_version")
    rows = [{"run_id": r["record"]["run_id"], **r["outcome"]["result"]["metrics"]} for r in runs]
    from core.diagnostics import returns, sharpe
    for row, run in zip(rows, runs):
        row["sharpe"] = sharpe([r["return"] for r in returns(run["outcome"]["result"])], statistics)
    if not differences:
        for row in rows:
            row["net_profit_difference_from_first"] = str(number(row["net_profit"])-number(rows[0]["net_profit"]))
    return {"comparable": not differences, "differences": differences, "rows": rows,
            "trade_count_definition": "成交笔数，不是完整买卖往返次数",
            "meaning": "首行为比较基准；只有明确选择买入持有运行时，差额才表示相对买入持有的差额"}

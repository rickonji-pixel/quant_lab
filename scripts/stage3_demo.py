"""Isolated engineering acceptance, never continues an existing research A."""
import argparse
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import data, diagnostics, fixtures
from core.account import Account
from core.common import atomic_json, read_json, require
from core.research import OPERATIONS, Platform
from core.review import HOLD

STRATEGY = 'def decide(h,s,p):\n return {"target":int(len(h)%p["cycle"]!=0),"reason":"工程周期样例，不代表投资假设"}\n'


def synthetic():
    b = fixtures.bundle()
    d, days = date(2024, 1, 1), []
    while d <= date(2024, 3, 31):
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    b["calendar"] = days
    b["metadata"].update(requested_start="2024-01-01", requested_end="2024-03-31")
    b["bars"] = [{"date": day, "open": str(round(10+i*.003+math.sin(i)*.1, 4)),
                  "close": str(round(10+i*.003+math.sin(i+.5)*.1, 4)), "high": "20", "low": "1",
                  "volume": "10000", "amount": "100000", "available_date": day} for i, day in enumerate(days)]
    b["factors"] = [{"date": d, "factor": "1", "available_date": d, "effective_date": d} for d in days]
    return b


def config(root, bundle):
    return {"scope": fixtures.scope(bundle), "data_version": data.save_version(root, bundle), "rules": fixtures.rules(),
            "budget": {"analyses": 5, "backtests": 30, "checks": 60, "total_seconds": 1800},
            "limits": {"seconds": 30, "memory_mb": 256, "output_bytes": 1048576}, "allowed_operations": sorted(OPERATIONS),
            "purpose": "第三阶段工程验收：合成或既有历史数据，不搜索Alpha，不修改原研究",
            "statistics": {"pbo_partitions": 2, "pbo_metric": "return"},
            "review_policy": {"freeze_authorized": True,
                              "conditions": [{"metric": "development_excess", "op": ">=", "value": -1}],
                              "cost_stress": {"commission_multiplier": 2, "slippage_add": .001}}}


def demo(output, real=False):
    output = Path(output).resolve()
    require(not output.exists(), "输出目录已存在；请换一个目录，不能覆盖旧验收材料")
    output.mkdir(parents=True)
    p = Platform(output/"workspace")
    interactions = []
    def invoke(task, operation, **request):
        result = p.dispatch(task, operation, **request)
        interactions.append({"task": task, "operation": operation, "request": request, "result": result})
        atomic_json(output/"interactions.json", interactions)
        if "record" in result:
            require(result["record"]["status"] == "completed", f"{operation} 未完成，见 interactions.json")
        return result
    def submit(task, runs):
        return invoke(task, "submit_review", request_id="submission", candidates=[{
            "run_id": r["record"]["run_id"], "reason": "工程样例，只验证平台流程", "neighbours": [{"cycle": 5}] if r["input"]["params"] else [],
            "parameter_note": "工程附近参数；常量持有无参数"} for r in runs], history={"complete": True, "analysis": [], "external": []})
    b = synthetic(); p.create_task("A-0001", config(p.root, b))
    a = invoke("A-0001", "run_backtest", request_id="a", experiment_id="E-001", source=STRATEGY, params={"cycle": 3})
    second = invoke("A-0001", "run_backtest", request_id="b", experiment_id="E-002", source=STRATEGY, params={"cycle": 4})
    invoke("A-0001", "run_backtest", request_id="repeat", experiment_id="E-003", source=STRATEGY, params={"cycle": 3})
    submit("A-0001", [a, second])
    invoke("A-0001", "select_candidate", request_id="choice", review_id="submission", run_id=a["record"]["run_id"],
           reason="验收脚本明确选择第一个样例，不代表投资选择", previous_failure="")
    check = invoke("A-0001", "inspect_review", request_id="inspection", review_id="submission", experiment_id="E-010")["result"]
    require(check["status"] == "ready", "合成样例没有完成必要检查")
    invoke("A-0001", "freeze_release", request_id="freeze", review_id="submission", inspection_id="inspection", release_id="engineering-sample",
           expected_source_sha256=a["input"]["source_sha256"], expected_params=a["input"]["params"])
    loaded = invoke("A-0001", "load_release", release_id="engineering-sample")
    require(loaded["source"] == STRATEGY and not loaded["account_started"], "加载内容不符")
    p.create_task("A-0002", config(p.root, b))
    walk = invoke("A-0002", "walk_forward", request_id="walk", experiment_id="E-001", source=STRATEGY,
                  params_grid=[{"cycle": 3}, {"cycle": 4}], start="2024-01-01", end="2024-03-29", train_months=1,
                  test_months=1, step_months=1, expanding=True, selection_metric="return", seed=0)["result"]
    hand = Account(fixtures.rules())
    hand.fill("buy", "2024-01-02", "buy", 500, "10")
    mark = hand.mark("2024-01-02", "10.50")
    hand.fill("sell", "2024-01-03", "sell", 500, "11")
    require(str(hand.cash) == "10489.50" and mark["equity"] == "10245.00", "手工核账不符")
    summary = {"engineering_only": True, "adoption_threshold": "development_excess >= -1，仅为覆盖冻结路径的样例条件",
               "synthetic_review": check, "walk_forward": walk, "hand_cash": str(hand.cash),
               "pbo_hand_flip": diagnostics.pbo([[.02]*6+[-.01]*6, [-.01]*6+[.02]*6], {"pbo_partitions": 2, "pbo_metric": "return"}),
               "account_started": False, "original_research_modified": False}
    if real:
        # Read the preserved source data, never dispatch on its original task.
        original = read_json(ROOT/"research/A-9007/platform/task.json")["config"]
        real_bundle = data.load_version(ROOT, original["data_version"])
        cfg = config(p.root, real_bundle)
        cfg["scope"], cfg["rules"] = original["scope"], original["rules"]
        p.create_task("A-0003", cfg)
        r = invoke("A-0003", "run_backtest", request_id="real_hold", experiment_id="E-001", source=HOLD)
        submit("A-0003", [r])
        checked = invoke("A-0003", "inspect_review", request_id="real_inspection", review_id="submission", experiment_id="E-010")["result"]
        require(checked["status"] == "deferred" and "historical_availability" in checked["blockers"], "历史可得性未核实必须暂缓")
        summary["real_data_engineering"] = {"baseline_metrics": r["outcome"]["result"]["metrics"], "review": checked,
                                             "note": "使用已有建行2024数据的独立工程副本；没有继续寻找策略或改变A-9007额度"}
    summary["tasks"] = {task: p.dispatch(task, "read_run")["used"] for task in ("A-0001", "A-0002", "A-0003") if p.path(task).exists()}
    atomic_json(output/"summary.json", summary)
    print(json.dumps({"summary": str(output/"summary.json"), "synthetic": check["status"], "real": summary.get("real_data_engineering", {}).get("review", {}).get("status"), "account_started": False}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--real", action="store_true", help="另用已有建行数据副本做工程验证，不取新行情")
    args = parser.parse_args()
    demo(args.output, args.real)

"""Fixed teaching walkthrough. Saves every request/response; never resets a task."""
import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.common import dumps, immutable_text, read_json, require
from core.gateway import ResearchGateway
from core.research import Platform

TASK = "ma5-walkthrough"


def walkthrough():
    # This is the human/developer preparation step, not a researcher capability.
    platform = Platform(ROOT)
    config = read_json(ROOT / "config/stage1-rebuild-real.json")
    config["budget"] = {"analyses": 1, "backtests": 2, "checks": 1, "total_seconds": 120}
    config["purpose"] = "用户要求的均线全流程教学：固定 5 日均线和 5 日后价格观察，1 次分析、2 次账户回测（均线和买入持有）。不搜索参数，不续开已有研究。"
    config_path = ROOT / "config" / (TASK+".json")
    if not config_path.exists():
        immutable_text(config_path, dumps(config)+"\n")
    require(read_json(config_path) == config, "教学配置已变化；不覆盖旧任务")
    if not platform.path(TASK).exists():
        platform.create_task(TASK, config)
    require(platform.state(TASK)["config"] == config, "已有教学任务不同，不重置")
    gateway = ResearchGateway(ROOT, TASK)
    transcript = [{"actor": "平台", "event": "session", "response": gateway.session()}]

    def call(operation, **arguments):
        request = {"operation": operation, "arguments": arguments}
        response = gateway.call(request)
        transcript.append({"actor": "AI 调用平台", "request": request, "response": response})
        return response

    inspection = call("inspect_data", fields=["date", "close", "raw_close", "volume", "factor"])
    analysis_source = (ROOT / "analyses/ma5_forward.py").read_text(encoding="utf-8")
    strategy_source = (ROOT / "strategies/ma5.py").read_text(encoding="utf-8")
    baseline_source = (ROOT / "strategies/buy_hold.py").read_text(encoding="utf-8")
    analysis = call("run_analysis", request_id="ma5-analysis-v1", source=analysis_source,
                    params={"window": 5, "horizon": 5, "signal_start": config["scope"]["start"]}, seed=0,
                    question="比较收盘在 5 日均线上方与不在上方的日期，随后 5 个交易日的价格变化；仅展示分析接口")
    require(analysis["record"]["status"] == "completed", str(analysis["outcome"]))
    strategy = call("run_backtest", request_id="ma5-backtest-v1", source=strategy_source,
                    params={"window": 5}, seed=0,
                    question="固定 5 日均线策略如何由平台生成订单、成交及账户结果")
    require(strategy["record"]["status"] == "completed", str(strategy["outcome"]))
    baseline = call("run_backtest", request_id="buy-hold-v1", source=baseline_source, params={}, seed=0,
                    question="使用同一回测引擎和资金费用计算买入持有，作为教学对照")
    require(baseline["record"]["status"] == "completed", str(baseline["outcome"]))
    comparison = call("compare_runs", run_ids=[baseline["record"]["run_id"], strategy["record"]["run_id"]])
    result = strategy["outcome"]["result"]
    first_order = next(o for o in result["orders"] if o["status"] == "filled")
    first_sell = next(o for o in result["orders"] if o["status"] == "filled" and o["side"] == "sell")
    traces = {}
    for day in sorted({first_order["decision_date"], first_order["execution_date"], first_sell["decision_date"], first_sell["execution_date"]}):
        traces[day] = call("read_run", run_id=strategy["record"]["run_id"], date=day)
    final_state = call("read_run")

    # Cross-check that analysis and strategy use the same definition on every
    # common date; this checks the example without rewriting a second backtest.
    observations = list(csv.DictReader(io.StringIO(analysis["outcome"]["result"]["artifacts"]["observations.csv"])))
    decisions = {r["date"]: r for r in result["decisions"]}
    require(len(observations) == len(result["daily"])-5 == 237, "分析观察期或执行区间不符")
    require(all(int(r["above_ma"] == "True") == decisions[r["date"]]["target"] for r in observations), "分析与策略均线定义不同")
    previous = read_json(ROOT / "evidence/stage1-rebuild-real-summary.json")
    previous_strategy = platform.read_run(platform.state("stage1-rebuild-real"), previous["runs"]["ma5"])
    require(previous_strategy["outcome"]["result"] == result, "固定策略复算与已有样例不一致")
    summary = {"task": TASK, "analysis_run": analysis["record"]["run_id"], "strategy_run": strategy["record"]["run_id"],
               "baseline_run": baseline["record"]["run_id"], "analysis": analysis["outcome"]["result"]["value"],
               "comparison": comparison, "first_buy_order": first_order, "first_sell_order": first_sell,
               "used": final_state["used"], "remaining": final_state["remaining"], "daily_strategy_calls": len(result["decisions"]),
               "analysis_strategy_checks": len(observations), "reproduces_previous_strategy": True,
               "history_rows_received_by_analysis": inspection["rows"], "trace_dates": list(traces)}
    evidence = ROOT / "evidence/ma5-walkthrough"
    evidence.mkdir(exist_ok=True)
    for name, value in (("interactions.json", transcript), ("summary.json", summary)):
        path = evidence / name
        if not path.exists():
            immutable_text(path, dumps(value)+"\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    walkthrough()

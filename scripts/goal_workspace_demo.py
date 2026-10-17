"""Bounded engineering demonstration of one A goal and two E experiments."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import fixtures
from core.common import dumps, immutable_text, read_json, require
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform
from core.workspace import is_goal


def main():
    parser = argparse.ArgumentParser(description="A/E 目录工程示例，不开展策略搜索，不重置已有目标")
    parser.add_argument("--goal", default="A-9001")
    task = parser.parse_args().goal
    require(is_goal(task), "示例必须使用 A 研究目标编号")
    p = Platform(ROOT)
    config = {"scope": fixtures.scope(), "data_version": save_version(ROOT, fixtures.bundle()), "rules": fixtures.rules(),
              "budget": {"analyses": 1, "backtests": 1, "checks": 3, "total_seconds": 60},
              "limits": {"seconds": 10, "memory_mb": 128, "output_bytes": 1048576},
              "allowed_operations": sorted(OPERATIONS),
              "purpose": "A/E 目录工程示例：手工小数据，E-001 持有与价格概览，E-002 固定均线及同输入复算；不搜索参数，不作为策略研究结论。"}
    if not p.path(task).exists():
        p.create_task(task, config)
    require(p.state(task)["config"] == config, "已有目标配置不同，不覆盖或续开")
    g = ResearchGateway(ROOT, task)
    transcript = [{"session": g.session()}]

    def call(operation, **arguments):
        response = g.call({"operation": operation, "arguments": arguments})
        transcript.append({"operation": operation, "arguments": arguments, "response": response})
        return response

    def write(path, content):
        location = ROOT / path
        if location.exists():
            require(location.read_text() == content, "已有工作文件不同，不覆盖："+path)
        else:
            call("write_file", path=path, content=content)

    overview = (ROOT / "analyses/overview.py").read_text()
    hold = (ROOT / "strategies/buy_hold.py").read_text()
    ma = (ROOT / "strategies/ma5.py").read_text()
    for relative, content in (("E-001/analysis.py", overview), ("E-001/strategy.py", hold), ("E-002/strategy.py", ma)):
        write(f"research/{task}/"+relative, content)
    runs = {}
    for name, experiment, operation, source, params in (
        ("overview", "E-001", "run_analysis", overview, {}),
        ("hold", "E-001", "run_backtest", hold, {}),
        ("ma", "E-002", "run_backtest", ma, {"window": 2}),
        ("ma-replay", "E-002", "run_backtest", ma, {"window": 2}),
    ):
        run = call(operation, experiment_id=experiment, request_id=experiment+"-"+name, source=source, params=params, seed=0,
                   question="固定 A/E 目录工程示例："+name)
        require(run["record"]["status"] == "completed", str(run["outcome"]))
        runs[name] = run
    require(runs["ma"]["outcome"]["result"] == runs["ma-replay"]["outcome"]["result"], "同输入复算不一致")
    comparison = call("compare_runs", run_ids=[runs[k]["record"]["run_id"] for k in ("hold", "ma", "ma-replay")])
    for experiment, names in (("E-001", ["overview", "hold"]), ("E-002", ["ma", "ma-replay"])):
        content = "# "+experiment+" 工程记录\n\n使用平台手工小数据，只验证工程目录与调用。\n\n"
        content += "\n".join("- "+name+"："+runs[name]["record"]["run_id"] for name in names)+"\n"
        content += "\n结论：平台实际执行并保存记录；本例不作策略有效性判断。\n"
        write(f"research/{task}/{experiment}/notes.md", content)
    state = call("read_run")
    summary = {"goal": task, "runs": {k: {"run_id": v["record"]["run_id"], "experiment_id": v["record"]["experiment_id"]} for k, v in runs.items()},
               "comparison": comparison, "same_input_replay_equal": True, "used": state["used"], "workspace": state["workspace"]}
    for name, value in (("demo-interactions.json", transcript), ("demo-summary.json", summary)):
        path = p.path(task).parent / name
        if not path.exists():
            immutable_text(path, dumps(value)+"\n")
        if name == "demo-summary.json":
            require(read_json(path) == value, "已有示例结果不同，不覆盖")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

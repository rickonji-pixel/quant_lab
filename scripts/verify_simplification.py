"""Fixed regression only. Preserve old runs and never reset an existing task."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.common import dumps, immutable_text, read_json, require
from core.research import Platform


def main():
    platform = Platform(ROOT)
    task = "stage1-simple-real"
    cfg = read_json(ROOT / "config/ma5-walkthrough.json")
    cfg["purpose"] = "执行方式简化后的固定回归：沿用原始行情、固定均线和买入持有，不搜索参数、不扩展旧研究任务。"
    cfg["execution_mode"] = "process"
    cfg["budget"] = {"checks": 1, "analyses": 1, "backtests": 3, "total_seconds": 120}
    config_path = ROOT / "config" / (task+".json")
    if not config_path.exists():
        immutable_text(config_path, dumps(cfg)+"\n")
    require(read_json(config_path) == cfg, "回归配置已改变，不覆盖")
    if not platform.path(task).exists():
        platform.create_task(task, cfg)
    require(platform.state(task)["config"] == cfg, "已有任务不同，不重置")
    requests = [
        ("ma5", "run_backtest", "strategies/ma5.py", {"window": 5}),
        ("ma5-replay", "run_backtest", "strategies/ma5.py", {"window": 5}),
        ("buy-hold", "run_backtest", "strategies/buy_hold.py", {}),
        ("analysis", "run_analysis", "analyses/ma5_forward.py", {"window": 5, "horizon": 5, "signal_start": "2024-01-01"}),
    ]
    runs = {}
    for name, op, file, params in requests:
        runs[name] = platform.dispatch(task, op, request_id=name, source=(ROOT/file).read_text(), params=params, seed=0,
                                       question="固定工程回归："+name)
        require(runs[name]["record"]["status"] == "completed", str(runs[name]["outcome"]))
        require(runs[name]["input"]["execution_mode"] == "process", "实际执行方式不符")
    require(runs["ma5"]["outcome"]["result"] == runs["ma5-replay"]["outcome"]["result"], "完整重跑不一致")
    old = read_json(ROOT / "evidence/ma5-walkthrough/summary.json")
    old_state = platform.state("ma5-walkthrough")
    for key, name in (("strategy_run", "ma5"), ("baseline_run", "buy-hold"), ("analysis_run", "analysis")):
        earlier = platform.read_run(old_state, old[key])
        require(runs[name]["outcome"]["result"] == earlier["outcome"]["result"], "与原教学示例结果不同："+name)
    comparison = platform.dispatch(task, "compare_runs", run_ids=[runs[n]["record"]["run_id"] for n in ("buy-hold", "ma5", "ma5-replay")])
    result = {"task": task, "runs": {k: r["record"]["run_id"] for k, r in runs.items()},
              "execution_mode": "process", "complete_replay_equal": True, "old_teaching_results_equal": True,
              "comparison": comparison, "analysis": runs["analysis"]["outcome"]["result"]["value"],
              "used": platform.dispatch(task, "read_run")["used"]}
    path = ROOT / "evidence/simplification-20261016/regression.json"
    if not path.exists():
        immutable_text(path, dumps(result)+"\n")
    require(read_json(path) == result, "已有回归记录不同，不覆盖")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

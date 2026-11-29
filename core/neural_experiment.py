"""Developer entrypoint for a governed experiment using the existing published operations."""
import csv
import io
import json
import subprocess
import sys
from itertools import groupby
from pathlib import Path
from decimal import Decimal

from core import workspace
from core.common import digest, require
from core.neural_walk import settings
from core.research import Platform


def parameter_spec():
    domains = [
        ("train_months", "integer", 1, 120, "每次从头训练使用的历史月数"),
        ("epochs", "integer", 1, 500, "每轮完整遍历训练样本的次数"),
        ("seed", "integer", 0, 2**32 - 1, "每月重新初始化与打乱样本的种子"),
        ("entry", "number", -1, 1, "空仓时建仓的预期收益率门槛"),
        ("exit", "number", -1, 1, "已持仓时继续持有的预期收益率门槛"),
    ]
    return dict(version=1, complete=True, note="网络结构与输入集合随源码固定，训练及交易参数逐项列出。",
                fields=[dict(path=[key], type=kind, min=low, max=high, description=text)
                        for key, kind, low, high, text in domains],
                constraints=[dict(left=["exit"], right=["entry"], op="<=", description="退出门槛不高于入场门槛")])


def run(root, task, experiment, params):
    require(workspace.is_goal(task), "训练实验须属于 A 编号目标")
    workspace.experiment_id(experiment)
    platform = Platform(root)
    cfg = settings(params)
    examples = Path(__file__).resolve().parents[1] / "examples"
    results = {}
    for name, folder, file in (("analysis", "analyses", "neural_walk_forward"),
                               ("network", "strategies", "neural_monthly"),
                               ("linear", "strategies", "linear_monthly"),
                               ("buy_hold", "strategies", "neural_buy_hold")):
        source = (examples / folder / (file + ".py")).read_text(encoding="utf-8")
        operation = "run_analysis" if name == "analysis" else "run_backtest"
        request = dict(request_id=f"neural-{experiment}-{name}-{digest(cfg)[:12]}",
                       experiment_id=experiment, source_path=f"research/{task}/{experiment}/{file}.py",
                       source=source, params=cfg, seed=cfg["seed"], question="月度重训的神经网络与线性基线对照")
        if name == "buy_hold":
            request["params"] = {"train_months": cfg["train_months"]}
            spec = parameter_spec()
            spec.update(fields=spec["fields"][:1], constraints=[], note="只用训练窗口对齐首次可建仓日。")
            request["parameter_spec"] = spec
        elif name != "analysis":
            request["parameter_spec"] = parameter_spec()
        result = platform.dispatch(task, operation, **request)
        require(result["record"]["status"] == "completed",
                f"{name} 未完成，运行 {result['record']['run_id']}：" + str(result["outcome"].get("error", ""))[-1500:])
        results[name] = result
    analysis = results["analysis"]["outcome"]["result"]
    predictions = list(csv.DictReader(io.StringIO(analysis["artifacts"]["predictions.csv"])))
    folds = json.loads(analysis["artifacts"]["models.json"])
    reports = {}
    for name in ("network", "linear"):
        result = results[name]["outcome"]["result"]
        saved = {row["date"]: row for row in result["decisions"]}
        if "monthly_preparations" in result:
            preparations = {p["effective"]: p["prepared_sha256"] for p in result["monthly_preparations"]}
            require(len(preparations) == len(result["monthly_preparations"]), "同一回测月份重复准备模型")
            for fold in folds:
                if fold["effective"] in preparations:
                    require(preparations[fold["effective"]] == digest(fold[name]), "分析与回测的月度模型不同")
        checked = 0
        for row in predictions:
            # An A can authorize warmup history before its execution start.
            if row["date"] < results[name]["input"]["scope"]["start"]:
                continue
            require(row["date"] in saved, f"{name} 账户缺少 {row['date']} 的决策")
            expected = f"预测开盘到开盘收益 {float(row[name]):.10f}"
            require(saved[row["date"]]["reason"] == expected,
                    f"{name} 在 {row['date']} 的离线预测与账户运行不一致")
            checked += 1
        require(checked > 0, "训练及账户运行没有共同的预测日")
        reports[name] = dict(run_id=results[name]["record"]["run_id"], matched_decisions=checked,
                             metrics=result["metrics"])
    baseline = results["buy_hold"]
    reports["buy_hold"] = dict(run_id=baseline["record"]["run_id"], metrics=baseline["outcome"]["result"]["metrics"])
    # Calendar-month account returns use the preceding closing equity and include fees.
    # Keep a continuous account across month boundaries, including overnight positions.
    monthly = {}
    active_months = {r["date"][:7] for r in predictions}
    for name in ("network", "linear", "buy_hold"):
        account = results[name]["outcome"]["result"]
        prior = Decimal(account["metrics"]["initial_equity"])
        for month, rows in groupby(account["daily"], key=lambda r: r["date"][:7]):
            ending = Decimal(list(rows)[-1]["equity"])
            if month in active_months:
                monthly.setdefault(month, {})[name] = float(ending / prior - 1)
            prior = ending
    rec = results["analysis"]["record"]
    return dict(analysis_run_id=rec["run_id"], training=analysis["value"], accounts=reports, monthly_account_returns=monthly,
                artifacts=str(workspace.run_directory(root, {"task_id": task}, rec) / "research_artifacts"))


def score(root, task, run_id, day, kind, market_task=None):
    """Recover authenticated weights and use the scorer from their original platform."""
    from core import records
    from core.common import date
    day = date(day)
    require(kind in ("network", "linear"), "未知模型")
    platform = Platform(root)
    saved = platform.dispatch(task, "read_run", run_id=run_id)
    require(saved["record"]["status"] == "completed" and saved["input"]["operation"] == "run_analysis",
            "必须提供成功完成的月度训练分析编号")
    result = saved["outcome"]["result"]
    collection = json.loads(result["artifacts"]["models.json"])
    folds = list(collection)
    if "next_month.json" in result["artifacts"]:
        folds.append(json.loads(result["artifacts"]["next_month.json"]))
    matches = [f[kind] for f in folds if f["effective"] <= day < f[kind]["expires"]]
    require(len(matches) == 1, "当日没有唯一有效的模型")
    record = matches[0]
    symbol = saved["input"]["scope"]["symbol"]
    market = platform.dispatch(market_task or task, "inspect_data", symbol=symbol, end=day)
    history = market["data"][-21:]
    require(history and history[-1]["date"] == day, "指定日期没有已收盘的行情")
    directory = records.verify_platform(root, saved["input"]["platform"])
    require((directory / "core/neural_model.py").is_file(), "训练运行缺少冻结的模型实现")
    code = ("import json,sys; sys.path.insert(0, sys.argv[1]); "
            "from core.neural_model import score_record; "
            "print(json.dumps(score_record(*json.load(sys.stdin)),allow_nan=False))")
    proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, str(directory)],
                          input=json.dumps([record, history]), text=True, capture_output=True, timeout=10)
    require(proc.returncode == 0, "冻结模型推理失败：" + proc.stderr[-1000:])
    return dict(date=day, symbol=symbol, model=kind, return_forecast=json.loads(proc.stdout),
                training_run_id=run_id, weights_sha256=record["artifact"]["sha256"],
                data_version=market["data_version"], effective=record["effective"], expires=record["expires"])

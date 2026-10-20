"""Finite, chronological parameter selection with independent test accounts."""
from datetime import date as Day, timedelta

from core import data, diagnostics, periods, workspace, parameters
from core.common import date, digest, require


def execute(service, req):
    required = {"request_id", "experiment_id", "source", "params_grid", "start", "end", "train_months",
                "test_months", "step_months", "expanding", "selection_metric", "seed"}
    require(required <= set(req) <= required | {"parameter_spec"}, "滚动请求字段不完整或含未知项")
    experiment = workspace.experiment_id(req["experiment_id"])
    require(isinstance(req["source"], str) and 0 < len(req["source"].encode()) <= 65536, "滚动源码过大或为空")
    grid = req["params_grid"]
    require(isinstance(grid, list) and 1 <= len(grid) <= 50 and all(isinstance(p, dict) for p in grid), "首版滚动支持 1 至 50 个明确参数组合")
    require(len({digest(p) for p in grid}) == len(grid), "参数组合重复")
    if "parameter_spec" in req:
        for params in grid:
            parameters.validate(params, req["parameter_spec"])
        service.p.validate_parameter_binding(service.state, req["source"], req["parameter_spec"])
    require(req["selection_metric"] in ("sharpe", "return"), "选参指标只支持 sharpe 或 return")
    require(type(req["expanding"]) is bool and type(req["seed"]) is int and 0 <= req["seed"] < 2**32, "滚动配置类型错误")
    for key in ("train_months", "test_months", "step_months"):
        require(type(req[key]) is int and 1 <= req[key] <= 120, "滚动月数须为 1 至 120 的整数")
    require(req["step_months"] >= req["test_months"], "首版不支持重叠检验段；步长须不小于检验月数")
    # Even after a holdout is released for further research, this tool keeps
    # its originally fixed development boundary and never crosses it.
    base = periods.sub_scope(service.cfg, date(req["start"]), date(req["end"]))
    bundle = data.load_version(service.root, service.cfg["data_version"])
    calendar = bundle["calendar"]
    first = periods.months(req["start"], req["train_months"])
    rows, number = [], 0
    while first <= req["end"]:
        test_exclusive = periods.months(first, req["test_months"])
        test_end = (Day.fromisoformat(test_exclusive)-timedelta(days=1)).isoformat()
        if test_end > req["end"]:
            break  # partial final windows are reported, never silently scored
        train_start = req["start"] if req["expanding"] else periods.months(first, -req["train_months"])
        train_days = [d for d in calendar if train_start <= d < first]
        test_days = [d for d in calendar if first <= d <= test_end]
        require(train_days and test_days and train_days[-1] < test_days[0], "滚动窗口缺交易日或时间顺序错误")
        training = {**base, "start": train_days[0], "end": train_days[-1]}
        testing = {**base, "start": test_days[0], "end": test_days[-1]}
        runs, scores = [], []
        for i, params in enumerate(grid):
            run = service.compute(f"window_{number}_train_{i}", req["source"], params, experiment, training,
                                  service.cfg["rules"], phase="walk_forward_train", seed=req["seed"], parameter_spec=req.get("parameter_spec"))
            runs.append(run)
            value = diagnostics.score([r["return"] for r in diagnostics.returns(run["outcome"]["result"])], req["selection_metric"], service.stats)
            require(value is not None, "选参指标无法计算，停止该流程；不跳过不利组合")
            scores.append(value)
        winner = max(range(len(grid)), key=lambda i: scores[i])  # first listed wins exact ties
        choice = {"window": number, "train": training, "test": testing, "information_cutoff": train_days[-1],
                  "selected_index": winner, "params": grid[winner], "scores": scores,
                  "train_run_ids": [r["record"]["run_id"] for r in runs]}
        # Persist the selection before looking at the following interval.
        service.state["workflows"][service.current].setdefault("choices", []).append(choice)
        service.save()
        tested = service.compute(f"window_{number}_test", req["source"], grid[winner], experiment, testing,
                                 service.cfg["rules"], phase="walk_forward_test", seed=req["seed"], parameter_spec=req.get("parameter_spec"))
        rows.append({**choice, "test_run_id": tested["record"]["run_id"], "metrics": tested["outcome"]["result"]["metrics"]})
        number += 1
        require(number <= 120, "滚动段数超过首版 120 段上限")
        first = periods.months(first, req["step_months"])
    require(rows, "范围不足以形成一个完整的选参及随后检验窗口")
    return {"status": "completed", "windows": rows, "run_refs": service.refs,
            "selection": {"metric": req["selection_metric"], "tie": "exact ties choose first listed parameter"},
            "account": "每个训练及检验段均空仓重新起步；仅报告分段结果，不拼接连续账户曲线",
            "incomplete_tail_from": first if first <= req["end"] else None,
            "meaning": "研究期开发证据；它检验定期选参流程，不证明某一固定参数策略有效"}

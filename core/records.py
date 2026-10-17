"""Snapshot, persist and verify run materials. Callers own task budgets and execution."""
import platform
import sys
from pathlib import Path, PurePosixPath

from core import backtest, data, workspace
from core.common import LabError, atomic_json, digest, dumps, immutable_text, read_json, require


def platform_version():
    directory = Path(__file__).resolve().parent
    sources = {"core/"+p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob("*.py"))}
    return {"sha256": digest(sources), "python": sys.version, "os": platform.platform(),
            "dependencies": "Python standard library only", "sources": sources}


def material_path(directory, name):
    require(isinstance(name, str) and name and "\\" not in name, "材料文件名错误")
    relative = PurePosixPath(name)
    require(not relative.is_absolute() and not any(x in (".", "..") for x in relative.parts), "材料路径越界")
    path = directory / relative
    require(path.resolve().is_relative_to(directory.resolve()) and not path.is_symlink(), "材料路径越界或为链接")
    return path


def save_inputs(directory, snapshot, source, bundle):
    immutable_text(directory / "source.py", source)
    immutable_text(directory / "input.json", dumps(snapshot)+"\n")
    immutable_text(directory / "data.json", dumps(bundle)+"\n")
    sources = snapshot["platform"]["sources"]
    require(digest(sources) == snapshot["platform"]["sha256"], "平台代码版本与快照不符")
    for name, content in sources.items():
        immutable_text(material_path(directory / "platform", name), content)


def validate_outcome(directory, snapshot, bundle, outcome):
    require(isinstance(outcome, dict) and outcome.get("status") in ("completed", "failed"), "机器结果状态不完整")
    if outcome["status"] == "failed":
        require(isinstance(outcome.get("error"), str) and bool(outcome["error"].strip()), "失败记录缺少原因")
        return
    require(isinstance(outcome.get("logs"), list) and all(isinstance(x, str) for x in outcome["logs"]), "运行日志不完整")
    result = outcome.get("result")
    if snapshot["operation"] == "run_backtest":
        backtest.validate_result(result, bundle, snapshot["scope"], snapshot["rules"])
        expected = "platform_fixture_completed" if bundle["metadata"]["kind"] == "real" else "synthetic_account_check"
        require(result.get("preflight") == expected, "缺少小数据接口检查结果")
    else:
        require(snapshot["operation"] == "run_analysis" and isinstance(result, dict), "分析结果缺失")
        require(set(result) == {"label", "value", "artifacts", "artifact_sha256"}, "分析结果材料不完整")
        require(isinstance(result["artifacts"], dict) and isinstance(result["artifact_sha256"], dict), "分析产物清单错误")
        require(set(result["artifacts"]) == set(result["artifact_sha256"]), "分析产物指纹缺失")
        dumps(result["value"])
        for name, content in result["artifacts"].items():
            require(isinstance(content, str), "分析产物必须为文本")
            saved = material_path(directory / "research_artifacts", name).read_bytes()
            require(saved == content.encode() and digest(saved) == result["artifact_sha256"][name], "研究产物副本被修改")


def save_outcome(directory, snapshot, bundle, outcome):
    validate_outcome(directory, snapshot, bundle, outcome)
    atomic_json(directory / "outcome.json", outcome)
    require(read_json(directory / "outcome.json") == outcome, "结果保存后核对失败")


def verify_run(directory, record, expected_snapshot=None, committed=True):
    """Read actual files, verify hashes, then delegate business checks to their owners.

    Legacy flat platform snapshots remain readable. A completed worker result is
    not accepted until the task record has durably committed its outcome hash.
    """
    try:
        snapshot = read_json(directory / "input.json")
        require(digest(snapshot) == record["input_sha256"], "历史运行输入被修改")
        if expected_snapshot is not None:
            require(snapshot == expected_snapshot, "运行输入与已接收内容不符")
        if snapshot.get("record_version") in (2, 3, 4):
            require(snapshot["run_id"] == record["run_id"] and snapshot["request_id"] == record["request_id"], "运行编号与材料不符")
        if snapshot.get("record_version") in (3, 4):
            require(snapshot.get("execution_mode") in ("process", "seatbelt"), "缺少实际执行方式")
        if snapshot.get("record_version") == 4:
            require(workspace.is_goal(snapshot["task_id"]), "运行缺少 A 编号研究目标")
            experiment = workspace.experiment_id(snapshot["experiment_id"])
            require(record.get("experiment_id") == experiment, "实验编号与运行材料不符")
            _, source_path = workspace.submission_location(directory, snapshot["task_id"], snapshot["operation"], snapshot)
            require(snapshot["source_path"] == source_path, "运行缺少对应实验源码路径")
        require(digest((directory / "source.py").read_bytes()) == snapshot["source_sha256"], "历史源码副本被修改")
        bundle = read_json(directory / "data.json")
        require(digest(bundle) == snapshot["data_version"], "历史数据副本被修改")
        data.validate(bundle)
        sources = snapshot["platform"]["sources"]
        require(isinstance(sources, dict) and bool(sources) and digest(sources) == snapshot["platform"]["sha256"], "平台版本指纹不符")
        for name, content in sources.items():
            require(material_path(directory / "platform", name).read_text(encoding="utf-8") == content, "平台代码副本被修改")
        path = directory / "outcome.json"
        pending = committed and record["status"] not in ("completed", "failed")
        outcome = read_json(path) if path.exists() and not pending else None
        if record.get("outcome_sha256") and not pending:
            require(digest(outcome) == record["outcome_sha256"], "历史机器结果被修改")
        if committed and record["status"] in ("completed", "failed"):
            require(bool(record.get("outcome_sha256")), "运行尚未提交结果指纹")
            require(outcome is not None and outcome.get("status") == record["status"], "运行状态与结果不符")
        if not committed or record["status"] in ("completed", "failed"):
            validate_outcome(directory, snapshot, bundle, outcome)
        return snapshot, outcome
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise LabError("运行材料缺失或格式错误："+str(exc)) from None

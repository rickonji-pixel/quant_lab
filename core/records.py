"""Snapshot, persist and verify run materials. Callers own task budgets and execution."""
import errno
import os
import platform
import re
import shutil
import tempfile
import sys
from pathlib import Path, PurePosixPath

from core import backtest, data, workspace, parameters, native
from core.common import LabError, atomic_json, digest, dumps, immutable_text, read_json, require, sync_dir


def platform_version():
    directory = Path(__file__).resolve().parent
    sources = {"core/"+p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob("*.py"))}
    native.include_native_sources(sources)
    return {"sha256": digest(sources), **runtime_environment(), "sources": sources}


def runtime_environment():
    return {"python": sys.version, "os": platform.platform(), "dependencies": "Python standard library; optional version-pinned PyTorch for model training"}


def platform_directory(root, sha256):
    require(isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256), "平台源码指纹格式错误")
    return workspace.safe_path(root, "artifacts/platform/"+sha256)


def validate_platform_sources(sources):
    require(isinstance(sources, dict) and bool(sources), "平台源码清单为空或格式错误")
    require(all(isinstance(name, str) and re.fullmatch(r"core/[A-Za-z_][A-Za-z0-9_]*\.py", name)
                and isinstance(content, str) for name, content in sources.items()), "平台源码文件名或内容错误")
    require({"core/__init__.py", "core/runner_entry.py"} <= set(sources), "平台源码缺少执行入口")


def verify_platform(root, reference):
    """Resolve only a hash-addressed, fully published and verified source tree."""
    require(isinstance(reference, dict) and "sources" not in reference, "共享平台引用不能内嵌源码")
    directory = platform_directory(root, reference["sha256"])
    try:
        manifest_path = workspace.safe_path(directory, "manifest.json")
        require(manifest_path.is_file(), "平台快照缺少普通清单文件")
        manifest = read_json(manifest_path)
        require(isinstance(manifest, dict) and set(manifest) == {"format_version", "sha256", "files"}
                and manifest["format_version"] == 1 and manifest["sha256"] == reference["sha256"], "平台快照清单格式或指纹错误")
        files = manifest["files"]
        require(isinstance(files, dict) and bool(files), "平台快照文件清单错误")
        sources = {}
        for name, sha in files.items():
            require(isinstance(name, str) and re.fullmatch(r"core/[A-Za-z_][A-Za-z0-9_]*\.py", name), "平台源码文件名错误")
            path = workspace.safe_path(directory, name)
            require(path.is_file(), "平台源码不是普通文件")
            saved = path.read_bytes()
            require(digest(saved) == sha, "平台代码副本被修改")
            sources[name] = saved.decode("utf-8")
        validate_platform_sources(sources)
        require(digest(sources) == reference["sha256"], "平台版本指纹不符")
        actual = set()
        for path in directory.rglob("*"):
            require(not path.is_symlink(), "平台快照不能包含符号链接")
            relative = path.relative_to(directory).as_posix()
            require(path.is_file() or (path.is_dir() and relative == "core"), "平台快照包含异常目录或文件")
            if path.is_file():
                actual.add(relative)
        require(actual == set(files) | {"manifest.json"}, "平台快照包含缺失或额外文件")
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise LabError("平台快照缺失或格式错误："+str(exc)) from None
    return directory


def save_platform(root, version):
    """Publish once by atomic directory rename; never repair a damaged version."""
    sources = version["sources"]
    validate_platform_sources(sources)
    require(digest(sources) == version["sha256"], "平台代码版本与快照不符")
    if "core/_cpp_engine.py" in sources:
        native.bind_binary(root, sources["core/_cpp_engine.py"])
    reference = {key: value for key, value in version.items() if key != "sources"}
    directory = platform_directory(root, version["sha256"])
    if directory.exists():
        verify_platform(root, reference)
        return reference
    directory.parent.mkdir(parents=True, exist_ok=True)
    pending = Path(tempfile.mkdtemp(prefix=".pending-", dir=directory.parent))
    try:
        for name, content in sources.items():
            immutable_text(pending / name, content)
        manifest = {"format_version": 1, "sha256": version["sha256"],
                    "files": {name: digest(content.encode()) for name, content in sources.items()}}
        immutable_text(pending / "manifest.json", dumps(manifest)+"\n")
        sync_dir(pending)
        try:
            os.rename(pending, directory)
            sync_dir(directory.parent)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
        verify_platform(root, reference)
        return reference
    finally:
        if pending.exists():
            shutil.rmtree(pending)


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
    if snapshot.get("record_version") in (5, 6):
        require("sources" not in snapshot["platform"], "共享平台引用不能内嵌源码")
    else:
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
        if "backtest_engine" in snapshot:
            require(result.get("backtest_engine") == snapshot["backtest_engine"], "结果和实验绑定的 C++ 引擎不符")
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


def verify_run(directory, record, expected_snapshot=None, committed=True, *, root=None):
    """Read actual files, verify hashes, then delegate business checks to their owners.

    Legacy flat platform snapshots remain readable. A completed worker result is
    not accepted until the task record has durably committed its outcome hash.
    """
    try:
        snapshot = read_json(directory / "input.json")
        require(digest(snapshot) == record["input_sha256"], "历史运行输入被修改")
        if expected_snapshot is not None:
            require(snapshot == expected_snapshot, "运行输入与已接收内容不符")
        if snapshot.get("record_version") in (2, 3, 4, 5, 6):
            require(snapshot["run_id"] == record["run_id"] and snapshot["request_id"] == record["request_id"], "运行编号与材料不符")
        if snapshot.get("record_version") in (3, 4, 5, 6):
            require(snapshot.get("execution_mode") in ("process", "seatbelt"), "缺少实际执行方式")
        if snapshot.get("record_version") in (4, 6) or (snapshot.get("record_version") == 5 and workspace.is_goal(snapshot["task_id"])):
            require(workspace.is_goal(snapshot["task_id"]), "运行缺少 A 编号研究目标")
            experiment = workspace.experiment_id(snapshot["experiment_id"])
            require(record.get("experiment_id") == experiment, "实验编号与运行材料不符")
            _, source_path = workspace.submission_location(directory, snapshot["task_id"], snapshot["operation"], snapshot)
            require(snapshot["source_path"] == source_path, "运行缺少对应实验源码路径")
        require(digest((directory / "source.py").read_bytes()) == snapshot["source_sha256"], "历史源码副本被修改")
        if "parameter_spec" in snapshot:
            require(snapshot["operation"] == "run_backtest", "参数说明仅用于账户策略")
            parameters.validate(snapshot["params"], snapshot["parameter_spec"])
        bundle = read_json(directory / "data.json")
        require(digest(bundle) == snapshot["data_version"], "历史数据副本被修改")
        data.validate(bundle)
        if snapshot.get("record_version") in (5, 6):
            require(root is not None, "共享平台快照核验缺少项目根目录")
            verify_platform(root, snapshot["platform"])
            if snapshot.get("record_version") == 6:
                binding = workspace.read_experiment_binding(root, snapshot["task_id"], snapshot["experiment_id"])
                require(digest(binding) == snapshot["experiment_binding_sha256"], "实验平台绑定记录被修改")
                require(binding["platform_sha256"] == snapshot["platform"]["sha256"], "运行平台版本与实验绑定不一致")
        else:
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

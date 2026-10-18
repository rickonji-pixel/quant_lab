"""A research goal owns experiments and their machine records in one tree."""
import re
from pathlib import Path, PurePosixPath

from core.common import digest, identifier, read_json, require

GOAL_PATTERN = r"A-[0-9]{4,12}"
EXPERIMENT_PATTERN = r"E-[0-9]{3,12}"
NAME_PATTERN = r"[A-Za-z0-9_\-\u4e00-\u9fff]{1,80}"


def is_goal(task):
    identifier(task)
    if task.startswith("A-"):
        require(re.fullmatch(GOAL_PATTERN, task), "研究目标编号须为 A- 加 4 至 12 位数字，例如 A-0001")
        return True
    return False


def experiment_id(value):
    require(isinstance(value, str) and re.fullmatch(EXPERIMENT_PATTERN, value), "实验编号须为 E- 加 3 至 12 位数字，例如 E-001")
    return value


def safe_path(root, relative):
    require(isinstance(relative, str) and relative and "\\" not in relative, "文件路径格式错误")
    parts = PurePosixPath(relative).parts
    require(not PurePosixPath(relative).is_absolute() and relative == "/".join(parts)
            and not any(p in (".", "..") for p in parts), "禁止绝对路径或目录逃逸")
    root = Path(root).resolve()
    path = root
    for part in parts:
        path = path / part
        require(not path.is_symlink(), "禁止符号链接或目录逃逸")
    require(path.resolve().is_relative_to(root), "禁止目录逃逸")
    return path


def legacy_path(root, category, name):
    """Locate old records in the live compatibility tree or the stage-one archive."""
    require(category in ("tasks", "runs"), "旧记录类别错误")
    live = safe_path(root, category+"/"+name)
    if live.exists():
        return live
    archived = safe_path(root, "archive/stage1/"+category+"/"+name)
    return archived if archived.exists() else live


def goal_directory(root, task):
    require(is_goal(task), "此任务使用旧样例目录，不是 A 编号研究目标")
    return safe_path(root, "research/"+task)


def experiment_binding_path(root, task, experiment):
    require(is_goal(task), "实验平台版本需要 A 编号目标")
    experiment_id(experiment)
    return safe_path(root, f"research/{task}/{experiment}/platform/experiment.json")


def read_experiment_binding(root, task, experiment):
    path = experiment_binding_path(root, task, experiment)
    require(path.is_file(), "实验平台绑定记录缺失，请停止本实验并核查材料")
    binding = read_json(path)
    require(isinstance(binding, dict) and set(binding) == {"format_version", "task_id", "experiment_id", "platform_sha256"}
            and type(binding["format_version"]) is int and binding["format_version"] == 1, "实验平台绑定记录格式错误")
    require(binding["task_id"] == task and binding["experiment_id"] == experiment, "实验平台绑定归属不符")
    require(isinstance(binding["platform_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", binding["platform_sha256"]), "实验平台版本指纹错误")
    return binding


def workspace_path(root, task, value):
    if not is_goal(task):
        require(isinstance(value, str) and re.fullmatch(r"(?:strategies|analyses|notes)/[A-Za-z0-9_-]{1,80}\.(?:py|md|txt|json)", value), "旧样例只支持原工作区的一层普通文件")
        return safe_path(root, value)
    require(isinstance(value, str), "文件路径必须是文本")
    parts = PurePosixPath(value).parts
    require(len(parts) >= 3 and parts[:2] == ("research", task), "只能访问当前研究目标目录")
    if len(parts) == 3:
        require(parts[2] in ("README.md", "notes.md"), "目标级工作文件只允许 README.md 或 notes.md")
    else:
        experiment_id(parts[2])
        require(4 <= len(parts) <= 7 and not any(part.casefold() == "platform" for part in parts[3:]), "平台生成目录由平台维护，不能作为 AI 工作文件")
        require(all(re.fullmatch(NAME_PATTERN, p) for p in parts[3:-1]), "实验子目录名称错误")
        leaf = PurePosixPath(parts[-1])
        require(re.fullmatch(NAME_PATTERN, leaf.stem) and leaf.suffix in (".py", ".md", ".txt", ".json", ".csv", ".svg"), "实验工作文件名称或类型错误")
    return safe_path(root, value)


def submission_location(root, task, operation, request):
    if not is_goal(task):
        return None, None
    experiment = experiment_id(request.get("experiment_id"))
    default_name = "analysis.py" if operation == "run_analysis" else "strategy.py"
    relative = request.get("source_path", f"research/{task}/{experiment}/{default_name}")
    path = workspace_path(root, task, relative)
    require(path.suffix == ".py" and PurePosixPath(relative).parts[2] == experiment, "源码路径必须位于本次实验下并以 .py 结尾")
    return experiment, relative


def run_directory(root, state, record):
    run_id = identifier(record["run_id"])
    if is_goal(state["task_id"]):
        experiment = experiment_id(record["experiment_id"])
        return safe_path(root, f'research/{state["task_id"]}/{experiment}/platform/{run_id}')
    return legacy_path(root, "runs", run_id)


def describe(root, state):
    task = state["task_id"]
    base = goal_directory(root, task)
    experiments = []
    for path in sorted(base.glob("E-*")):
        if not re.fullmatch(EXPERIMENT_PATTERN, path.name):
            continue
        require(not path.is_symlink() and path.is_dir(), "实验工作目录不是普通目录")
        runs = [r for r in state["runs"] if r["experiment_id"] == path.name]
        entry = {"experiment_id": path.name, "path": path.relative_to(root).as_posix(),
                 "run_ids": [r["run_id"] for r in runs]}
        binding = None
        if experiment_binding_path(root, task, path.name).exists():
            binding = read_experiment_binding(root, task, path.name)
            entry["platform_sha256"] = binding["platform_sha256"]
        for rec in runs:
            saved = read_json(run_directory(root, state, rec) / "input.json")
            require(digest(saved) == rec["input_sha256"], "历史运行输入被修改")
            if saved.get("record_version") == 6:
                require(binding is not None, "实验平台绑定记录缺失，请停止本实验并核查材料")
                require(digest(binding) == saved["experiment_binding_sha256"], "实验平台绑定记录被修改")
            if binding is not None:
                require(saved["platform"]["sha256"] == binding["platform_sha256"], "实验平台绑定与历史运行不一致")
        experiments.append(entry)
    return {"goal": base.relative_to(root).as_posix(), "goal_notes": (base/"README.md").relative_to(root).as_posix(),
            "task_record": (base/"platform/task.json").relative_to(root).as_posix(), "experiments": experiments}

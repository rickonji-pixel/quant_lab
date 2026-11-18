"""Research capabilities, cumulative usage records and immutable attempts."""
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from core.common import LabError, atomic_json, date, digest, dumps, identifier, immutable_text, read_json, require, today_utc
from core.account import validate_rules
from core import data, records, report, workspace, periods, parameters
from copy import deepcopy
from core.records import platform_version

BASE_OPERATIONS = {"inspect_data", "run_analysis", "run_backtest", "compare_runs", "read_run"}
REVIEW_OPERATIONS = {"submit_review", "select_candidate", "read_review", "return_review", "load_release", "walk_forward"}
OPERATIONS = BASE_OPERATIONS | REVIEW_OPERATIONS



class Platform:
    def __init__(self, root):
        self.root = Path(root).resolve()
        for name in ("data", "research", ".runtime"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    @contextmanager
    def lock(self, optional=False):
        with (self.root / ".runtime" / "writer.lock").open("a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if optional:
                    yield None
                    return
                raise LabError("平台正在计算或写入；可用 read_run 查询进度，相同请求编号可查询原尝试，新计算请稍后提交") from None
            yield f.fileno()

    def path(self, task):
        if workspace.is_goal(task):
            return workspace.safe_path(self.root, f"research/{task}/platform/task.json")
        return workspace.legacy_path(self.root, "tasks", identifier(task)+".json")

    def is_archived(self, task):
        return not workspace.is_goal(task) and self.path(task).is_relative_to(self.root / "archive/stage1")

    def rejection_directory(self, task):
        if workspace.is_goal(task):
            return workspace.safe_path(self.root, f"research/{task}/platform/rejections")
        return workspace.safe_path(self.root, (self.path(task).parent / "rejections" / identifier(task)).relative_to(self.root).as_posix())

    def state(self, task):
        p = self.path(task)
        require(p.is_file(), "研究任务不存在；研究入口不能自行新建任务")
        state = read_json(p)
        require(state.get("task_id") == task, "研究任务编号与读取位置不一致，停止执行")
        require(digest(state["config"]) == state["config_hash"], "任务配置被修改，停止执行")
        self.stage3_extension(state)
        return state

    @staticmethod
    def stage3_policy(config):
        # Enabling tools does not authorize adoption or invent performance gates.
        return deepcopy(config.get("review_policy", {
            "freeze_authorized": False, "conditions": [],
            "cost_stress": {"commission_multiplier": 2, "slippage_add": 0.001}}))

    def stage3_extension(self, state):
        reference = state.get("stage3_extension_sha256")
        if reference is None:
            return None
        require(workspace.is_goal(state["task_id"]), "只有 A 目标支持第三阶段扩展")
        path = workspace.safe_path(self.root, f"research/{state['task_id']}/platform/stage3.json")
        extension = read_json(path)
        require(digest(extension) == reference, "第三阶段权限扩展被修改")
        require(set(extension) == {"format_version", "task_id", "base_config_hash", "enabled_at", "reason", "allowed_operations", "review_policy"}
                and extension["format_version"] == 1 and extension["task_id"] == state["task_id"]
                and extension["base_config_hash"] == state["config_hash"], "第三阶段权限扩展归属或原配置不符")
        require(extension["allowed_operations"] == sorted(REVIEW_OPERATIONS)
                and extension["review_policy"] == self.stage3_policy(state["config"]), "第三阶段扩展不能修改原采用条件、冻结授权或额外开放操作")
        from core.review import validate_policy
        validate_policy(extension["review_policy"])
        return extension

    def effective_config(self, state):
        config = deepcopy(state["config"])
        extension = self.stage3_extension(state)
        if extension:
            config["allowed_operations"] = sorted(set(config["allowed_operations"]) | set(extension["allowed_operations"]))
            config["review_policy"] = deepcopy(extension["review_policy"])
        return config

    def enable_stage3(self, task, reason):
        """Administrator-only, additive grant; never rewrites the base config."""
        require(workspace.is_goal(task), "只有 A 目标支持第三阶段扩展")
        require(isinstance(reason, str) and 0 < len(reason.strip()) <= 4000, "开放入口须记录授权依据")
        with self.lock():
            state = self.state(task)
            if self.stage3_extension(state):
                return self.summary(state)
            extension = {"format_version": 1, "task_id": task, "base_config_hash": state["config_hash"],
                         "enabled_at": today_utc(), "reason": reason,
                         "allowed_operations": sorted(REVIEW_OPERATIONS), "review_policy": self.stage3_policy(state["config"])}
            from core.review import validate_policy
            validate_policy(extension["review_policy"])
            path = workspace.safe_path(self.root, f"research/{task}/platform/stage3.json")
            if path.exists():
                # Resume a crash after publishing the extension but before the
                # atomic task reference, without changing the original grant.
                extension = read_json(path)
            proposed = {**state, "stage3_extension_sha256": digest(extension)}
            if not path.exists():
                immutable_text(path, dumps(extension)+"\n")
            self.stage3_extension(proposed)
            atomic_json(self.path(task), proposed)
            return self.summary(proposed)

    def create_task(self, task, config):
        """Administrator-only host API, deliberately absent from ResearchGateway."""
        with self.lock():
            config = deepcopy(config)
            require(not self.path(task).exists(), "任务已存在，不能覆盖或清零")
            required = {"scope", "data_version", "rules", "limits", "allowed_operations", "purpose"}
            require(required <= set(config) <= required | {"execution_mode", "prior_data_use", "review_policy", "statistics", "budget"}, "任务配置字段不完整或有未知项")
            require(config.get("execution_mode", "process") in ("process", "seatbelt"), "执行方式只能是 process 或 seatbelt")
            bundle = data.load_version(self.root, config["data_version"])
            self.validate_scope(config["scope"], bundle)
            if workspace.is_goal(task):
                config["partition"] = periods.partition(config["scope"], bundle, config.get("prior_data_use", "unknown"))
            from core.review import validate_policy
            from core.diagnostics import settings
            if "review_policy" in config:
                validate_policy(config["review_policy"])
            if "statistics" in config:
                settings(config["statistics"])
            validate_rules(config["rules"])
            from core.opening_window import require_window_coverage
            require_window_coverage(bundle, config["scope"], config["rules"])
            # Accept old configuration templates, but new tasks have no cumulative
            # budget. Existing task files and their historical hashes stay intact.
            config.pop("budget", None)
            limits = config["limits"]
            require(set(limits) == {"seconds", "memory_mb", "output_bytes"}, "资源限制字段错误")
            require(type(limits["seconds"]) in (int, float) and 0 < limits["seconds"] <= 300, "单次最长 300 秒")
            require(type(limits["memory_mb"]) is int and 32 <= limits["memory_mb"] <= 1024, "内存阈值应在 32 至 1024 MiB")
            require(type(limits["output_bytes"]) is int and 1024 <= limits["output_bytes"] <= 4*1024*1024, "输出上限应在 1 KiB 至 4 MiB")
            require(set(config["allowed_operations"]) <= OPERATIONS, "任务包含不支持的操作")
            value = {"task_id": task, "created_at": today_utc(), "config": config, "config_hash": digest(config), "runs": [], "rejections": []}
            if workspace.is_goal(task):
                require(isinstance(config["purpose"], str) and 0 < len(config["purpose"].strip()) <= 4000, "研究目标必须是简短的非空文字")
                note = workspace.goal_directory(self.root, task) / "README.md"
                if not note.exists():
                    immutable_text(note, "# "+task+"\n\n"+config["purpose"]+"\n\n各次实验放在 E-xxx/，代码和实验笔记放在对应实验内；运行材料由平台保存。\n")
            else:
                # Only old-style engineering tasks need these compatibility folders.
                for name in ("strategies", "analyses", "notes"):
                    (self.root / name).mkdir(exist_ok=True)
            immutable_text(self.path(task), dumps(value)+"\n")
            return self.summary(value)

    @staticmethod
    def validate_scope(scope, bundle):
        require(set(scope) == {"symbol", "frequency", "history_start", "start", "end", "price_type"}, "数据范围字段错误")
        require(scope["symbol"] == bundle["metadata"]["symbol"] and scope["frequency"] == "1d" and scope["price_type"] == "hfq", "标的、频率或价格类型不匹配")
        require(date(scope["history_start"]) <= date(scope["start"]) <= date(scope["end"]), "数据起止日期错误")
        calendar = bundle["calendar"]
        coverage_start = bundle["metadata"].get("requested_start", calendar[0])
        coverage_end = bundle["metadata"].get("requested_end", calendar[-1])
        require(coverage_start <= scope["history_start"] <= scope["end"] <= coverage_end, "日期超出数据覆盖")
        require(any(scope["start"] <= d <= scope["end"] for d in calendar), "执行区间没有交易日")
        for e in bundle["events"]:
            require(not (e["record_date"] < scope["history_start"] <= e["ex_date"]), "前置历史不足以覆盖事件登记")

    def recover(self, state):
        changed = False
        # Called only with the global lock; runner inherits that lock. If it is
        # still alive, recovery cannot enter and double-start computation.
        for r in state["runs"]:
            if r["status"] == "running":
                r.update(status="interrupted", error="上次调用未完成提交；原材料保留，不自动重跑。用新请求编号重算并重新计数。", charged_seconds=r["reserved_seconds"])
                changed = True
        for flow in state.get("workflows", {}).values():
            if flow["status"] == "running":
                flow.update(status="interrupted", charged_seconds=flow.get("reserved_seconds", 0), error="上次流程未完成；已有计算和耗时记录保留。用新请求编号重新检查。")
                changed = True
        if changed:
            atomic_json(self.path(state["task_id"]), state)

    def summary(self, state):
        counts = {k: sum(r["kind"] == k for r in state["runs"]) for k in ("backtests", "analyses", "checks")}
        seconds = sum(r.get("charged_seconds", r["reserved_seconds"]) for r in state["runs"])
        seconds += sum(w.get("charged_seconds", w.get("reserved_seconds", 0)) for w in state.get("workflows", {}).values())
        result = {"task_id": state["task_id"], "config": self.effective_config(state), "used": {**counts, "seconds": round(seconds, 6)},
                "quota_policy": {"mode": "unlimited", "legacy_budget_ignored": "budget" in state["config"]},
                "remaining": dict.fromkeys((*counts, "seconds")),
                "runs": state["runs"], "rejections": state["rejections"] + [read_json(p) for p in sorted(self.rejection_directory(state["task_id"]).glob("*.json"))], "research_boundary": "第一阶段通过统一入口记录与核验；外部自行计算不能直接作为平台结果，外层工具权限不是本阶段完成条件"}

        extension = self.stage3_extension(state)
        if extension:
            result["stage3_extension"] = {"sha256": state["stage3_extension_sha256"], **extension}
        if workspace.is_goal(state["task_id"]):
            result["workspace"] = workspace.describe(self.root, state)
        return result

    def snapshot(self, task):
        # Atomic task files are readable while the writer owns its lock.
        # Recovery is allowed only when no writer/supervisor is alive.
        with self.lock(optional=True) as lock_fd:
            state = self.state(task)
            if lock_fd is not None:
                self.recover(state)
            return state

    def dispatch(self, task, operation, **request):
        try:
            state = self.snapshot(task)
            require(operation in self.effective_config(state)["allowed_operations"] and operation in OPERATIONS, "任务未允许此操作")
            if operation in REVIEW_OPERATIONS:
                from core.review import ReviewService
                if operation in ("read_review", "load_release"):
                    return ReviewService(self, state).call(operation, request)
                with self.lock() as lock_fd:
                    state = self.state(task)
                    self.recover(state)
                    return ReviewService(self, state, lock_fd).call(operation, request)
            if operation in ("run_analysis", "run_backtest"):
                request_id, fingerprint = self.request_identity(state, operation, request)
                existing = next((r for r in state["runs"] if r["request_id"] == request_id), None)
                if existing:
                    require(existing["request_hash"] == fingerprint, "同请求编号内容冲突；未执行、未新增运行")
                    return self.read_run(state, existing["run_id"], research_only=True)
                with self.lock() as lock_fd:
                    state = self.state(task)
                    self.recover(state)
                    return self.execute(state, operation, request, lock_fd)
            if operation == "read_run":
                require(set(request) <= {"run_id", "date", "trade_id"}, "read_run 请求字段错误")
                if not request.get("run_id"):
                    require(not request, "按日期查询必须指定运行编号")
                    return self.summary(state)
                return self.read_run(state, **request, research_only=True)
            if operation == "compare_runs":
                require(set(request) == {"run_ids"}, "compare_runs 请求字段错误")
                return self.compare_runs(state, request["run_ids"])
            cfg, scope = state["config"], self.active_scope(state)
            require(set(request) <= {"symbol", "start", "end", "fields", "frequency", "price_type"}, "inspect_data 请求字段错误")
            for k in ("symbol", "frequency", "price_type"):
                require(request.get(k, scope[k]) == scope[k], "数据请求超出任务范围")
            start, end = request.get("start", scope["history_start"]), request.get("end", scope["end"])
            require(scope["history_start"] <= date(start) <= date(end) <= scope["end"], "数据日期越权")
            return {"data_version": cfg["data_version"], **data.inspect(data.load_version(self.root, cfg["data_version"]), start, end, request.get("fields"))}
        except (LabError, KeyError, ValueError, TypeError, OSError) as exc:
            # An independent refusal file cannot overwrite the active writer's
            # newer task state. Successful reads do not write anything.
            try:
                request_hash = digest(request)
            except (TypeError, ValueError):
                request_hash = "invalid_request_encoding"
            rejection = {"at": today_utc(), "operation": operation, "request_hash": request_hash, "reason": str(exc)[:2000]}
            atomic_json(self.rejection_directory(task) / (uuid.uuid4().hex+".json"), rejection)
            raise LabError(str(exc)) from None

    def active_scope(self, state):
        if state.get("holdout_released_to_research"):
            return state["config"]["scope"]
        return periods.research_scope(state["config"])

    def request_identity(self, state, operation, request, context=None):
        extra = {"experiment_id", "source_path"} if workspace.is_goal(state["task_id"]) else set()
        if operation == "run_backtest":
            extra.add("parameter_spec")
        require(set(request) <= {"request_id", "source", "params", "seed", "question", "retry_of"} | extra, "计算请求包含未授权配置；数据、费用和单次资源保护只能由人用入口设置")
        request_id = identifier(request["request_id"])
        source = request["source"]
        require(isinstance(source, str) and 0 < len(source.encode()) <= 65536, "源码必须是 1 至 65536 字节")
        params, seed = request.get("params", {}), request.get("seed", 0)
        require(isinstance(params, dict) and len(dumps(params)) <= 16384, "参数必须是小型 JSON 对象；一次请求只执行一组")
        require(type(seed) is int and 0 <= seed <= 2**32-1, "随机种子范围错误")
        question = request.get("question", "接口与工程样例检查")
        require(isinstance(question, str) and 0 < len(question) <= 4000, "研究问题必须是简短文字")
        identity = {"operation": operation, "source": source, "params": params, "seed": seed, "question": question,
                    "retry_of": request.get("retry_of"), "config_hash": state["config_hash"]}
        if "parameter_spec" in request:
            parameters.validate(params, request["parameter_spec"])
            identity["parameter_spec"] = request["parameter_spec"]
        experiment, source_path = workspace.submission_location(self.root, state["task_id"], operation, request)
        if experiment:
            identity.update(experiment_id=experiment, source_path=source_path)
        if context is not None:
            identity["internal_context"] = context
        return request_id, digest(identity)

    def experiment_platform(self, state, experiment):
        """Bind once under the writer lock; existing runs are the version authority."""
        task = state["task_id"]
        path = workspace.experiment_binding_path(self.root, task, experiment)
        previous = []
        for rec in state["runs"]:
            if rec["experiment_id"] != experiment:
                continue
            directory = workspace.run_directory(self.root, state, rec)
            saved, _ = records.verify_run(directory, rec, root=self.root)
            require(saved["task_id"] == task and saved["experiment_id"] == experiment
                    and saved["config_hash"] == state["config_hash"], "运行所属实验或任务不符")
            previous.append(saved)
        versions = {saved["platform"]["sha256"] for saved in previous}
        require(len(versions) <= 1, "历史实验存在多个平台版本，不能继续绑定；请新建 E 继续研究")
        if path.exists():
            binding = workspace.read_experiment_binding(self.root, task, experiment)
            require(not versions or versions == {binding["platform_sha256"]}, "实验平台绑定与历史运行不一致")
        else:
            if previous:
                version = previous[0]["platform"]
                if "sources" in version:
                    records.save_platform(self.root, version)
                else:
                    records.verify_platform(self.root, version)
                sha256 = version["sha256"]
            else:
                sha256 = records.save_platform(self.root, platform_version())["sha256"]
            binding = {"format_version": 1, "task_id": task, "experiment_id": experiment, "platform_sha256": sha256}
            immutable_text(path, dumps(binding)+"\n")
        reference = {"sha256": binding["platform_sha256"], **records.runtime_environment()}
        records.verify_platform(self.root, reference)
        return reference, digest(binding)

    def validate_parameter_binding(self, state, source, spec):
        # A source version gets one declared domain within an A, including
        # failed runs. Old runs without a declaration remain unchanged.
        if spec is None:
            return
        source_hash = digest(source.encode())
        for rec in state["runs"]:
            saved = read_json(workspace.run_directory(self.root, state, rec) / "input.json")
            require(digest(saved) == rec["input_sha256"], "参数说明关联的历史输入被修改")
            if saved["operation"] == "run_backtest" and saved["source_sha256"] == source_hash and "parameter_spec" in saved:
                require(digest(saved["parameter_spec"]) == digest(spec), "同一 A 内同一源码的参数说明已固定；不能缩小范围或修改声明后重审")

    def execute(self, state, operation, request, lock_fd, context=None):
        request_id, fingerprint = self.request_identity(state, operation, request, context)
        source, params, seed = request["source"], request.get("params", {}), request.get("seed", 0)
        question = request.get("question", "接口与工程样例检查")
        for r in state["runs"]:
            if r["request_id"] == request_id:
                require(r["request_hash"] == fingerprint, "同请求编号内容冲突；未执行、未新增运行")
                return self.read_run(state, r["run_id"])
        require(request_id not in state.get("workflows", {}), "请求编号已经用于评审或滚动流程")
        require(not self.is_archived(state["task_id"]), "历史样例已经归档，仅支持查询和比较；新研究请使用 A 编号目标")
        retry_of = request.get("retry_of")
        if retry_of:
            require(any(r["run_id"] == retry_of for r in state["runs"]), "关联重算编号不属于当前任务")
        cfg = deepcopy(state["config"])
        cfg["scope"] = self.active_scope(state)
        if context:
            for key in ("scope", "rules", "data_version"):
                if key in context:
                    cfg[key] = context[key]
        self.validate_parameter_binding(state, source, request.get("parameter_spec"))
        bundle = data.load_version(self.root, cfg["data_version"])
        kind = "analyses" if operation == "run_analysis" else ("checks" if bundle["metadata"]["kind"] == "synthetic" else "backtests")
        experiment, source_path = workspace.submission_location(self.root, state["task_id"], operation, request)
        if experiment and not context:
            working_source = workspace.workspace_path(self.root, state["task_id"], source_path)
            if working_source.exists():
                require(working_source.read_text(encoding="utf-8") == source, "实验源码文件与提交内容不同；请先更新对应工作文件再提交")
            else:
                immutable_text(working_source, source)
        run_id = "run-"+uuid.uuid4().hex
        location = {"run_id": run_id, "experiment_id": experiment}
        run_dir = workspace.run_directory(self.root, state, location)
        if experiment:
            platform_reference, binding_hash = self.experiment_platform(state, experiment)
        else:
            platform_reference = records.save_platform(self.root, platform_version())
        if "parameter_spec" in request:
            directory = records.verify_platform(self.root, platform_reference)
            require((directory / "core/parameters.py").is_file(), "旧 E 的平台不支持参数说明，请在新 E 使用当前平台")
        run_dir.mkdir(parents=True)
        snapshot = {"operation": operation, "params": params, "seed": seed, "question": question, "scope": cfg["scope"], "rules": cfg["rules"],
                    "data_version": cfg["data_version"], "source_sha256": digest(source.encode()), "limits": cfg["limits"], "retry_of": retry_of,
                    "platform": platform_reference, "record_version": 6 if experiment else 5, "task_id": state["task_id"],
                    "run_id": run_id, "request_id": request_id, "config_hash": state["config_hash"],
                    "execution_mode": cfg.get("execution_mode", "process"),
                    "random_policy": "seed_and_load_once_per_worker; preflight_and_backtest_use_separate_workers"}
        if operation == "run_backtest" and cfg["rules"]["model"] == "opening_window_v4":
            # The old E keeps its own worker and policy unless its snapshot implements the new contract.
            bound = records.platform_directory(self.root, platform_reference["sha256"])
            if (bound / "core/daily_policy.py").is_file():
                from core.daily_policy import DAILY_POLICY
                snapshot["random_policy"] = DAILY_POLICY
        if experiment:
            snapshot.update(experiment_id=experiment, source_path=source_path, experiment_binding_sha256=binding_hash)
        if "parameter_spec" in request:
            snapshot["parameter_spec"] = deepcopy(request["parameter_spec"])
        if context:
            snapshot["context"] = context
        if operation == "run_backtest":
            engine_manifest = records.platform_directory(self.root, platform_reference["sha256"]) / "core" / "_cpp_engine.py"
            require(engine_manifest.is_file(), "此实验绑定的是历史 Python 引擎。请新建实验以 C++ 重跑候选策略和独立检验")
            from core.native import binary_hash
            snapshot["backtest_engine"] = {"name": "cpp_backtest", "sha256": binary_hash(engine_manifest.read_text())}
        records.save_inputs(run_dir, snapshot, source, bundle)
        rec = {"run_id": run_id, "request_id": request_id, "request_hash": fingerprint, "input_sha256": digest(snapshot), "kind": kind, "status": "running",
               "reserved_seconds": cfg["limits"]["seconds"], "accepted_at": today_utc()}
        if experiment:
            rec["experiment_id"] = experiment
        state["runs"].append(rec)
        atomic_json(self.path(state["task_id"]), state)  # durable usage record BEFORE launch
        started = time.monotonic()
        proc = None
        try:
            platform_dir = records.verify_platform(self.root, snapshot["platform"])
            with (run_dir / "supervisor.log").open("xb") as log:
                proc = subprocess.Popen([sys.executable, "-I", "-S", "-B", str(platform_dir / "core" / "runner_entry.py"), str(run_dir), str(time.time()+cfg["limits"]["seconds"])],
                    cwd=platform_dir, env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}, stdout=log, stderr=log,
                    start_new_session=True, pass_fds=(lock_fd,))
                try:
                    proc.wait(timeout=cfg["limits"]["seconds"]+2)
                except subprocess.TimeoutExpired:
                    proc.terminate()  # supervisor first kills every worker session
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
            outcome_path = run_dir / "outcome.json"
            if not outcome_path.exists():
                atomic_json(outcome_path, {"status": "failed", "error": "计算进程异常退出", "exit_code": proc.returncode})
            _, outcome = records.verify_run(run_dir, rec, snapshot, committed=False, root=self.root)
            rec.update(status=outcome["status"], outcome_sha256=digest(outcome), completed_at=today_utc(),
                       charged_seconds=time.monotonic()-started)
            atomic_json(self.path(state["task_id"]), state)
        except BaseException as exc:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            rec.update(status="interrupted", error=str(exc), charged_seconds=rec["reserved_seconds"])
            atomic_json(self.path(state["task_id"]), state)
            raise
        shutil.rmtree(run_dir / "scratch", ignore_errors=True)
        return self.read_run(state, run_id)

    def read_run(self, state, run_id, date=None, trade_id=None, research_only=False):
        rec = next((x for x in state["runs"] if x["run_id"] == run_id), None)
        require(rec is not None, "运行编号不属于当前任务")
        path = workspace.run_directory(self.root, state, rec)
        cfg, outcome = records.verify_run(path, rec, root=self.root)
        if research_only:
            require(cfg.get("context", {}).get("phase") != "holdout", "预留期运行只能通过 read_review 查询，不能参与研究期比较")
            periods.assert_research({**state["config"], "partition": {"research_scope": self.active_scope(state)}}, cfg)
        if cfg.get("record_version") in (2, 3, 4, 5, 6):
            require(cfg["task_id"] == state["task_id"] and cfg["config_hash"] == state["config_hash"], "运行所属任务不符")
        if rec["status"] not in ("completed", "failed"):
            outcome = {"status": rec["status"], "error": rec.get("error", "计算尚未完成提交"),
                       "uncommitted_outcome_status": outcome.get("status") if outcome else None}
        if outcome and outcome.get("result") and (date or trade_id):
            for name in ("daily", "decisions", "orders", "fills", "ledger"):
                rows = outcome["result"].get(name, [])
                outcome["result"][name] = [x for x in rows if (not date or date in (x.get("date"),x.get("decision_date"),x.get("execution_date"))) and (not trade_id or x.get("id") == trade_id)]
        cfg["platform"] = {k:v for k,v in cfg["platform"].items() if k != "sources"}
        usage = self.summary(state)
        return {"record": rec, "input": cfg, "outcome": outcome, "remaining": usage["remaining"], "quota_policy": usage["quota_policy"]}

    def compare_runs(self, state, run_ids):
        require(isinstance(run_ids, list) and 2 <= len(run_ids) <= 20, "比较需要 2 至 20 个运行编号")
        return report.compare([self.read_run(state, r, research_only=True) for r in run_ids], state["config"].get("statistics"))


def inspect_data(root, task, **kwargs): return Platform(root).dispatch(task, "inspect_data", **kwargs)
def run_analysis(root, task, **kwargs): return Platform(root).dispatch(task, "run_analysis", **kwargs)
def run_backtest(root, task, **kwargs): return Platform(root).dispatch(task, "run_backtest", **kwargs)
def compare_runs(root, task, **kwargs): return Platform(root).dispatch(task, "compare_runs", **kwargs)
def read_run(root, task, **kwargs): return Platform(root).dispatch(task, "read_run", **kwargs)

"""Submission, explicit selection, recorded checks and immutable releases.

All account calculations go through Platform.execute with the same writer lock,
usage ledger, supervisor and backtest. Workflow IDs are request IDs within A.
"""
from copy import deepcopy
from pathlib import Path
import math
import os
import shutil
import tempfile
import time

from core import data, diagnostics, periods, records, report, review_plan, workspace, parameters
from core.account import validate_rules
from core.common import (LabError, atomic_json, date, digest, dumps, identifier,
                         immutable_text, number, read_json, require, sync_dir, today_utc)

HOLD = 'def decide(history, holding, params):\n    return {"target": 1, "reason": "平台买入并持有基准"}\n'
METRICS = {"development_excess", "max_drawdown", "sharpe", "pbo", "dsr", "cost_excess",
           "neighbour_excess_min", "holdout_excess", "independent_holdout"}


def validate_policy(policy):
    require(isinstance(policy, dict) and set(policy) == {"freeze_authorized", "conditions", "cost_stress"}, "评审政策须含 freeze_authorized、conditions、cost_stress")
    require(type(policy["freeze_authorized"]) is bool, "冻结授权须为布尔值")
    require(isinstance(policy["conditions"], list), "采用条件须为列表")
    for item in policy["conditions"]:
        require(isinstance(item, dict) and set(item) == {"metric", "op", "value"}
                and item["metric"] in METRICS and item["op"] in (">=", "<="), "采用条件字段或指标错误")
        number(item["value"])
    stress = policy["cost_stress"]
    require(isinstance(stress, dict) and set(stress) == {"commission_multiplier", "slippage_add"}, "成本检查须指定佣金倍数和附加滑点")
    require(number(stress["commission_multiplier"]) >= 1 and number(stress["slippage_add"]) >= 0
            and (number(stress["commission_multiplier"]) > 1 or number(stress["slippage_add"]) > 0), "成本压力必须比原条件更差")


class ReviewService:
    def __init__(self, platform, state, lock_fd=None):
        self.p, self.state, self.fd = platform, state, lock_fd
        self.root, self.task = platform.root, state["task_id"]
        self.cfg = platform.effective_config(state)
        self.stats = diagnostics.settings(self.cfg.get("statistics"))
        self.current = None
        self.refs = {}
        self.checks = {}
        self.plan = None

    def save(self):
        atomic_json(self.p.path(self.task), self.state)

    def directory(self, request_id):
        return workspace.safe_path(self.root, f"research/{self.task}/platform/reviews/{identifier(request_id)}")

    def read(self, request_id):
        flow = self.state.get("workflows", {}).get(request_id)
        require(flow is not None, "流程请求编号不存在")
        if flow.get("stage3_extension_sha256"):
            require(flow["stage3_extension_sha256"] == self.state.get("stage3_extension_sha256"), "评审权限扩展与流程记录不符")
            self.p.stage3_extension(self.state)
        if flow.get("platform"):
            records.verify_platform(self.root, flow["platform"])
        path = self.directory(request_id)
        saved = read_json(path / "input.json")
        require(digest(saved) == flow["input_sha256"], "评审或滚动请求材料被修改")
        output = None
        if flow["status"] in ("completed", "failed"):
            output = read_json(path / "outcome.json")
            require(digest(output) == flow["outcome_sha256"], "评审或滚动结果被修改")
        return {"record": deepcopy(flow), "input": saved, "result": output}

    def call(self, operation, request, *, advance=True):
        require(workspace.is_goal(self.task), "第三阶段操作需要 A 编号目标")
        if operation == "load_release":
            require(set(request) == {"release_id"}, "load_release 字段错误")
            return self.load_release(request["release_id"])
        if operation == "read_review":
            require(set(request) <= {"request_id"}, "read_review 字段错误")
            if request.get("request_id"):
                return self.view(request["request_id"])
            return {"workflows": deepcopy(self.state.get("workflows", {})),
                    "selections": deepcopy(self.state.get("review_selections", {})),
                    "holdout_use": deepcopy(self.state.get("holdout_use", [])),
                    "releases": deepcopy(self.state.get("releases", {}))}
        require(self.fd is not None, "写操作需要平台计算锁")
        request_id = identifier(request.get("request_id"))
        input_value = {"operation": operation, "request": request, "config_hash": self.state["config_hash"]}
        require(len(dumps(input_value).encode()) <= 2*1024*1024, "流程请求超过2MiB上限")
        require(not any(r["request_id"] == request_id for r in self.state["runs"]), "请求编号已经用于账户或分析运行，不能复用为流程编号")
        fingerprint = digest(input_value)
        existing = self.state.get("workflows", {}).get(request_id)
        if existing:
            require(existing["input_sha256"] == fingerprint, "同请求编号内容冲突；流程未重跑")
            if advance:
                self.advance(request_id)
            return self.view(request_id)
        # Validate before publishing; accepted workflows keep their failures.
        require(operation in ("submit_review", "select_candidate", "inspect_review", "return_review", "freeze_release", "walk_forward"), "未知评审操作")
        reserve = self.cfg["limits"]["seconds"] if operation in ("inspect_review", "walk_forward", "submit_review") else 0
        path = self.directory(request_id)
        immutable_text(path / "input.json", dumps(input_value)+"\n")
        sequence = max((w.get("sequence", 0) for w in self.state.get("workflows", {}).values()), default=0) + 1
        flow = {"sequence": sequence, "operation": operation, "request_id": request_id, "input_sha256": fingerprint,
                "status": "running", "accepted_at": today_utc(), "review_id": request.get("review_id"),
                "format_version": 2, "platform": records.save_platform(self.root, records.platform_version())}
        if self.state.get("stage3_extension_sha256"):
            flow["stage3_extension_sha256"] = self.state["stage3_extension_sha256"]
        self.state.setdefault("workflows", {})[request_id] = flow
        self.current = request_id
        flow["reserved_seconds"] = reserve
        self.save()
        started = time.monotonic()
        account_seconds_before = sum(r.get("charged_seconds", r["reserved_seconds"]) for r in self.state["runs"])
        try:
            result = getattr(self, operation)(request)
            status = "completed"
        except (LabError, KeyError, ValueError, TypeError, OSError) as exc:
            result = {"status": "incomplete", "error": str(exc), "run_refs": self.refs,
                      "meaning": "检查未完成，不能据此判断策略无效或冻结；修复后用新请求编号检查"}
            if self.plan is not None:
                result["check_plan"] = self.plan
                result["checks"] = {name: self.checks.get(name, {"status": "not_completed", "reason": "流程中断："+str(exc)})
                                    for name in self.plan["checks"]}
            status = "failed"
        atomic_json(path / "outcome.json", result)
        account_seconds_after = sum(r.get("charged_seconds", r["reserved_seconds"]) for r in self.state["runs"])
        flow.update(status=status, outcome_sha256=digest(result), completed_at=today_utc(),
                    charged_seconds=max(0, time.monotonic()-started-(account_seconds_after-account_seconds_before)))
        self.save()
        if advance:
            self.advance(request_id)
        return self.view(request_id)

    def inspection_request(self, review_id):
        # Reserve a separate E under the same writer lock before publishing the
        # intent, so retries and interrupted requests cannot choose another E.
        base = workspace.goal_directory(self.root, self.task)
        numbers = [int(p.name[2:]) for p in base.iterdir()
                   if p.name.startswith("E-") and p.name[2:].isdigit()]
        experiment = workspace.experiment_id("E-"+str(max(numbers, default=0)+1).zfill(3))
        self.p.experiment_platform(self.state, experiment)
        return {"request_id": "auto-check-"+digest({"task": self.task, "trigger": self.current})[:32],
                "review_id": review_id, "experiment_id": experiment}

    def automatic_freeze_request(self, inspection_id, check):
        submission = self.read(check["review_id"])["result"]
        candidate = next(c for c in submission["candidates"] if c["run_id"] == check["selected_run_id"])
        token = digest({"task": self.task, "inspection": inspection_id})[:24]
        return {"request_id": "auto-freeze-"+token, "review_id": check["review_id"],
                "inspection_id": inspection_id, "release_id": "release-"+self.task+"-"+token,
                "expected_source_sha256": candidate["input"]["source_sha256"], "expected_params": candidate["params"]}

    def automatic_gate(self, trigger_id, review_id):
        returns = self.state.get("review_returns", {}).get(review_id, [])
        if returns and self.workflow_order(returns[-1]) > self.workflow_order(trigger_id):
            return {"status": "returned", "reason": "该自动检查意图之后已退回；重复旧请求只查询，补充后须重新送审或重新选择"}
        choices = self.state.get("review_selections", {}).get(review_id, [])
        if choices and choices[-1] != trigger_id:
            return {"status": "superseded", "reason": "已存在后续选择，不能用旧选择请求启动检查或冻结新候选"}
        return None

    def advance(self, request_id):
        accepted = self.read(request_id)
        if accepted["record"]["status"] != "completed":
            return
        request = accepted["result"].get("automatic_inspection")
        if not request or self.automatic_gate(request_id, request["review_id"]):
            return
        # The parent intent is durable before any child starts. An existing
        # failed/interrupted child is read as-is, never silently retried.
        worker = ReviewService(self.p, self.state, self.fd)
        try:
            inspected = worker.call("inspect_review", request, advance=False)
        except LabError as exc:
            self.state["workflows"][request_id]["automatic_blocker"] = str(exc)
            self.save()
            # Validation can fail before a child is accepted. Keep the original
            # intent visible rather than claiming an inspection completed.
            return
        check = inspected["result"]
        if (inspected["record"]["status"] == "completed" and check["status"] == "ready"
                and self.cfg["review_policy"]["freeze_authorized"]):
            ReviewService(self.p, self.state, self.fd).call(
                "freeze_release", self.automatic_freeze_request(request["request_id"], check), advance=False)

    def view(self, request_id):
        value = self.read(request_id)
        result = value["result"] or {}
        request = result.get("automatic_inspection")
        if not request:
            return value
        entry = self.state.get("workflows", {}).get(request["request_id"])
        gate = self.automatic_gate(request_id, request["review_id"])
        progress = {"status": "pending", "inspection_request": request}
        if entry:
            inspected = self.read(request["request_id"])
            progress["inspection"] = inspected
            check = inspected["result"] or {}
            progress["status"] = check.get("status", "running" if entry["status"] == "running" else "incomplete")
            if entry["status"] == "completed" and check.get("status") == "ready":
                freeze = self.automatic_freeze_request(request["request_id"], check)
                if freeze["request_id"] in self.state.get("workflows", {}):
                    frozen = self.read(freeze["request_id"])
                    progress["freeze"] = frozen
                    progress["status"] = (frozen["result"] or {}).get("status", "incomplete")
                elif gate:
                    progress.update(gate)
                else:
                    progress["status"] = "awaiting_freeze_authorization" if not self.cfg["review_policy"]["freeze_authorized"] else "pending_freeze"
        elif gate:
            progress.update(gate)
        else:
            progress["reason"] = value["record"].get("automatic_blocker", "自动检查尚未接收；read_review 不启动计算，重复原送审/选择请求可接续尚未开始的步骤")
            if value["record"].get("automatic_blocker"):
                progress["status"] = "incomplete"
        value["automatic_review"] = progress
        return value

    def workflow_order(self, request_id):
        flow = self.state["workflows"][request_id]
        # JSON objects are saved with sorted keys, so dictionary iteration is
        # not chronology. New flows use a durable sequence even after restart.
        # Legacy engineering records have timestamps but no sequence.
        return (flow.get("sequence", 0), flow["accepted_at"], request_id)

    def run(self, run_id, research=False):
        value = self.p.read_run(self.state, run_id, research_only=research)
        require(value["record"]["status"] == "completed", "关联运行未成功完成")
        self.refs[run_id] = {"input": value["record"]["input_sha256"], "outcome": value["record"]["outcome_sha256"]}
        return value

    def source(self, run):
        return (workspace.run_directory(self.root, self.state, run["record"]) / "source.py").read_text(encoding="utf-8")

    def compute(self, step, source, params, experiment, scope, rules, phase="review", version=None, seed=0, parameter_spec=None):
        # Each actual calculation has its own persistent request and usage record.
        token = digest({"workflow": self.current, "step": step})[:24]
        source_path = f"research/{self.task}/{experiment}/check_{token}.py"
        path = workspace.workspace_path(self.root, self.task, source_path)
        if not path.exists():
            immutable_text(path, source)
        require(path.read_text(encoding="utf-8") == source, "检查源码工作副本改变；使用新检查请求，原材料保留")
        request = {"request_id": "step-"+token, "experiment_id": experiment, "source_path": source_path,
                   "source": source, "params": params, "seed": seed, "question": f"平台 {self.current}: {step}"}
        if parameter_spec is not None:
            request["parameter_spec"] = parameter_spec
        context = {"workflow_id": self.current, "step": step, "phase": phase, "scope": scope, "rules": rules,
                   "account_start": "empty_initial_cash", "data_version": version or self.cfg["data_version"]}
        value = self.p.execute(self.state, "run_backtest", request, self.fd, context=context)
        require(value["record"]["status"] == "completed", f"{step} 回测未完成：{value['outcome'].get('error', '')}")
        return self.run(value["record"]["run_id"])

    def submitted(self, review_id):
        result = self.read(review_id)
        require(result["record"]["operation"] == "submit_review" and result["record"]["status"] == "completed", "送审未成功完成")
        submission = result["result"]
        for candidate in submission["candidates"]:
            original = self.run(candidate["run_id"])
            require(original["record"]["input_sha256"] == candidate["input_sha256"]
                    and original["record"]["outcome_sha256"] == candidate["outcome_sha256"]
                    and digest(candidate["source"].encode()) == original["input"]["source_sha256"], "送审源码或来源运行不符")
        saved_ids = set(submission["all_run_ids_at_submission"])
        comparison_keys = ("operation", "source_sha256", "params", "seed", "scope", "rules", "data_version", "platform", "parameter_spec")
        historical_identities = set()
        for rec in self.state["runs"]:
            if rec["run_id"] in saved_ids:
                saved, _ = records.verify_run(workspace.run_directory(self.root, self.state, rec), rec, root=self.root)
                historical_identities.add(digest({k: saved.get(k) for k in comparison_keys}))
        for rec in self.state["runs"]:
            if rec["run_id"] in saved_ids:
                continue
            directory = workspace.run_directory(self.root, self.state, rec)
            inp, _ = records.verify_run(directory, rec, root=self.root)
            require(inp.get("context", {}).get("phase", "research") in ("review", "holdout")
                    or digest({k: inp.get(k) for k in comparison_keys}) in historical_identities,
                    "送审后新增了研究尝试，原搜索统计已不完整；请保留原记录并重新送审")
        return submission

    def selection(self, review_id, submission):
        choices = self.state.get("review_selections", {}).get(review_id, [])
        if choices:
            selection = self.read(choices[-1])["result"]
            require(selection and selection["status"] == "selected", "当前选择无效")
            return selection["run_id"], choices[-1]
        require(len(submission["candidates"]) == 1, "多个候选须由研究员调用 select_candidate 选定一个并说明理由")
        return submission["candidates"][0]["run_id"], review_id

    def submit_review(self, req):
        require(set(req) == {"request_id", "candidates", "history"}, "送审字段须为 request_id、candidates、history")
        require("review_policy" in self.cfg, "任务未预先配置评审条件；不能查看结果后临时制定或降低要求")
        require(isinstance(req["candidates"], list) and 1 <= len(req["candidates"]) <= 20, "送审需要 1 至 20 个明确候选")
        require(isinstance(req["history"], dict) and {"complete", "analysis", "external"} <= set(req["history"]) <= {"complete", "analysis", "external", "replacements"}, "相关搜索说明须包含 complete、analysis、external")
        require(type(req["history"]["complete"]) is bool and isinstance(req["history"]["analysis"], list)
                and isinstance(req["history"]["external"], list), "搜索记录格式错误")
        candidates, runs = [], []
        for item in req["candidates"]:
            require(isinstance(item, dict) and set(item) == {"run_id", "reason"},
                    "候选只提交运行编号和送审理由；检测项目、附近参数及检查方法由平台决定")
            require(isinstance(item["reason"], str) and item["reason"].strip(), "送审理由不能为空")
            run = self.run(item["run_id"], research=True)
            require(run["input"]["operation"] == "run_backtest" and run["input"].get("context", {}).get("phase", "research") not in ("review", "holdout"), "候选必须来自研究期正式账户回测")
            require(run["input"]["scope"] == self.p.active_scope(self.state), "送审候选须覆盖完整研究执行区间；局部分段不能冒充完整策略")
            candidates.append({**item, "source": self.source(run), "params": run["input"]["params"],
                               "input": run["input"], "check_plan": review_plan.build(run["input"], self.cfg, self.stats),
                               "input_sha256": run["record"]["input_sha256"],
                               "outcome_sha256": run["record"]["outcome_sha256"]})
            runs.append(run)
        require(len({c["run_id"] for c in candidates}) == len(candidates), "候选重复")
        comparison = {"status": "skipped", "reason": "仅一个候选，跳过候选间比较"}
        if len(runs) > 1:
            comparison = report.compare(runs, self.stats)
            if comparison["comparable"]:
                first = candidates[0]
                b = self.compute("submission_buy_hold", HOLD, {}, first["input"]["experiment_id"],
                                 first["input"]["scope"], first["input"]["rules"])
                comparison = report.compare([b]+runs, self.stats)
        automatic = self.inspection_request(self.current) if len(candidates) == 1 else None
        return {"status": "submitted", "automatic_inspection": automatic, "candidates": candidates, "comparison": comparison,
                "history": req["history"], "all_run_ids_at_submission": [r["run_id"] for r in self.state["runs"]],
                "policy": self.cfg["review_policy"], "statistics": self.stats, "run_refs": self.refs,
                "note": "平台未计算综合分；多个候选仍须研究员选定一个"}

    def select_candidate(self, req):
        require(set(req) == {"request_id", "review_id", "run_id", "reason", "previous_failure"}, "选择须包含候选、理由及前一失败的影响说明")
        submission = self.submitted(req["review_id"])
        require(len(submission["candidates"]) > 1, "单候选由平台自动检查；补充或修改后请重新送审")
        require(req["run_id"] in [x["run_id"] for x in submission["candidates"]], "只能选已送审候选；修改版应新 E 后重新送审")
        require(submission["comparison"].get("comparable", len(submission["candidates"]) == 1), "候选比较口径不一致，须先补齐共同口径结果")
        require(isinstance(req["reason"], str) and req["reason"].strip(), "选择理由不能为空")
        old = self.state.get("review_selections", {}).get(req["review_id"], [])
        checks = [x for x in self.state.get("workflows", {}).values() if x.get("review_id") == req["review_id"] and x["operation"] == "inspect_review"]
        if old or checks:
            require(isinstance(req["previous_failure"], str) and req["previous_failure"].strip(), "改选须说明前一个失败是自身问题还是共同问题")
        automatic = self.inspection_request(req["review_id"])
        self.state.setdefault("review_selections", {}).setdefault(req["review_id"], []).append(self.current)
        return {"status": "selected", "run_id": req["run_id"], "reason": req["reason"],
                "previous_failure": req["previous_failure"], "holdout_already_used": bool(self.state.get("holdout_use")),
                "automatic_inspection": automatic}

    def history(self, submission, selected):
        all_runs, analyses, failures, unique = [], [], [], {}
        account_identities = {}
        replacements = submission["history"].get("replacements", {})
        require(isinstance(replacements, dict), "同口径补算映射须为旧运行编号到新运行编号")
        replacement_origins = {}
        external_refs, analysis_catalog = [], {}
        for rid in submission["all_run_ids_at_submission"]:
            rec = next(r for r in self.state["runs"] if r["run_id"] == rid)
            if rec["status"] != "completed":
                failures.append(rid)
                continue
            run = self.run(rid)
            phase = run["input"].get("context", {}).get("phase", "research")
            if phase in ("review", "holdout"):
                continue
            if run["input"]["operation"] == "run_analysis":
                analyses.append(rid)
                value = run["outcome"]["result"]["value"]
                if isinstance(value, dict) and "search_trials" in value:
                    analysis_catalog[rid] = value["search_trials"]
                continue
            all_runs.append(rid)
            if rid in replacements:
                repaired = self.run(replacements[rid], research=True)
                require(all(repaired["input"][k] == run["input"][k] for k in ("source_sha256", "params", "seed")), "同口径补算必须保留原策略源码、参数和种子；不能以新策略替换淘汰方案")
                replacement_origins[rid] = replacements[rid]
                run = repaired
            inp = run["input"]
            identity = digest({k: inp[k] for k in ("source_sha256", "params", "seed", "scope", "rules", "data_version", "platform")})
            unique.setdefault(identity, []).append(run)
            account_identities[rid] = identity
        require(set(replacements) <= set(all_runs), "补算映射含不存在或非账户研究运行")
        require(all(v in submission["all_run_ids_at_submission"] for v in replacements.values()), "补算结果须在送审前完成")
        issues = []
        declaration = submission["history"]
        if not declaration["complete"]:
            issues.append("研究员声明搜索记录不完整")
        notes = declaration["analysis"]
        require(all(isinstance(n, dict) and set(n) == {"run_id", "kind", "note", "trials"} for n in notes), "分析搜索说明字段错误")
        require(len({n["run_id"] for n in notes}) == len(notes), "分析搜索说明重复")
        if {n["run_id"] for n in notes} != set(analyses):
            issues.append("未逐一解释相关分析脚本是否筛选过规则")
        declared_rules, rules_by_account = set(), {}
        for note in notes:
            require(note["kind"] in ("descriptive", "screening") and isinstance(note["note"], str) and note["note"].strip(), "分析用途必须明确说明")
            require(isinstance(note["trials"], list), "分析内部的规则尝试须逐项列出")
            reported = analysis_catalog.get(note["run_id"])
            if reported is not None and (note["kind"] != "screening" or reported != note["trials"]):
                issues.append("分析脚本自动保存的 search_trials 与搜索披露不一致")
            if note["kind"] == "screening":
                if not note["trials"]:
                    issues.append("筛选分析缺少逐项规则和结果")
                for trial in note["trials"]:
                    require(isinstance(trial, dict) and {"rule", "result", "account_run_id"} <= set(trial), "分析尝试须保存规则、结果及可比账户运行引用")
                    rule_hash = digest(trial["rule"])
                    declared_rules.add(rule_hash)
                    identity = account_identities.get(trial["account_run_id"])
                    if identity is not None:
                        rules_by_account.setdefault(identity, set()).add(rule_hash)
                    if identity is None:
                        issues.append("分析内筛选方案缺少同口径平台账户序列")
        if any(len(rules) > 1 for rules in rules_by_account.values()):
            issues.append("不同筛选规则共用了同一账户结果，无法复核实际尝试数量")
        if set(analysis_catalog) - {n["run_id"] for n in notes}:
            issues.append("分析脚本已记录的批量筛选未披露")
        for external in declaration["external"]:
            require(isinstance(external, dict) and {"task_id", "run_id", "reason"} <= set(external), "外部搜索须关联任务/运行并说明影响；不能仅填次数")
            if not external["task_id"] or not external["run_id"]:
                issues.append("外部或旧系统搜索记录不完整")
                continue
            other = self.p.state(external["task_id"])
            run = self.p.read_run(other, external["run_id"], research_only=True)
            require(run["record"]["status"] == "completed" and run["input"]["operation"] == "run_backtest", "外部引用不是已完成平台回测")
            external_refs.append({"task_id": external["task_id"], "run_id": external["run_id"],
                                  "input": run["record"]["input_sha256"], "outcome": run["record"]["outcome_sha256"]})
            # External references remain explicit; their data must be the same.
            inp = run["input"]
            identity = digest({k: inp[k] for k in ("source_sha256", "params", "seed", "scope", "rules", "data_version", "platform")})
            unique.setdefault(identity, []).append(run)
        representatives = [values[0] for values in unique.values()]
        selected_index = None
        for i, values in enumerate(unique.values()):
            if any(r["record"]["run_id"] == selected for r in values):
                selected_index = i
        require(selected_index is not None, "所选候选缺少研究尝试记录")
        if any(not report.compare([representatives[0], r], self.stats)["comparable"] for r in representatives[1:]):
            issues.append("搜索方案的范围、费用、数据或平台口径不一致，须保留并补齐可比结果")
        dates = [[r["date"] for r in diagnostics.returns(x["outcome"]["result"])] for x in representatives]
        if any(ds != dates[0] for ds in dates):
            issues.append("搜索收益日期不对齐")
        require(len(representatives) <= 100, "首版统计每次最多处理100种已记录方案，超出时明确暂缓；不会静默抽掉淘汰方案")
        values = [[r["return"] for r in diagnostics.returns(x["outcome"]["result"])] for x in representatives]
        return {"status": "complete" if not issues else "incomplete", "issues": sorted(set(issues)),
                "account_executions": len(all_runs), "distinct_trials": len(unique), "declared_analysis_rules": len(declared_rules),
                "failed_attempts": failures,
                "replacements": replacement_origins, "external_refs": external_refs,
                "trials": [{"representative_run_id": xs[0]["record"]["run_id"], "run_ids": list(dict.fromkeys(x["record"]["run_id"] for x in xs))}
                           for xs in unique.values()], "analysis_declarations": notes, "external": declaration["external"],
                "series": values, "selected_index": selected_index,
                "boundary": "自动汇总本A全部研究回测；外部搜索及分析内部筛选依赖明确披露，不能自动证明完整"}

    def inspect_review(self, req):
        require(set(req) == {"request_id", "review_id", "experiment_id"}, "检查须指定送审请求和本次 E")
        submission = self.submitted(req["review_id"])
        selected, selection_id = self.selection(req["review_id"], submission)
        candidate = next(x for x in submission["candidates"] if x["run_id"] == selected)
        self.plan = candidate.get("check_plan")
        original = self.run(selected)
        inp, source = candidate["input"], candidate["source"]
        experiment = workspace.experiment_id(req["experiment_id"])
        version, _ = self.p.experiment_platform(self.state, experiment)
        require(self.state["workflows"][self.current]["platform"] == inp["platform"] and version == inp["platform"], "检查平台或运行环境与送审版本不同；先在新 E 重算研究结果后重新送审")
        policy = submission["policy"]
        plan = review_plan.build(inp, self.cfg, self.stats)
        require(candidate.get("check_plan") == plan, "送审时的平台检查方案与当前实现不一致，须重新送审；AI 不能修改方案")
        self.plan = plan
        checks, values = self.checks, {}
        history = self.history(submission, selected)
        checks["search_history"] = {k: v for k, v in history.items() if k != "series"}
        if history["issues"]:
            checks["pbo"] = diagnostics.unavailable("相关搜索材料不完整："+"；".join(history["issues"]), "incomplete")
            checks["dsr"] = deepcopy(checks["pbo"])
        else:
            checks["pbo"] = diagnostics.pbo(history["series"], self.stats)
            checks["dsr"] = diagnostics.dsr(history["series"], history["selected_index"], self.stats)
        result = original["outcome"]["result"]
        checks["sharpe"] = diagnostics.sharpe([r["return"] for r in diagnostics.returns(result)], self.stats)
        checks["periods"] = {"status": "computed", "rows": diagnostics.periods(result, self.stats)}
        values.update(max_drawdown=float(result["metrics"]["max_drawdown"]), sharpe=checks["sharpe"].get("annualized"),
                      pbo=checks["pbo"].get("value"), dsr=checks["dsr"].get("value"))
        scope, rules = inp["scope"], inp["rules"]
        replay = self.compute("reproduce", source, inp["params"], experiment, scope, rules, seed=inp["seed"], parameter_spec=inp.get("parameter_spec"))
        checks["reproduce"] = {"status": "passed" if replay["outcome"]["result"] == result else "failed", "run_id": replay["record"]["run_id"]}
        baseline = self.compute("buy_hold", HOLD, {}, experiment, scope, rules)
        comparison = report.compare([baseline, original], self.stats)
        require(comparison["comparable"], "候选与买入持有口径不一致")
        checks["baseline"] = {"status": "computed", **comparison}
        baseline_return = float(baseline["outcome"]["result"]["metrics"]["return"])
        values["development_excess"] = float(result["metrics"]["return"]) - baseline_return
        bundle = data.load_version(self.root, inp["data_version"])
        checks["account_data"] = {"status": "passed", "method": "重新验证数据、逐日输入边界、原始估值、费用及账本重算；原材料与平台指纹已核对"}
        checks["historical_availability"] = {"status": "passed" if bundle["metadata"]["history_availability"] == "verified" else "insufficient",
                                             "evidence": bundle["metadata"]["history_availability"],
                                             "reason": "事后下载假设不能替代逐时点可得性核查"}
        # Perturb only future quotes inside the research execution interval.
        # Keep cash-dividend record-date prices fixed: those prices anchor the
        # unchanged cash amount/factor identity, even if ex/pay is in holdout.
        # Reserved-period events must not move the development cutoff forward.
        days = [d for d in bundle["calendar"] if scope["start"] <= d <= scope["end"]]
        cut = days[len(days)//2]
        anchors = {e["record_date"] for e in bundle["events"] if e["type"] == "cash_dividend"}
        changed_days = [d for d in days if d > cut and d not in anchors]
        if not changed_days:
            checks["future_data"] = diagnostics.unavailable("研究区间内没有足够的非分红登记日行情做未来扰动检查")
        else:
            modified = deepcopy(bundle)
            price_rows = list(modified["bars"])
            for key in ("execution_minutes", "execution_window_minutes"):
                price_rows.extend(modified.get(key, {}).get("bars", []))
            for bar in price_rows:
                if bar["date"] in changed_days:
                    for key in ("open", "high", "low", "close", "up_limit", "down_limit"):
                        if key in bar:
                            bar[key] = str(number(bar[key])+number(rules["price_tick"])) if number(bar[key]) else bar[key]
            modified["metadata"]["source"] += "; engineering future perturbation, not market data"
            altered = data.save_version(self.root, modified)
            changed = self.compute("future_perturbation", source, inp["params"], experiment, scope, rules, version=altered, seed=inp["seed"], parameter_spec=inp.get("parameter_spec"))
            same = all([r for r in result[key] if r["date"] <= cut] == [r for r in changed["outcome"]["result"][key] if r["date"] <= cut]
                       for key in ("decisions", "daily"))
            checks["future_data"] = {"status": "passed" if same else "failed", "cutoff": cut,
                                     "perturbed_dates": changed_days, "preserved_dividend_anchors": sorted(anchors.intersection(days)),
                                     "run_id": changed["record"]["run_id"], "limit": "输入隔离与未来扰动检查不能识别源码里硬编码的历史答案，仍需源码审阅"}
        neighbours = []
        parameter_plan = plan["parameters"]
        for i, case in enumerate(parameter_plan["cases"]):
            run = self.compute("neighbour_"+str(i), source, case["params"], experiment, scope, rules, seed=inp["seed"], parameter_spec=inp.get("parameter_spec"))
            neighbours.append({**case, "run_id": run["record"]["run_id"], "metrics": run["outcome"]["result"]["metrics"],
                               "observation": parameters.observation(result, run["outcome"]["result"], baseline_return)})
        coverage = deepcopy(parameter_plan["coverage"])
        if neighbours:
            coverage.update(status="complete_declared", checked_paths=deepcopy(coverage["declared_paths"]))
        checks["parameters"] = {"status": "computed" if neighbours else parameter_plan["status"],
                                "rows": neighbours, "reason": parameter_plan["reason"], "owner": "platform", "original_params_unchanged": True,
                                "coverage": coverage, "excluded": parameter_plan["excluded"],
                                "original": parameters.behaviour(result), "summary": parameters.summarize(neighbours)}
        values["neighbour_excess_min"] = min([float(r["metrics"]["return"])-baseline_return for r in neighbours], default=None)
        cost_rules = deepcopy(rules)
        cost_rules["commission"] = str(number(rules["commission"])*number(policy["cost_stress"]["commission_multiplier"]))
        cost_rules["slippage"] = str(number(rules["slippage"])+number(policy["cost_stress"]["slippage_add"]))
        validate_rules(cost_rules)
        require(any(number(cost_rules[k]) > number(rules[k]) for k in ("commission", "slippage")), "成本压力没有实际提高费用或滑点，须在任务中事先明确有效条件")
        stressed = self.compute("higher_cost", source, inp["params"], experiment, scope, cost_rules, seed=inp["seed"], parameter_spec=inp.get("parameter_spec"))
        stressed_base = self.compute("higher_cost_buy_hold", HOLD, {}, experiment, scope, cost_rules)
        checks["cost"] = {"status": "computed", **report.compare([stressed_base, stressed], self.stats)}
        values["cost_excess"] = float(stressed["outcome"]["result"]["metrics"]["return"])-float(stressed_base["outcome"]["result"]["metrics"]["return"])
        technical = ("reproduce", "account_data", "historical_availability", "future_data")
        blocked = [name for name in technical if checks[name]["status"] != "passed"]
        if history["issues"]:
            blocked.append("search_history")
        if checks["parameters"]["status"] not in ("computed", "not_applicable"):
            blocked.append("parameters")
        preconditions = self.evaluate(policy, values, exclude_holdout=True)
        holdout = self.cfg.get("partition", {}).get("holdout_scope")
        if holdout is None:
            checks["holdout"] = {"status": "not_applicable", "reason": "不足三年或旧任务未按新规则预留；不虚构独立证据"}
            values["independent_holdout"] = 0
        elif blocked or any(x["status"] != "passed" for x in preconditions):
            checks["holdout"] = {"status": "not_opened", "reason": "研究期检查未通过或未完成，预留期尚未打开"}
        else:
            previous = self.state.get("holdout_use", [])
            independent = self.cfg["partition"]["prior_use"] == "unseen" and not previous
            # Publish consumption before any holdout computation, including a
            # failed or interrupted first run. A later version never resets it.
            use = {"workflow": self.current, "review_id": req["review_id"], "selection_id": selection_id,
                   "run_id": selected, "scope": holdout, "independent_at_open": independent, "opened_at": today_utc()}
            self.state.setdefault("holdout_use", []).append(use)
            self.save()
            tested = self.compute("holdout_selected", source, inp["params"], experiment, holdout, rules, phase="holdout", seed=inp["seed"], parameter_spec=inp.get("parameter_spec"))
            held = self.compute("holdout_buy_hold", HOLD, {}, experiment, holdout, rules, phase="holdout")
            checks["holdout"] = {"status": "computed", "independent": independent,
                                 "prior_use": self.cfg["partition"]["prior_use"], **report.compare([held, tested], self.stats),
                                 "account": "双方在检验起点从空仓和相同初始现金开始，前置历史仅供指标使用"}
            values["holdout_excess"] = float(tested["outcome"]["result"]["metrics"]["return"])-float(held["outcome"]["result"]["metrics"]["return"])
            values["independent_holdout"] = int(independent)
        conditions = self.evaluate(policy, values)
        if not conditions:
            blocked.append("未事先配置采用条件")
        incomplete = blocked or any(x["status"] == "insufficient" for x in conditions)
        status = "deferred" if incomplete else ("rejected" if any(x["status"] == "failed" for x in conditions) else "ready")
        return {"status": status, "review_id": req["review_id"], "selection_id": selection_id, "selected_run_id": selected,
                "candidate_sha256": digest(candidate), "check_plan": plan, "review_platform": self.state["workflows"][self.current]["platform"], "checks": checks, "values": values, "conditions": conditions,
                "blockers": blocked, "run_refs": self.refs, "policy": policy,
                "meaning": "ready 只表示满足本轮明确条件；无阈值统计只展示，不自动标为通过；不启动账户"}

    def evaluate(self, policy, values, exclude_holdout=False):
        rows = []
        for item in policy["conditions"]:
            if exclude_holdout and item["metric"] in ("holdout_excess", "independent_holdout"):
                continue
            actual = values.get(item["metric"])
            passed = None if actual is None else (number(actual) >= number(item["value"]) if item["op"] == ">=" else number(actual) <= number(item["value"]))
            rows.append({**item, "actual": actual, "status": "insufficient" if passed is None else ("passed" if passed else "failed")})
        return rows

    def return_review(self, req):
        require(set(req) == {"request_id", "review_id", "action", "reason", "use_opened_period"}, "退回字段错误")
        self.submitted(req["review_id"])
        require(req["action"] in ("supplement", "modify", "reselect", "defer", "end"), "退回动作须为补充、修改、改选、暂缓或结束")
        require(isinstance(req["reason"], str) and req["reason"].strip() and type(req["use_opened_period"]) is bool, "退回需要明确理由和数据使用决定")
        if req["use_opened_period"]:
            require(bool(self.state.get("holdout_use")), "预留期尚未打开")
            self.state["holdout_released_to_research"] = True
        self.state.setdefault("review_returns", {}).setdefault(req["review_id"], []).append(self.current)
        return {"status": "returned", **req, "holdout_independence_restored": False}

    def freeze_release(self, req):
        require(set(req) == {"request_id", "review_id", "inspection_id", "release_id", "expected_source_sha256", "expected_params"}, "冻结须明确审查、版本及期望代码参数")
        submission = self.submitted(req["review_id"])
        selected, selection_id = self.selection(req["review_id"], submission)
        candidate = next(x for x in submission["candidates"] if x["run_id"] == selected)
        inspection = self.read(req["inspection_id"])
        check = inspection["result"]
        require(inspection["record"]["operation"] == "inspect_review" and inspection["record"]["status"] == "completed"
                and check["status"] == "ready", "必要检查未通过或未完成，不能冻结")
        require(check["review_id"] == req["review_id"] and check["selection_id"] == selection_id
                and check["selected_run_id"] == selected and check["candidate_sha256"] == digest(candidate), "当前选择与已检查版本不同")
        newer = [key for key, value in self.state["workflows"].items() if value["operation"] == "inspect_review" and value.get("review_id") == req["review_id"]]
        require(max(newer, key=self.workflow_order) == req["inspection_id"], "存在更新的检查，不能忽略其失败或未完成状态沿用旧通过结果")
        returns = self.state.get("review_returns", {}).get(req["review_id"], [])
        require(not returns or self.workflow_order(returns[-1]) < self.workflow_order(req["inspection_id"]), "检查后已退回，不能沿用退回前的通过结果")
        require(self.cfg["review_policy"]["freeze_authorized"], "本任务没有冻结授权")
        require(req["expected_source_sha256"] == candidate["input"]["source_sha256"] and req["expected_params"] == candidate["params"], "请求冻结的代码或参数不是检查过的版本")
        require(check.get("check_plan") == candidate.get("check_plan") and set(check["checks"]) == set(review_plan.CHECKS), "平台必审项目不完整或计划不符")
        require(check["policy"] == self.cfg["review_policy"] and check["conditions"] == self.evaluate(check["policy"], check["values"])
                and check["conditions"] and all(x["status"] == "passed" for x in check["conditions"]), "采用条件不符")
        for run_id, expected in check["run_refs"].items():
            run = self.run(run_id)
            require(self.refs[run_id] == expected, "检查所引用的运行材料变化")
        self.verify_external(check)
        release_id = identifier(req["release_id"])
        directory = workspace.safe_path(self.root, "releases/"+release_id)
        require(not directory.exists(), "冻结版本已存在，不能覆盖")
        package = {"format_version": 1, "task_id": self.task, "release_id": release_id, "candidate": candidate,
                   "submission": submission, "inspection": check, "selection_id": selection_id,
                   "selection": self.read(selection_id)["result"] if selection_id != req["review_id"] else {"reason": "仅送审一个候选", "run_id": selected},
                   "partition": self.cfg.get("partition"), "holdout_use": self.state.get("holdout_use", []),
                   "platform": candidate["input"]["platform"], "dependencies": records.runtime_environment(),
                   "adoption": "满足本轮明确配置的条件，不代表未来盈利，不启动模拟盘"}
        directory.parent.mkdir(exist_ok=True)
        pending = Path(tempfile.mkdtemp(prefix=".pending-", dir=directory.parent))
        try:
            immutable_text(pending / "source.py", candidate["source"])
            immutable_text(pending / "release.json", dumps(package)+"\n")
            manifest = {name: digest((pending/name).read_bytes()) for name in ("source.py", "release.json")}
            immutable_text(pending / "manifest.json", dumps(manifest)+"\n")
            os.rename(pending, directory)
            sync_dir(directory.parent)
        finally:
            if pending.exists():
                shutil.rmtree(pending)
        self.state.setdefault("releases", {})[release_id] = {"manifest_sha256": digest(manifest), "inspection_id": req["inspection_id"], "freeze_request_id": self.current}
        self.save()
        return {"status": "frozen", "release_id": release_id, "path": str(directory), "account_started": False}

    def load_release(self, release_id):
        entry = self.state.get("releases", {}).get(identifier(release_id))
        require(entry, "冻结版本不属于本目标或尚未完成提交")
        freeze = self.read(entry["freeze_request_id"])
        require(freeze["record"]["status"] == "completed" and freeze["result"]["status"] == "frozen", "冻结操作尚未完整提交")
        directory = workspace.safe_path(self.root, "releases/"+release_id)
        manifest = read_json(workspace.safe_path(directory, "manifest.json"))
        require(digest(manifest) == entry["manifest_sha256"] and set(manifest) == {"source.py", "release.json"}, "冻结版本清单被修改")
        require({p.name for p in directory.iterdir()} == {"source.py", "release.json", "manifest.json"}, "冻结版本包含额外文件")
        for name, sha in manifest.items():
            require(digest(workspace.safe_path(directory, name).read_bytes()) == sha, "冻结版本文件被修改")
        package = read_json(directory / "release.json")
        require(package["task_id"] == self.task and package["release_id"] == release_id, "冻结版本归属不符")
        require(digest((directory/"source.py").read_bytes()) == package["candidate"]["input"]["source_sha256"], "冻结源码不符")
        records.verify_platform(self.root, package["platform"])
        data.load_version(self.root, package["candidate"]["input"]["data_version"])
        inspection = self.read(entry["inspection_id"])
        require(inspection["result"] == package["inspection"] and inspection["result"]["status"] == "ready", "冻结版本的评审依据不符")
        for run_id, hashes in package["inspection"]["run_refs"].items():
            self.run(run_id)
            require(self.refs[run_id] == hashes, "冻结版本的关联证据变化")
        self.verify_external(package["inspection"])
        return {"status": "loaded", "release": package, "source": (directory/"source.py").read_text(encoding="utf-8"), "account_started": False}

    def verify_external(self, inspection):
        for ref in inspection["checks"]["search_history"]["external_refs"]:
            other = self.p.state(ref["task_id"])
            run = self.p.read_run(other, ref["run_id"], research_only=True)
            require(run["record"]["input_sha256"] == ref["input"] and run["record"]["outcome_sha256"] == ref["outcome"], "外部搜索证据被修改")

    def walk_forward(self, req):
        from core.walk_forward import execute
        return execute(self, req)

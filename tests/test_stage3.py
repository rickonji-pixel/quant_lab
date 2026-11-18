import copy
import json
import math
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from core import backtest, data, diagnostics, fixtures, periods
from core.common import LabError, atomic_json, digest, read_json
from core.research import Platform, OPERATIONS
from core.review import HOLD
from core.parameters import NO_PARAMETERS

STRATEGY = 'def decide(h,s,p):\n return {"target": int(len(h)%p.get("cycle",3)!=0), "reason":"工程周期样例"}\n'


def parameter_spec(params):
    # Explicit declarations for these known engineering fixtures only.
    fields = []
    for key, value in params.items():
        if type(value) in (int, float, bool):
            fields.append({"path": [key], "type": {int: "integer", float: "number", bool: "boolean"}[type(value)],
                           "description": "工程样例参数 "+key})
    return {**copy.deepcopy(NO_PARAMETERS), "fields": fields}


def synthetic(start="2024-01-01", end="2024-03-29"):
    b = fixtures.bundle()
    days, d = [], date.fromisoformat(start)
    while d <= date.fromisoformat(end):
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    b["calendar"] = days
    b["bars"] = [{"date": d, "open": str(round(10+i*.003+math.sin(i)*.1, 4)),
                  "close": str(round(10+i*.003+math.sin(i+.5)*.1, 4)), "high": "30", "low": "1",
                  "volume": "10000", "amount": "100000", "available_date": d} for i, d in enumerate(days)]
    b["factors"] = [{"date": d, "factor": "1", "effective_date": d, "available_date": d} for d in days]
    b["metadata"].update(requested_start=start, requested_end=end)
    return b


class InternalReviewHarness(Platform):
    """Exercise individual private steps for corruption/recovery tests.

    Production entrypoints never use this harness; automatic public flows are
    covered separately by AutomaticReviewTests with an unmodified Platform.
    """
    def dispatch(self, task, operation, **request):
        if operation in ("submit_review", "select_candidate", "inspect_review", "freeze_release"):
            from core.review import ReviewService
            with self.lock() as fd:
                state = self.state(task)
                self.recover(state)
                return ReviewService(self, state, fd).call(operation, request, advance=False)
        return super().dispatch(task, operation, **request)


class StatisticsTests(unittest.TestCase):
    def test_calendar_three_year_boundary_and_nine_months(self):
        b = synthetic("2022-01-01", "2024-12-31")
        scope = {**fixtures.scope(b), "history_start": "2022-01-01", "start": "2022-01-01", "end": "2024-12-31"}
        p = periods.partition(scope, b, "unseen")
        self.assertEqual(p["calendar_boundary"], "2024-04-01")
        self.assertEqual(p["research_scope"]["end"], "2024-03-29")
        self.assertEqual(p["holdout_scope"]["start"], "2024-04-01")
        shorter_backtest = periods.partition({**scope, "start": "2022-06-01"}, b)
        self.assertEqual(shorter_backtest["holdout_scope"], p["holdout_scope"])
        short = periods.partition({**scope, "history_start": "2022-01-02", "start": "2022-01-02"}, b)
        self.assertIsNone(short["holdout_scope"])
        self.assertEqual(periods.months("2024-11-30", -9), "2024-02-29")
        long = periods.partition({**scope, "start": "2020-01-01"}, b)
        self.assertEqual(long["calendar_boundary"], "2024-04-01")

    def test_pbo_hand_rank_examples(self):
        cfg = {"pbo_partitions": 2, "pbo_metric": "return"}
        flip = diagnostics.pbo([[.02]*6+[-.01]*6, [-.01]*6+[.02]*6], cfg)
        stable = diagnostics.pbo([[.02]*12, [.01]*12], cfg)
        self.assertEqual(flip["value"], 1)
        self.assertEqual(stable["value"], 0)
        self.assertEqual(flip["splits"][0]["oos_relative_ranks"], [1/3])
        self.assertEqual(diagnostics.pbo([[.01]*12], cfg)["status"], "not_applicable")
        self.assertEqual(diagnostics.pbo([[.01]*12, [.02]*12], {"pbo_partitions": 2})["status"], "insufficient")

    def test_platform_parameter_plan_handles_types_caps_and_no_mutation(self):
        from core.review_plan import parameter_plan
        params = {"window": 20, "threshold": 0.5, "enabled": True}
        before = copy.deepcopy(params)
        plan = parameter_plan(params, parameter_spec(params))
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(len(plan["cases"]), 5)
        self.assertEqual([x["params"]["window"] for x in plan["cases"] if x["path"] == ["window"]], [18, 22])
        self.assertEqual(params, before)
        for case in plan["cases"]:
            self.assertEqual(sum(params[k] != case["params"][k] for k in params), 1)
        self.assertEqual(parameter_plan({"choice": "text"})["status"], "insufficient")
        self.assertEqual(parameter_plan({str(i): i for i in range(11)}, parameter_spec({str(i): i for i in range(11)}))["cases"], [])
        self.assertEqual(parameter_plan({"overflow": 1.79e308}, parameter_spec({"overflow": 1.79e308}))["status"], "insufficient")
        self.assertEqual(parameter_plan({})["status"], "insufficient")
        self.assertEqual(parameter_plan({}, NO_PARAMETERS)["status"], "not_applicable")

    def test_sharpe_hand_and_degenerate(self):
        s = diagnostics.sharpe([-.01, 0, .01])
        self.assertEqual(s["daily"], 0)
        self.assertAlmostEqual(s["kurtosis"], 1.5)
        self.assertEqual(s["skewness"], 0)
        self.assertEqual(diagnostics.sharpe([0]*20)["status"], "insufficient")
        x = [-.02, .01, .03, -.01, .02, .01]*4
        out = diagnostics.dsr([x, [-v for v in x]], 0)
        self.assertEqual(out["raw_trials"], 2)
        self.assertAlmostEqual(out["effective_trials"], 2)
        self.assertGreater(out["value"], 0)
        self.assertLess(out["value"], 1)
        # Independent 60-digit mpmath calculation of the original equation:
        # daily SR +/-2, variance 8, N=2, skew=0, kurtosis=1.5, T=3.
        golden = diagnostics.dsr([[.01,.02,.03],[-.01,-.02,-.03]], 0)
        self.assertAlmostEqual(golden["benchmark_daily_sharpe"], 1.47009011399502641409, places=13)
        self.assertAlmostEqual(golden["value"], .72969381468606598152, places=13)
        identical = diagnostics.dsr([x, x], 0)
        self.assertAlmostEqual(identical["effective_trials"], 1)
        self.assertEqual(identical["benchmark_daily_sharpe"], 0)
        self.assertEqual(diagnostics.dsr([x], 0)["status"], "not_applicable")


class StageThreeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="quant-stage3-test-"))
        self.p = InternalReviewHarness(self.root)
        self.b = synthetic()
        self.task = "A-0001"
        self.cfg = {"scope": fixtures.scope(self.b), "data_version": data.save_version(self.root, self.b),
                    "rules": fixtures.rules(), "budget": {"analyses": 10, "backtests": 100, "checks": 100, "total_seconds": 2000},
                    "limits": {"seconds": 10, "memory_mb": 128, "output_bytes": 1048576},
                    "allowed_operations": sorted(OPERATIONS), "purpose": "第三阶段工程样例，非研究胜出策略",
                    "statistics": {"pbo_partitions": 2, "pbo_metric": "return"},
                    "review_policy": {"freeze_authorized": True, "conditions": [{"metric": "development_excess", "op": ">=", "value": -1}],
                                      "cost_stress": {"commission_multiplier": 2, "slippage_add": .001}}}
        self.p.create_task(self.task, self.cfg)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_code(self, name="original", source=HOLD, params=None, experiment="E-001"):
        return self.p.dispatch(self.task, "run_backtest", request_id=name, experiment_id=experiment,
                               source=source, params=params or {}, parameter_spec=parameter_spec(params or {}))

    def call(self, op, **args):
        result = self.p.dispatch(self.task, op, **args)
        self.assertEqual(result["record"]["status"], "completed", result)
        return result["result"]

    def submit(self, runs, name="submission", **overrides):
        candidates = [{"run_id": r["record"]["run_id"], "reason": "只为验收平台流程"} for r in runs]
        return self.call("submit_review", request_id=name, candidates=candidates,
                         history=overrides.get("history", {"complete": True, "analysis": [], "external": []}))

    def inspect(self, name="inspection", review="submission"):
        return self.call("inspect_review", request_id=name, review_id=review, experiment_id="E-010")

    def test_single_candidate_checks_freeze_load_and_tamper(self):
        original = self.run_code()
        submission = self.submit([original])
        self.assertEqual(submission["comparison"]["status"], "skipped")
        checked = self.inspect()
        self.assertEqual(checked["status"], "ready", checked)
        self.assertEqual(set(checked["checks"]), {"search_history", "pbo", "dsr", "sharpe", "periods", "reproduce", "baseline",
                                                 "account_data", "historical_availability", "future_data", "parameters", "cost", "holdout"})
        self.assertEqual(checked["checks"]["pbo"]["status"], "not_applicable")
        before = self.p.dispatch(self.task, "read_run")["used"]
        cached = self.inspect()
        self.assertEqual(cached, checked)
        self.assertEqual(before, self.p.dispatch(self.task, "read_run")["used"])
        # Changing the work file does not overwrite the submitted code.
        (self.root/f"research/{self.task}/E-001/strategy.py").write_text(STRATEGY)
        wrong = self.p.dispatch(self.task, "freeze_release", request_id="wrong_params", review_id="submission", inspection_id="inspection", release_id="wrong",
                                expected_source_sha256=original["input"]["source_sha256"], expected_params={"changed": 1})
        self.assertIn("不是检查过", wrong["result"]["error"])
        frozen = self.call("freeze_release", request_id="freeze", review_id="submission", inspection_id="inspection", release_id="engineering-only",
                           expected_source_sha256=original["input"]["source_sha256"], expected_params={})
        self.assertFalse(frozen["account_started"])
        loaded = self.p.dispatch(self.task, "load_release", release_id="engineering-only")
        self.assertEqual(loaded["source"], HOLD)
        (self.root/"releases/engineering-only/source.py").write_text(STRATEGY)
        with self.assertRaisesRegex(LabError, "文件被修改"):
            self.p.dispatch(self.task, "load_release", release_id="engineering-only")

    def test_latest_inspection_uses_acceptance_order_after_reload(self):
        original = self.run_code()
        self.submit([original])
        self.assertEqual(self.inspect("z_old_pass")["status"], "ready")
        freeze = dict(review_id="submission", inspection_id="z_old_pass", release_id="must-not-freeze",
                      expected_source_sha256=original["input"]["source_sha256"], expected_params={})
        from core.review import ReviewService
        # Later inspection fails; its identifier sorts before the older pass.
        with patch.object(ReviewService, "inspect_review", side_effect=LabError("injected later check failure")):
            failed = self.p.dispatch(self.task, "inspect_review", request_id="a_new_failure", review_id="submission", experiment_id="E-010")
        self.assertEqual(failed["record"]["status"], "failed")
        self.p = InternalReviewHarness(self.root)
        denied = self.p.dispatch(self.task, "freeze_release", request_id="freeze-old", **freeze)
        self.assertEqual(denied["record"]["status"], "failed", denied)
        self.assertIn("更新的检查", denied["result"]["error"])
        self.assertFalse((self.root/"releases/must-not-freeze").exists())
        # A new actual pass supersedes both preceding attempts regardless of id.
        self.call("return_review", request_id="z_return", review_id="submission", action="supplement",
                  reason="修复后重新检查", use_opened_period=False)
        self.assertEqual(self.inspect("b_new_pass")["status"], "ready")
        result = self.call("freeze_release", request_id="freeze-current",
                           **{**freeze, "inspection_id": "b_new_pass", "release_id": "current"})
        self.assertEqual(result["status"], "frozen")

    def test_multiple_candidates_need_explicit_choice_and_repeat_not_new_trial(self):
        a = self.run_code("a", STRATEGY, {"cycle": 3})
        b = self.run_code("b", STRATEGY, {"cycle": 4})
        repeat = self.run_code("repeat", STRATEGY, {"cycle": 3})
        self.submit([a, b])
        pending = self.p.dispatch(self.task, "inspect_review", request_id="too_early", review_id="submission", experiment_id="E-010")
        self.assertEqual(pending["record"]["status"], "failed")
        self.call("select_candidate", request_id="choose", review_id="submission", run_id=a["record"]["run_id"], reason="本样例人工选第一个，不用综合分", previous_failure="前次未选择，属于流程未完成")
        checked = self.inspect()
        self.assertEqual(checked["checks"]["search_history"]["distinct_trials"], 2)
        self.assertEqual(checked["checks"]["search_history"]["account_executions"], 3)
        self.assertEqual(checked["checks"]["pbo"]["status"], "computed")
        self.assertEqual(checked["checks"]["dsr"]["status"], "computed")
        self.assertEqual(checked["status"], "ready", checked)

    def test_missing_history_and_changed_freeze_parameters_do_not_pass(self):
        r = self.run_code()
        self.submit([r], history={"complete": False, "analysis": [], "external": []})
        checked = self.inspect()
        self.assertEqual(checked["status"], "deferred")
        self.assertEqual(checked["checks"]["pbo"]["status"], "incomplete")
        rejected = self.p.dispatch(self.task, "freeze_release", request_id="freeze", review_id="submission", inspection_id="inspection",
                                   release_id="bad", expected_source_sha256=r["input"]["source_sha256"], expected_params={"changed": 1})
        self.assertEqual(rejected["record"]["status"], "failed")
        self.assertFalse((self.root/"releases/bad").exists())

    def test_negative_criterion_is_strategy_rejection_not_run_failure(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["review_policy"]["conditions"][0]["value"] = 10
        self.task = "A-0002"
        self.p.create_task(self.task, cfg)
        r = self.run_code()
        self.submit([r])
        checked = self.inspect()
        self.assertEqual(checked["status"], "rejected")
        self.call("return_review", request_id="stop", review_id="submission", action="end", reason="示例条件明确不满足", use_opened_period=False)
        self.assertEqual(self.p.dispatch(self.task, "read_review")["workflows"]["inspection"]["status"], "completed")

    def test_compute_failure_is_incomplete_and_recovery_keeps_usage(self):
        from core.review import ReviewService
        original = ReviewService.compute
        def fail_baseline(service, step, *args, **kwargs):
            if step == "buy_hold":
                raise LabError("工程模拟：账户计算不可用")
            return original(service, step, *args, **kwargs)
        r = self.run_code(); self.submit([r])
        with patch.object(ReviewService, "compute", fail_baseline):
            outcome = self.p.dispatch(self.task, "inspect_review", request_id="inspection", review_id="submission", experiment_id="E-010")
        self.assertEqual(outcome["record"]["status"], "failed")
        self.assertIn("账户计算不可用", outcome["result"]["error"])
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"]["checks"], 2)
        self.assertEqual(self.p.dispatch(self.task, "inspect_review", request_id="inspection", review_id="submission", experiment_id="E-010"), outcome)
        state = self.p.state(self.task)
        state["workflows"]["inspection"]["status"] = "running"
        atomic_json(self.p.path(self.task), state)
        recovered = Platform(self.root).dispatch(self.task, "read_review", request_id="inspection")
        self.assertEqual(recovered["record"]["status"], "interrupted")
        self.assertIsNone(recovered["result"])

    def test_walk_forward_order_usage_and_no_concatenation(self):
        out = self.call("walk_forward", request_id="walk", experiment_id="E-020", source=STRATEGY,
                        params_grid=[{"cycle": 3}, {"cycle": 4}], start="2024-01-01", end="2024-03-29",
                        train_months=1, test_months=1, step_months=1, expanding=True, selection_metric="return", seed=0)
        # February is complete; March 29 is not the full final calendar month.
        self.assertEqual(len(out["windows"]), 1)
        w = out["windows"][0]
        self.assertLess(w["information_cutoff"], w["test"]["start"])
        self.assertEqual(len(w["train_run_ids"]), 2)
        state = self.p.state(self.task)
        legs = [self.p.read_run(state, key) for key in [*w["train_run_ids"], w["test_run_id"]]]
        self.assertTrue(all(run["outcome"]["result"]["backtest_engine"]["name"] == "cpp_backtest" for run in legs))
        self.assertEqual(len({run["input"]["backtest_engine"]["sha256"] for run in legs}), 1)
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"]["checks"], 3)
        self.assertIn("不拼接", out["account"])
        self.assertNotIn("total_return", out)

    def test_partition_blocks_inspection_analysis_backtest_and_old_result_query(self):
        b = synthetic("2022-01-01", "2024-12-31")
        cfg = copy.deepcopy(self.cfg)
        cfg["scope"] = {**fixtures.scope(b), "history_start": "2022-01-01", "start": "2022-01-01", "end": "2024-12-31"}
        cfg["data_version"] = data.save_version(self.root, b)
        cfg["prior_data_use"] = "seen"
        self.task = "A-0002"; self.p.create_task(self.task, cfg)
        with self.assertRaisesRegex(LabError, "日期越权"):
            self.p.dispatch(self.task, "inspect_data", start="2024-04-01", end="2024-12-31")
        fetched = self.p.dispatch(self.task, "inspect_data")
        self.assertEqual(fetched["data"][-1]["date"], "2024-03-29")
        analyzed = self.p.dispatch(self.task, "run_analysis", request_id="a", experiment_id="E-001",
                                  source='def analyze(d,p,o):\n return {"last":d[-1]["date"]}\n')
        self.assertEqual(analyzed["outcome"]["result"]["value"]["last"], "2024-03-29")
        with self.assertRaisesRegex(LabError, "未授权配置"):
            self.p.dispatch(self.task, "run_backtest", request_id="bad", experiment_id="E-001", source=HOLD, end="2024-12-31")
        # An internal holdout result exists but cannot leak through read_run or compare_runs.
        with self.p.lock() as fd:
            state = self.p.state(self.task)
            hold = self.p.execute(state, "run_backtest", {"request_id": "holdout", "experiment_id": "E-002", "source": HOLD}, fd,
                                  context={"phase": "holdout", "scope": state["config"]["partition"]["holdout_scope"]})
        with self.assertRaisesRegex(LabError, "read_review"):
            self.p.dispatch(self.task, "read_run", run_id=hold["record"]["run_id"])
        with self.assertRaisesRegex(LabError, "read_review"):
            self.p.dispatch(self.task, "compare_runs", run_ids=[hold["record"]["run_id"]]*2)

    def test_fresh_account_has_no_pre_start_dividend_eligibility(self):
        b = fixtures.bundle()
        e = {"id": "cash", "type": "cash_dividend", "announced_date": "2024-01-01", "record_date": "2024-01-03",
             "ex_date": "2024-01-04", "pay_date": "2024-01-08", "cash_per_share": "0.5"}
        b["events"] = [e]
        factor = str(10.5/10)
        for f in b["factors"]:
            if f["date"] >= e["ex_date"]:
                f["factor"] = factor
        r = backtest.run(b, {**fixtures.scope(b), "start": e["ex_date"]}, fixtures.rules(), lambda *_: {"target": 1, "reason": "hold"}, {})
        self.assertTrue(all(float(x["receivable"]) == 0 for x in r["daily"]))
        self.assertFalse(any(x.get("kind") == "dividend" for x in r["ledger"]))

    def test_holdout_only_selected_and_reselection_never_resets_independence(self):
        # Sparse calendar is explicitly a synthetic engineering fixture, not
        # an assertion about exchange trading days over these three years.
        b = synthetic("2022-01-01", "2024-12-31")
        keep = set(b["calendar"][::20] + ["2024-03-29", "2024-04-01", "2024-12-31"])
        b["calendar"] = [d for d in b["calendar"] if d in keep]
        b["bars"] = [r for r in b["bars"] if r["date"] in keep]
        b["factors"] = [r for r in b["factors"] if r["date"] in keep]
        # A dividend entirely in the reserved period must not prevent the
        # development-period future-quote check or change its cutoff.
        ex_index = next(i for i, day in enumerate(b["calendar"]) if day >= "2024-07-01")
        ex, record = b["calendar"][ex_index], b["calendar"][ex_index-1]
        b["events"] = [{"id": "reserved-dividend", "type": "cash_dividend", "announced_date": record,
                        "record_date": record, "ex_date": ex, "pay_date": ex, "cash_per_share": "0.1"}]
        from core.common import number
        prior_close = number(next(row["close"] for row in b["bars"] if row["date"] == record))
        factor = str(prior_close/(prior_close-number("0.1")))
        for row in b["factors"]:
            if row["date"] >= ex:
                row["factor"] = factor
        cfg = copy.deepcopy(self.cfg)
        cfg["scope"] = {**fixtures.scope(b), "history_start": "2022-01-01", "start": "2022-01-01", "end": "2024-12-31"}
        cfg["data_version"] = data.save_version(self.root, b)
        cfg["prior_data_use"] = "unseen"
        cfg["review_policy"]["conditions"].append({"metric": "independent_holdout", "op": ">=", "value": 1})
        self.task = "A-0002"; self.p.create_task(self.task, cfg)
        a = self.run_code("a")
        b = self.run_code("b", STRATEGY, {"cycle": 3}, "E-002")
        self.submit([a, b])
        self.call("select_candidate", request_id="first", review_id="submission", run_id=a["record"]["run_id"], reason="明确选定A", previous_failure="")
        first = self.inspect()
        self.assertEqual(first["status"], "ready", first)
        self.assertTrue(first["checks"]["holdout"]["independent"])
        state = self.p.state(self.task)
        held = [self.p.read_run(state, r["run_id"]) for r in state["runs"]
                if self.p.read_run(state, r["run_id"])["input"].get("context", {}).get("phase") == "holdout"]
        self.assertEqual(len(held), 2)
        native = a["input"]["backtest_engine"]
        self.assertEqual(native["name"], "cpp_backtest")
        for run in held:
            self.assertEqual(run["input"]["backtest_engine"], native)
            self.assertEqual(run["outcome"]["result"]["backtest_engine"], native)
        self.assertTrue(all(x["input"]["source_sha256"] == a["input"]["source_sha256"] for x in held))
        with self.assertRaisesRegex(LabError, "read_review"):
            self.p.dispatch(self.task, "read_run", run_id=held[0]["record"]["run_id"])
        self.call("return_review", request_id="return", review_id="submission", action="reselect", reason="工程测试改选路径，承认已看过预留期", use_opened_period=False)
        self.call("select_candidate", request_id="second", review_id="submission", run_id=b["record"]["run_id"], reason="工程测试改选B", previous_failure="A并未失效；本次仅验证已见数据不能重置")
        second = self.inspect("inspection_b")
        self.assertFalse(second["checks"]["holdout"]["independent"])
        self.assertEqual(second["status"], "rejected")
        self.assertEqual(len(self.p.state(self.task)["holdout_use"]), 2)

    def test_required_unavailable_statistic_defers_and_actual_interruption_recovers(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["review_policy"]["conditions"].append({"metric": "dsr", "op": ">=", "value": .5})
        self.task = "A-0002"; self.p.create_task(self.task, cfg)
        r = self.run_code(); self.submit([r])
        checked = self.inspect()
        self.assertEqual(checked["status"], "deferred")
        self.assertEqual(checked["checks"]["dsr"]["status"], "not_applicable")
        from core.review import ReviewService
        compute = ReviewService.compute
        def interrupt_after_real_run(service, *args, **kwargs):
            compute(service, *args, **kwargs)
            raise KeyboardInterrupt("工程注入：一次真实计算完成后调用端中断")
        used = self.p.dispatch(self.task, "read_run")["used"]["checks"]
        with patch.object(ReviewService, "compute", interrupt_after_real_run), self.assertRaises(KeyboardInterrupt):
            self.p.dispatch(self.task, "inspect_review", request_id="interrupted", review_id="submission", experiment_id="E-010")
        recovered = Platform(self.root).dispatch(self.task, "read_review", request_id="interrupted")
        self.assertEqual(recovered["record"]["status"], "interrupted")
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"]["checks"], used+1)

    def test_analysis_batch_cannot_be_declared_as_one_account_trial(self):
        from core.review import ReviewService
        r = self.run_code()
        trials = [{"rule": "规则一", "result": .1, "account_run_id": r["record"]["run_id"]},
                  {"rule": "规则二", "result": .2, "account_run_id": r["record"]["run_id"]}]
        analysis = self.p.dispatch(self.task, "run_analysis", request_id="screen", experiment_id="E-002",
                                  source="def analyze(d,p,o):\n return "+repr({"search_trials": trials})+"\n")
        submitted = self.submit([r], history={"complete": True, "external": [], "analysis": [
            {"run_id": analysis["record"]["run_id"], "kind": "screening", "note": "两种规则的原始筛选记录", "trials": trials}]})
        history = ReviewService(self.p, self.p.state(self.task)).history(submitted, r["record"]["run_id"])
        self.assertEqual(history["declared_analysis_rules"], 2)
        self.assertEqual(history["status"], "incomplete")
        self.assertTrue(any("共用了" in x for x in history["issues"]))

    def test_different_screened_rules_cannot_use_identical_replays(self):
        from core.review import ReviewService
        first = self.run_code("first")
        repeat = self.run_code("repeat", experiment="E-002")
        trials = [{"rule": "rule-one", "result": .1, "account_run_id": first["record"]["run_id"]},
                  {"rule": "rule-two", "result": .2, "account_run_id": repeat["record"]["run_id"]}]
        analysis = self.p.dispatch(self.task, "run_analysis", request_id="screen", experiment_id="E-003",
                                  source="def analyze(d,p,o):\n return "+repr({"search_trials": trials})+"\n")
        submitted = self.submit([first], history={"complete": True, "external": [], "analysis": [
            {"run_id": analysis["record"]["run_id"], "kind": "screening", "note": "different rules", "trials": trials}]})
        history = ReviewService(self.p, self.p.state(self.task)).history(submitted, first["record"]["run_id"])
        self.assertEqual(history["distinct_trials"], 1)
        self.assertEqual(history["status"], "incomplete")

    def test_new_research_invalidates_submission_but_exact_replay_does_not(self):
        from core.review import ReviewService
        a = self.run_code()
        self.submit([a])
        self.run_code("repeat", experiment="E-002")
        ReviewService(self.p, self.p.state(self.task)).submitted("submission")
        self.run_code("new", STRATEGY, {"cycle": 3}, "E-003")
        with self.assertRaisesRegex(LabError, "新增了研究尝试"):
            ReviewService(self.p, self.p.state(self.task)).submitted("submission")


class AutomaticReviewTests(unittest.TestCase):
    def setUp(self):
        StageThreeTests.setUp(self)
        self.p = Platform(self.root)

    tearDown = StageThreeTests.tearDown
    run_code = StageThreeTests.run_code

    def submit(self, runs, name="submit", history=None):
        return self.p.dispatch(self.task, "submit_review", request_id=name,
            candidates=[{"run_id": r["record"]["run_id"], "reason": "工程验证候选"} for r in runs],
            history=history or {"complete": True, "analysis": [], "external": []})

    def test_single_submission_checks_freezes_and_reloads_without_ai_steps(self):
        from core.review_plan import CHECKS
        from core.gateway import ResearchGateway
        r = self.run_code()
        submitted = self.submit([r])
        auto = submitted["automatic_review"]
        self.assertEqual(auto["status"], "frozen", auto)
        inspection = auto["inspection"]["result"]
        self.assertEqual(set(inspection["checks"]), set(CHECKS))
        self.assertEqual(inspection["check_plan"]["owner"], "platform")
        self.assertNotEqual(auto["inspection_request"]["experiment_id"], "E-001")
        release = auto["freeze"]["result"]["release_id"]
        self.assertEqual(self.p.dispatch(self.task, "load_release", release_id=release)["source"], HOLD)
        used = self.p.dispatch(self.task, "read_run")["used"]
        self.p = Platform(self.root)
        self.assertEqual(self.submit([r]), submitted)
        self.assertEqual(self.p.dispatch(self.task, "read_review", request_id="submit"), submitted)
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"], used)
        tools = ResearchGateway(self.root, self.task).session()["tools"]
        self.assertNotIn("inspect_review", tools)
        self.assertNotIn("freeze_release", tools)

    def test_multiple_candidates_wait_for_ai_choice_then_platform_determines_checks(self):
        a = self.run_code("a", STRATEGY, {"cycle": 3})
        b = self.run_code("b", STRATEGY, {"cycle": 4}, "E-002")
        sent = self.submit([a, b])
        self.assertIsNone(sent["result"]["automatic_inspection"])
        self.assertFalse(any(w["operation"] == "inspect_review" for w in self.p.state(self.task)["workflows"].values()))
        chosen = self.p.dispatch(self.task, "select_candidate", request_id="choice", review_id="submit", run_id=a["record"]["run_id"], reason="按平台比较选择A", previous_failure="")
        auto = chosen["automatic_review"]
        self.assertEqual(auto["status"], "frozen", auto)
        check = auto["inspection"]["result"]
        self.assertEqual(check["selected_run_id"], a["record"]["run_id"])
        self.assertEqual([c["params"] for c in check["check_plan"]["parameters"]["cases"]], [{"cycle": 2}, {"cycle": 4}])
        self.assertEqual([x["params"] for x in check["checks"]["parameters"]["rows"]], [{"cycle": 2}, {"cycle": 4}])
        self.assertEqual(a["input"]["params"], {"cycle": 3})

    def test_ai_cannot_specify_check_list_neighbours_or_invoke_private_steps(self):
        r = self.run_code()
        base = {"candidates": [{"run_id": r["record"]["run_id"], "reason": "candidate"}],
                "history": {"complete": True, "analysis": [], "external": []}}
        for i, extra in enumerate(({"checks": []}, {"skip_checks": ["pbo"]}, {"review_policy": {}})):
            out = self.p.dispatch(self.task, "submit_review", request_id="bad-"+str(i), **base, **extra)
            self.assertEqual(out["record"]["status"], "failed")
        out = self.p.dispatch(self.task, "submit_review", request_id="bad-neighbours",
                              **{**base, "candidates": [{**base["candidates"][0], "neighbours": [], "parameter_note": "免检"}]})
        self.assertEqual(out["record"]["status"], "failed")
        for operation in ("inspect_review", "freeze_release"):
            with self.assertRaisesRegex(LabError, "未允许"):
                self.p.dispatch(self.task, operation, request_id="manual")
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"]["checks"], 1)

    def test_automatic_compute_failure_keeps_all_check_states_and_does_not_freeze(self):
        from core.review_plan import CHECKS
        from core.review import ReviewService
        original = ReviewService.compute
        def fail_baseline(service, step, *args, **kwargs):
            if step == "buy_hold":
                raise LabError("工程模拟：账户计算不可用")
            return original(service, step, *args, **kwargs)
        r = self.run_code()
        with patch.object(ReviewService, "compute", fail_baseline):
            sent = self.submit([r])
        auto = sent["automatic_review"]
        self.assertEqual(auto["status"], "incomplete")
        self.assertEqual(set(auto["inspection"]["result"]["checks"]), set(CHECKS))
        self.assertIn("账户计算不可用", auto["inspection"]["result"]["error"])
        self.assertFalse(self.p.state(self.task).get("releases"))
        used = self.p.dispatch(self.task, "read_run")["used"]
        self.assertEqual(self.submit([r]), sent)
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"], used)

    def test_legacy_budget_does_not_block_automatic_review_or_walk_forward(self):
        state=self.p.state(self.task)
        state["config"]["budget"]={"checks":1,"analyses":1,"backtests":1,"total_seconds":1}
        state["config_hash"]=digest(state["config"])
        atomic_json(self.p.path(self.task),state)
        cfg=copy.deepcopy(state["config"])
        r=self.run_code()
        auto=self.submit([r])["automatic_review"]
        self.assertEqual(auto["status"],"frozen",auto)
        walk=self.p.dispatch(self.task,"walk_forward",request_id="walk-unlimited",experiment_id="E-020",
            source=STRATEGY,params_grid=[{"cycle":3},{"cycle":4}],start="2024-01-01",end="2024-03-29",
            train_months=1,test_months=1,step_months=1,expanding=True,selection_metric="return",seed=0)
        self.assertEqual(walk["result"]["status"],"completed",walk)
        self.assertEqual(self.p.state(self.task)["config"],cfg)
        used=self.p.dispatch(self.task,"read_run")["used"]
        self.assertGreater(used["checks"],1)
        self.assertGreater(used["seconds"],1)
        self.assertEqual(self.p.dispatch(self.task,"read_run")["quota_policy"]["mode"],"unlimited")

    def test_opaque_parameter_domain_defers_without_ai_exemption(self):
        r = self.run_code(params={"mode": "trend"})
        auto = self.submit([r])["automatic_review"]
        self.assertEqual(auto["status"], "deferred", auto)
        check = auto["inspection"]["result"]
        self.assertEqual(check["checks"]["parameters"]["status"], "insufficient")
        self.assertIn("parameters", check["blockers"])
        self.assertFalse(self.p.state(self.task).get("releases"))

    def test_interrupted_automatic_child_is_not_restarted_by_same_submission(self):
        from core.review import ReviewService
        original = self.run_code()
        compute = ReviewService.compute
        def interrupt(service, *args, **kwargs):
            compute(service, *args, **kwargs)
            raise KeyboardInterrupt("automatic review interruption fixture")
        with patch.object(ReviewService, "compute", interrupt), self.assertRaises(KeyboardInterrupt):
            self.submit([original])
        read = Platform(self.root).dispatch(self.task, "read_review", request_id="submit")
        self.assertEqual(read["automatic_review"]["inspection"]["record"]["status"], "interrupted")
        used = self.p.dispatch(self.task, "read_run")["used"]
        self.assertEqual(used["checks"], 2)
        self.assertEqual(self.submit([original]), read)
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"], used)

    def test_returned_pending_review_does_not_start_on_repeat_submission(self):
        from core.review import ReviewService
        r = self.run_code()
        # Crash after durable submission, before the automatic child starts.
        with patch.object(ReviewService, "advance", side_effect=KeyboardInterrupt("before child")), self.assertRaises(KeyboardInterrupt):
            self.submit([r])
        sent = self.p.dispatch(self.task, "read_review", request_id="submit")
        child_id = sent["result"]["automatic_inspection"]["request_id"]
        self.assertNotIn(child_id, self.p.state(self.task)["workflows"])
        self.p.dispatch(self.task, "return_review", request_id="stop", review_id="submit", action="end", reason="结束本次送审", use_opened_period=False)
        used = self.p.dispatch(self.task, "read_run")["used"]
        repeated = self.submit([r])
        self.assertEqual(repeated["automatic_review"]["status"], "returned")
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"], used)
        self.assertNotIn(child_id, self.p.state(self.task)["workflows"])

    def test_superseded_pending_choice_does_not_inspect_the_new_selection(self):
        from core.review import ReviewService
        a = self.run_code("a")
        b = self.run_code("b", STRATEGY, {"cycle": 3}, "E-002")
        self.submit([a, b])
        choice_a = dict(request_id="choice-a", review_id="submit", run_id=a["record"]["run_id"], reason="初选A", previous_failure="")
        with patch.object(ReviewService, "advance", side_effect=KeyboardInterrupt("before child")), self.assertRaises(KeyboardInterrupt):
            self.p.dispatch(self.task, "select_candidate", **choice_a)
        chosen = self.p.dispatch(self.task, "select_candidate", request_id="choice-b", review_id="submit", run_id=b["record"]["run_id"], reason="改选B", previous_failure="原检查未开始，重新比较后改选")
        self.assertEqual(chosen["automatic_review"]["status"], "frozen")
        used = self.p.dispatch(self.task, "read_run")["used"]
        repeated = self.p.dispatch(self.task, "select_candidate", **choice_a)
        self.assertEqual(repeated["automatic_review"]["status"], "superseded")
        self.assertEqual(self.p.dispatch(self.task, "read_run")["used"], used)
        child_id = repeated["result"]["automatic_inspection"]["request_id"]
        self.assertNotIn(child_id, self.p.state(self.task)["workflows"])

    def test_existing_freeze_authorization_is_required_for_automatic_publication(self):
        cfg = copy.deepcopy(self.cfg);cfg["review_policy"]["freeze_authorized"] = False
        self.task = "A-0002";self.p.create_task(self.task, cfg)
        r = self.run_code()
        auto = self.submit([r])["automatic_review"]
        self.assertEqual(auto["status"], "awaiting_freeze_authorization")
        self.assertEqual(auto["inspection"]["result"]["status"], "ready")
        self.assertFalse(self.p.state(self.task).get("releases"))


if __name__ == "__main__":
    unittest.main()

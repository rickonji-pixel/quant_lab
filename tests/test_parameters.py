import copy
import json
import unittest
from pathlib import Path

from core import parameters, records, workspace
from core.common import LabError, read_json
from core.research import Platform
from core.review import HOLD
import test_stage3 as fixture


def spec(*fields, constraints=None, complete=True):
    return {"version": 1, "complete": complete, "note": "工程样例已声明可调整参数",
            "fields": list(fields), "constraints": constraints or []}


def field(name="cycle", kind="integer", **kwargs):
    return {"path": [name], "type": kind, "description": "工程参数 "+name, **kwargs}


CYCLE = spec(field(min=1))


class ParameterDomainTests(unittest.TestCase):
    def test_numeric_bounds_step_and_zero(self):
        declaration = spec(field(min=1), field("fraction", "number", min=0, max=1, step=.05),
                           field("offset", "number"))
        params = {"cycle": 1, "fraction": 1., "offset": 0.}
        before = copy.deepcopy((params, declaration))
        planned = parameters.plan(params, declaration)
        self.assertEqual(planned["status"], "planned")
        self.assertEqual([x["to"] for x in planned["cases"] if x["path"] == ["cycle"]], [2])
        self.assertEqual([x["to"] for x in planned["cases"] if x["path"] == ["fraction"]], [.9])
        self.assertEqual([x["to"] for x in planned["cases"] if x["path"] == ["offset"]], [-.01, .01])
        self.assertEqual(len(planned["excluded"]), 2)
        self.assertEqual((params, declaration), before)
        for case in planned["cases"]:
            parameters.validate(case["params"], declaration)
            self.assertEqual(sum(case["params"][k] != params[k] for k in params), 1)

    def test_integer_grid_anchor_and_negative_value(self):
        out = parameters.plan({"cycle": 11, "offset": -.5},
            spec(field(min=1, step=5), field("offset", "number", step=.1)))
        self.assertEqual([c["to"] for c in out["cases"]], [6, 16, -.6, -.4])

    def test_enum_boolean_and_nested_paths(self):
        nested = {"path": ["nested", 0, "window"], "type": "integer", "min": 1, "description": "嵌套窗口"}
        params = {"mode": "simple", "enabled": True, "nested": [{"window": 20}]}
        declaration = spec(field("mode", "enum", values=["simple", "weighted", "exponential"]),
                           field("enabled", "boolean"), nested)
        out = parameters.plan(params, declaration)
        self.assertEqual(len(out["cases"]), 5)
        self.assertEqual([c["to"] for c in out["cases"]], ["weighted", "exponential", False, 18, 22])
        for c in out["cases"]:
            parameters.validate(c["params"], declaration)

    def test_relationships_exclude_invalid_cases_with_reasons(self):
        constraint = {"left": ["short"], "op": "<", "right": ["long"], "description": "短窗必须小于长窗"}
        out = parameters.plan({"short": 19, "long": 20},
            spec(field("short", min=1), field("long", min=1), constraints=[constraint]))
        self.assertEqual([c["to"] for c in out["cases"]], [17, 22])
        self.assertEqual(len(out["excluded"]), 2)
        self.assertTrue(all("短窗必须小于长窗" in c["reasons"] for c in out["excluded"]))

    def test_missing_incomplete_and_nonadjustable_coverage(self):
        for params in ({}, {"cycle": 3}):
            self.assertEqual(parameters.plan(params)["status"], "insufficient")
        no_params = parameters.plan({}, parameters.NO_PARAMETERS)
        self.assertEqual(no_params["coverage"]["status"], "declared_no_parameters")
        self.assertEqual(no_params["status"], "not_applicable")
        self.assertEqual(parameters.plan({}, spec(complete=False))["status"], "insufficient")
        uncovered = parameters.plan({"cycle": 3, "hidden": 1}, CYCLE)
        self.assertEqual(uncovered["coverage"]["uncovered_paths"], [["hidden"]])
        self.assertEqual(uncovered["cases"], [])
        for params, declaration in [
            ({"cycle": 3}, spec(field(min=3, max=3))),
            ({"mode": "only"}, spec(field("mode", "enum", values=["only"]))),
        ]:
            out = parameters.plan(params, declaration)
            self.assertEqual(out["status"], "insufficient")
            self.assertTrue(out["coverage"]["untestable_paths"])

    def test_invalid_contracts_rejected(self):
        invalid = [
            spec(field(step=0)), spec(field(min=4, max=2)), spec(field(min=1.0)),
            spec(field(), field()), spec(field("absent")), spec(field(checks=[])),
            spec(field("cycle", "enum", values=[3, 3])), spec(field("cycle", "enum", values=[])),
            spec(field("cycle", "number", min=float("nan"))),
            {**CYCLE, "version": True}, {**CYCLE, "complete": "true"}, {**CYCLE, "note": ""},
            spec(field(), constraints=[{"left": ["cycle"], "right": ["cycle"], "op": "<", "description": "bad"}]),
            spec(field(), constraints=[{"left": ["cycle"], "right": ["missing"], "op": "<", "description": "bad"}]),
            spec(field(), constraints=[{"left": ["cycle"], "right": ["cycle"], "op": "eval", "description": "bad"}]),
        ]
        for declaration in invalid:
            with self.subTest(declaration=declaration), self.assertRaises((LabError, ValueError)):
                parameters.validate({"cycle": 3}, declaration)
        for params in ({"cycle": True}, {"cycle": 3.0}, {"cycle": "3"}, {"cycle": float("inf")}):
            with self.subTest(params=params), self.assertRaises(LabError):
                parameters.validate(params, CYCLE)
        with self.assertRaises(LabError):
            parameters.validate({"nested": []}, spec())

    def test_cap_and_overflow_never_select_favorable_subset(self):
        params = {str(i): 5 for i in range(11)}
        out = parameters.plan(params, spec(*(field(str(i)) for i in range(11))))
        self.assertEqual(out["status"], "insufficient")
        self.assertEqual(out["cases"], [])
        huge = parameters.plan({"value": 1.79e308}, spec(field("value", "number")))
        self.assertEqual(huge["status"], "insufficient")
        self.assertEqual(huge["cases"], [])

    def test_large_finite_numbers_with_small_steps_do_not_crash(self):
        for value, f in ((10**50, field("value")), (1e200, field("value", "number", step=1e-100))):
            with self.subTest(value=value):
                out = parameters.plan({"value": value}, spec(f))
                self.assertEqual(out["status"], "planned")
                self.assertEqual(len(out["cases"]), 2)
                for case in out["cases"]:
                    parameters.validate(case["params"], spec(f))

    def test_behavior_report_distinguishes_decisions_and_actual_trades(self):
        original = {"daily": [{"date": "d1", "quantity": 0, "market_value": "0", "equity": "100"},
                              {"date": "d2", "quantity": 1, "market_value": "50", "equity": "100"}],
                    "fills": [{"date": "d2", "quantity": 1}],
                    "decisions": [{"date": "d1", "target": 1, "reason": "old"}],
                    "metrics": {"return": ".1"}}
        changed = copy.deepcopy(original)
        changed["decisions"][0]["reason"] = "new"
        a = parameters.observation(original, changed, .05)
        self.assertTrue(a["same_decisions"])
        self.assertEqual(a["holding_days"], 1)
        self.assertEqual(a["mean_stock_exposure"], .25)
        changed["decisions"][0]["target"] = 0
        b = parameters.observation(original, changed, .05)
        self.assertFalse(b["same_decisions"])
        self.assertTrue(b["same_trades"])
        summary = parameters.summarize([{"observation": a}, {"observation": b}])
        self.assertTrue(summary["all_trading_unchanged"])
        self.assertEqual(summary["distinct_trading_paths"], 1)
        self.assertEqual(summary["positive_excess_cases"], 2)
        self.assertIsNotNone(summary["warning"])
        self.assertEqual(parameters.summarize([])["tested_cases"], 0)


class ParameterWorkflowTests(unittest.TestCase):
    def setUp(self):
        fixture.StageThreeTests.setUp(self)
        self.p = Platform(self.root)

    tearDown = fixture.StageThreeTests.tearDown
    submit = fixture.AutomaticReviewTests.submit

    def run_candidate(self, name="candidate", source=fixture.STRATEGY, params=None, declaration=CYCLE, experiment="E-001"):
        args = {"request_id": name, "experiment_id": experiment, "source": source,
                "params": {"cycle": 3} if params is None else params}
        if declaration is not None:
            args["parameter_spec"] = declaration
        return self.p.dispatch(self.task, "run_backtest", **args)

    def test_spec_persisted_idempotent_and_locked_across_experiments(self):
        original = self.run_candidate()
        self.assertEqual(original["input"]["parameter_spec"], CYCLE)
        self.assertEqual(self.run_candidate(), original)
        narrow = spec(field(min=3, max=4))
        for experiment in ("E-001", "E-002"):
            with self.subTest(experiment=experiment), self.assertRaisesRegex(LabError, "已固定"):
                self.run_candidate("narrow-"+experiment, declaration=narrow, experiment=experiment)
        with self.assertRaisesRegex(LabError, "冲突"):
            self.run_candidate(declaration=narrow)
        self.assertEqual(len(self.p.state(self.task)["runs"]), 1)
        state = self.p.state(self.task)
        directory = workspace.run_directory(self.root, state, original["record"])
        saved = (directory/"input.json").read_bytes()
        (directory/"input.json").write_text(json.dumps({**original["input"], "parameter_spec": narrow}))
        with self.assertRaisesRegex(LabError, "输入被修改"):
            self.p.dispatch(self.task, "read_run", run_id=original["record"]["run_id"])
        (directory/"input.json").write_bytes(saved)

    def test_missing_declaration_runs_but_cannot_freeze_even_with_empty_params(self):
        run = self.run_candidate(source=HOLD, params={}, declaration=None)
        sent = self.submit([run])
        checked = sent["automatic_review"]["inspection"]["result"]
        self.assertEqual(sent["automatic_review"]["status"], "deferred")
        self.assertIn("parameters", checked["blockers"])
        self.assertEqual(checked["checks"]["parameters"]["coverage"]["status"], "insufficient")
        self.assertEqual(checked["checks"]["parameters"]["summary"]["tested_cases"], 0)
        self.assertFalse(self.p.state(self.task).get("releases"))

    def test_binding_distinguishes_boolean_and_integer_enum_values(self):
        declaration = spec(field("choice", "enum", values=[True, False]))
        self.run_candidate(source=HOLD, params={"choice": True}, declaration=declaration)
        changed = spec(field("choice", "enum", values=[1, 0]))
        # Python equality alone treats True == 1; their declared domains and
        # serialized input fingerprints must nevertheless remain distinct.
        parameters.validate({"choice": 1}, changed)
        with self.assertRaisesRegex(LabError, "已固定"):
            self.p.validate_parameter_binding(self.p.state(self.task), HOLD, changed)

    def test_public_review_reports_coverage_and_actual_trading_changes(self):
        run = self.run_candidate()
        sent = self.submit([run])
        self.assertEqual(sent["automatic_review"]["status"], "frozen", sent)
        checked = sent["automatic_review"]["inspection"]["result"]
        report = checked["checks"]["parameters"]
        self.assertEqual(report["coverage"]["status"], "complete_declared")
        self.assertEqual(report["coverage"]["checked_paths"], [["cycle"]])
        self.assertEqual(report["summary"]["tested_cases"], 2)
        self.assertFalse(report["summary"]["all_trading_unchanged"])
        for row in report["rows"]:
            child = self.p.read_run(self.p.state(self.task), row["run_id"])
            self.assertEqual(child["input"]["parameter_spec"], CYCLE)
            result = child["outcome"]["result"]
            self.assertEqual(row["observation"]["holding_days"], sum(x["quantity"] > 0 for x in result["daily"]))
            self.assertEqual(row["observation"]["trade_count"], len(result["fills"]))
        self.assertEqual(Platform(self.root).dispatch(self.task, "read_review", request_id="submit"), sent)

    def test_ignored_parameter_reports_unchanged_trading_without_claiming_robustness(self):
        run = self.run_candidate(source=HOLD)
        report = self.submit([run])["automatic_review"]["inspection"]["result"]["checks"]["parameters"]
        self.assertTrue(report["summary"]["all_trading_unchanged"])
        self.assertEqual(report["summary"]["identical_trading_cases"], 2)
        self.assertIn("参数未生效", report["summary"]["warning"])
        self.assertTrue(all(row["observation"]["holding_days_change"] == 0 for row in report["rows"]))

    def test_walk_forward_validates_whole_grid_before_runs_and_carries_spec(self):
        req = dict(request_id="bad-walk", experiment_id="E-020", source=fixture.STRATEGY,
                   params_grid=[{"cycle": 3}, {"cycle": 0}], start="2024-01-01", end="2024-03-29",
                   train_months=1, test_months=1, step_months=1, expanding=True, selection_metric="return",
                   seed=0, parameter_spec=CYCLE)
        bad = self.p.dispatch(self.task, "walk_forward", **req)
        self.assertEqual(bad["record"]["status"], "failed")
        self.assertEqual(self.p.state(self.task)["runs"], [])
        req.update(request_id="walk", params_grid=[{"cycle": 3}, {"cycle": 4}])
        good = self.p.dispatch(self.task, "walk_forward", **req)
        self.assertEqual(good["result"]["status"], "completed", good)
        state = self.p.state(self.task)
        self.assertEqual(len(state["runs"]), 3)
        for rec in state["runs"]:
            self.assertEqual(self.p.read_run(state, rec["run_id"])["input"]["parameter_spec"], CYCLE)

    def test_invalid_domain_rejected_before_backtest_and_analysis_cannot_set_spec(self):
        with self.assertRaises(LabError):
            self.run_candidate(params={"cycle": 0})
        with self.assertRaises(LabError):
            self.p.dispatch(self.task, "run_analysis", request_id="analysis", experiment_id="E-001",
                source="def analyze(d,p,o): return 1", parameter_spec=parameters.NO_PARAMETERS)
        self.assertEqual(self.p.state(self.task)["runs"], [])

    def test_legacy_result_preserved_and_new_declaration_cannot_relabel_it(self):
        old = self.run_candidate(declaration=None)
        state = self.p.state(self.task)
        directory = workspace.run_directory(self.root, state, old["record"])
        before = {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
        new = self.run_candidate(name="declared", experiment="E-002")
        self.assertEqual(new["input"]["parameter_spec"], CYCLE)
        self.assertNotIn("parameter_spec", self.p.dispatch(self.task, "read_run", run_id=old["record"]["run_id"])["input"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()})
        records.verify_run(directory, old["record"], root=self.root)

import copy
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from core import cli, data, fixtures
from core.common import LabError, atomic_json, digest, read_json
from core.gateway import ResearchGateway
from core.research import BASE_OPERATIONS, REVIEW_OPERATIONS, Platform
from core.review import HOLD
from core.review_plan import CHECKS
from test_stage3 import synthetic, STRATEGY


class StageThreeExtensionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="quant-stage3-extension-"))
        self.p = Platform(self.root)
        self.task = "A-0001"
        bundle = synthetic()
        self.cfg = {"scope": fixtures.scope(bundle), "data_version": data.save_version(self.root, bundle),
                    "rules": fixtures.rules(), "limits": {"seconds": 10, "memory_mb": 128, "output_bytes": 1048576},
                    "allowed_operations": sorted(BASE_OPERATIONS), "purpose": "旧目标开放入口工程检查"}
        self.p.create_task(self.task, self.cfg)
        # Model a pre-partition, pre-unlimited task without changing old results.
        state = self.p.state(self.task)
        state["config"].pop("partition")
        state["config"]["budget"] = {"analyses": 1, "backtests": 1, "checks": 1, "total_seconds": 1}
        state["config_hash"] = digest(state["config"])
        atomic_json(self.p.path(self.task), state)

    def tearDown(self):
        shutil.rmtree(self.root)

    def enable(self):
        return self.p.enable_stage3(self.task, "用户明确授权开放滚动检验和送审")

    def test_additive_grant_preserves_legacy_inputs_idempotency_and_run_queries(self):
        r = self.p.dispatch(self.task, "run_backtest", request_id="original", experiment_id="E-001", source=HOLD)
        before = copy.deepcopy(self.p.state(self.task))
        run_dir = self.root / "research" / self.task / "E-001/platform" / r["record"]["run_id"]
        files = {str(p.relative_to(run_dir)): p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}
        summary = self.enable()
        after = self.p.state(self.task)
        self.assertEqual({k: v for k, v in after.items() if k != "stage3_extension_sha256"}, before)
        self.assertEqual(set(summary["config"]["allowed_operations"]), BASE_OPERATIONS | REVIEW_OPERATIONS)
        self.assertNotIn("partition", summary["config"])
        self.assertFalse(summary["config"]["review_policy"]["freeze_authorized"])
        self.assertEqual(summary["config"]["review_policy"]["conditions"], [])
        self.assertEqual(self.p.dispatch(self.task, "run_backtest", request_id="original", experiment_id="E-001", source=HOLD), r)
        for name, content in files.items():
            self.assertEqual((run_dir / name).read_bytes(), content)
        saved = self.p.path(self.task).read_bytes()
        self.p = Platform(self.root)
        self.assertEqual(self.enable(), summary)
        self.assertEqual(self.p.path(self.task).read_bytes(), saved)
        self.assertEqual(self.p.dispatch(self.task, "read_review")["workflows"], {})

    def test_existing_policy_partition_and_holdout_use_are_preserved(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["statistics"] = {"pbo_partitions": 2, "pbo_metric": "return"}
        cfg["review_policy"] = {"freeze_authorized": True, "conditions": [{"metric": "cost_excess", "op": ">=", "value": .1}],
                                "cost_stress": {"commission_multiplier": 3, "slippage_add": .002}}
        self.p.create_task("A-0002", cfg)
        state = self.p.state("A-0002")
        state["holdout_use"] = [{"engineering_marker": "already seen"}]
        atomic_json(self.p.path("A-0002"), state)
        result = self.p.enable_stage3("A-0002", "open existing policy")
        for key in ("review_policy", "partition", "statistics", "scope", "data_version", "rules", "limits"):
            self.assertEqual(result["config"][key], state["config"][key])
        self.assertEqual(self.p.state("A-0002")["holdout_use"], state["holdout_use"])

    def test_public_submission_runs_all_checks_and_walk_forward_without_freezing(self):
        self.enable()
        r = self.p.dispatch(self.task, "run_backtest", request_id="candidate", experiment_id="E-001", source=HOLD)
        req = {"request_id": "submission", "candidates": [{"run_id": r["record"]["run_id"], "reason": "工程候选"}],
               "history": {"complete": True, "analysis": [], "external": []}}
        sent = self.p.dispatch(self.task, "submit_review", **req)
        auto = sent["automatic_review"]
        self.assertEqual(auto["status"], "deferred", auto)
        self.assertEqual(set(auto["inspection"]["result"]["checks"]), set(CHECKS))
        self.assertIn("未事先配置采用条件", auto["inspection"]["result"]["blockers"])
        self.assertFalse(self.p.state(self.task).get("releases"))
        reference = self.p.state(self.task)["stage3_extension_sha256"]
        self.assertEqual(sent["record"]["stage3_extension_sha256"], reference)
        self.assertEqual(auto["inspection"]["record"]["stage3_extension_sha256"], reference)
        self.assertEqual(Platform(self.root).dispatch(self.task, "submit_review", **req), sent)
        self.assertEqual(self.p.dispatch(self.task, "read_review", request_id="submission"), sent)
        returned = self.p.dispatch(self.task, "return_review", request_id="return", review_id="submission",
            action="defer", reason="缺少采用条件，保留检测材料", use_opened_period=False)
        self.assertEqual(returned["result"]["status"], "returned")
        out = self.p.dispatch(self.task, "walk_forward", request_id="walk", experiment_id="E-020", source=STRATEGY,
            params_grid=[{"cycle": 3}, {"cycle": 4}], start="2024-01-01", end="2024-03-29",
            train_months=1, test_months=1, step_months=1, expanding=True, selection_metric="return", seed=0)
        self.assertEqual(out["result"]["status"], "completed", out)
        self.assertEqual(out["record"]["stage3_extension_sha256"], reference)

    def test_extension_tampering_and_foreign_base_are_rejected(self):
        self.enable()
        state = self.p.state(self.task)
        path = self.root / "research" / self.task / "platform/stage3.json"
        original = read_json(path)
        bad = copy.deepcopy(original); bad["reason"] = "tampered"
        atomic_json(path, bad)
        with self.assertRaisesRegex(LabError, "扩展被修改"):
            self.p.state(self.task)
        for key, value in (("task_id", "A-9999"), ("base_config_hash", "0"*64),
                           ("allowed_operations", ["freeze_release"]),
                           ("review_policy", {**original["review_policy"], "freeze_authorized": True})):
            bad = copy.deepcopy(original); bad[key] = value
            atomic_json(path, bad)
            atomic_json(self.p.path(self.task), {**state, "stage3_extension_sha256": digest(bad)})
            with self.subTest(field=key), self.assertRaises(LabError):
                self.p.state(self.task)
        atomic_json(self.p.path(self.task), state)
        path.unlink()
        with self.assertRaises((LabError, FileNotFoundError)):
            self.p.state(self.task)

    def test_crash_between_extension_and_task_reference_resumes_same_grant(self):
        before = self.p.path(self.task).read_bytes()
        with patch("core.research.atomic_json", side_effect=OSError("engineered state write failure")):
            with self.assertRaises(OSError):
                self.enable()
        self.assertEqual(self.p.path(self.task).read_bytes(), before)
        path = self.root / "research" / self.task / "platform/stage3.json"
        saved = path.read_bytes()
        self.assertNotIn("submit_review", self.p.summary(self.p.state(self.task))["config"]["allowed_operations"])
        self.enable()
        self.assertEqual(path.read_bytes(), saved)
        self.assertIn("submit_review", self.p.summary(self.p.state(self.task))["config"]["allowed_operations"])

    def test_researcher_cannot_grant_permissions_and_menu_matches_actual_access(self):
        gateway = ResearchGateway(self.root, self.task)
        self.assertNotIn("submit_review", gateway.session()["tools"])
        with self.assertRaisesRegex(LabError, "未允许"):
            gateway.call({"operation": "enable_stage3", "arguments": {"reason": "self-grant"}})
        with self.assertRaises(LabError):
            gateway.call({"operation": "write_file", "arguments": {"path": f"research/{self.task}/platform/stage3.json", "content": "{}"}})
        self.enable()
        self.assertTrue(REVIEW_OPERATIONS <= set(gateway.session()["tools"]))
        self.assertFalse({"enable_stage3", "inspect_review", "freeze_release"} & set(gateway.session()["tools"]))

    def test_developer_cli_enables_existing_goal(self):
        output = io.StringIO()
        with patch.object(cli, "ROOT", self.root), patch("sys.argv", ["main.py", "developer", "enable-stage3", self.task, "--reason", "user authorization"]), redirect_stdout(output):
            cli.main()
        result = json.loads(output.getvalue())
        self.assertIn("submit_review", result["config"]["allowed_operations"])
        self.assertEqual(result["stage3_extension"]["reason"], "user authorization")

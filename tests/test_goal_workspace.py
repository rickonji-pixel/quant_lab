import contextlib
import copy
import io
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import cli, fixtures, workspace
from core.common import LabError, atomic_json, read_json
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]
HOLD = 'def decide(h,s,p):\n return {"target":1,"reason":"hold"}\n'
ANALYSIS = 'def analyze(d,p,o):\n open(o+"/table.csv","w").write("value\\n1\\n")\n return {"rows":len(d)}\n'


class GoalWorkspaceTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "tests/tmp").mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=ROOT / "tests/tmp"))
        self.p = Platform(self.root)
        self.cfg = {"scope": fixtures.scope(), "data_version": save_version(self.root, fixtures.bundle()),
                    "rules": fixtures.rules(), "budget": {"analyses": 3, "backtests": 2, "checks": 5, "total_seconds": 100},
                    "limits": {"seconds": 5, "memory_mb": 128, "output_bytes": 262144},
                    "allowed_operations": sorted(OPERATIONS), "purpose": "目标与实验目录工程验证"}
        self.p.create_task("A-0001", self.cfg)
        self.g = ResearchGateway(self.root, "A-0001")

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, relative, content):
        return self.g.call({"operation": "write_file", "arguments": {"path": relative, "content": content}})

    def run_code(self, request_id="one", experiment="E-001", source=HOLD, operation="run_backtest", **extra):
        return self.p.dispatch("A-0001", operation, request_id=request_id, experiment_id=experiment, source=source, **extra)

    def directory(self, run):
        return workspace.run_directory(self.root, self.p.state("A-0001"), run["record"])

    def test_goal_and_experiment_files_share_one_tree_and_session_lists_experiments(self):
        self.assertEqual(self.p.path("A-0001"), self.root / "research/A-0001/platform/task.json")
        self.assertFalse((self.root / "tasks/A-0001.json").exists())
        self.assertIn(self.cfg["purpose"], (self.root / "research/A-0001/README.md").read_text())
        for path in ("research/A-0001/notes.md", "research/A-0001/E-001/analysis.py", "research/A-0001/E-001/说明.md", "research/A-0001/E-002/helpers/feature.py"):
            self.write(path, "marker")
            self.assertEqual(self.g.call({"operation": "read_file", "arguments": {"path": path}})["content"], "marker")
        session = self.g.session()
        self.assertEqual([e["experiment_id"] for e in session["task"]["workspace"]["experiments"]], ["E-001", "E-002"])
        self.assertEqual(session["task"]["workspace"]["goal"], "research/A-0001")

    def test_workspace_rejects_cross_goal_platform_escape_and_legacy_paths(self):
        for path in ("research/A-0002/E-001/strategy.py", "research/A-0001/platform/task.json", "research/A-0001/E-001/platform/outcome.json",
                     "research/A-0001/E-001/platform/run-x/source.py", "research/A-0001/E-001/../notes.md", "research/A-0001/E-001/.hidden.py",
                     "research/A-0001/E-001/sub/../../notes.md", "research/A-0001/E-001//strategy.py", "strategies/new.py", "/tmp/file.py"):
            with self.subTest(path=path), self.assertRaises(LabError):
                self.write(path, "bad")
        self.assertEqual(self.p.dispatch("A-0001", "read_run")["runs"], [])

    def test_symlink_in_goal_experiment_file_and_platform_path_is_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        experiment = self.root / "research/A-0001/E-001"
        experiment.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(LabError):
            self.write("research/A-0001/E-001/strategy.py", HOLD)
        experiment.unlink()
        experiment.mkdir()
        (experiment / "strategy.py").symlink_to(outside / "missing.py")
        with self.assertRaises(LabError):
            self.write("research/A-0001/E-001/strategy.py", HOLD)
        goal = self.root / "research/A-0002"
        goal.mkdir()
        (goal / "platform").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(LabError):
            self.p.create_task("A-0002", self.cfg)
        self.assertFalse((outside / "task.json").exists())

    def test_analysis_backtest_artifacts_and_snapshots_saved_below_experiment(self):
        a = self.run_code("analysis", source=ANALYSIS, operation="run_analysis")
        b = self.run_code("backtest")
        for run in (a, b):
            self.assertEqual(run["record"]["status"], "completed", run["outcome"])
            self.assertEqual(run["input"]["record_version"], 6)
            self.assertEqual(run["record"]["experiment_id"], "E-001")
            self.assertEqual(run["input"]["experiment_id"], "E-001")
            directory = self.directory(run)
            self.assertEqual(directory.parent, self.root / "research/A-0001/E-001/platform")
            for file in ("source.py", "input.json", "data.json", "outcome.json"):
                self.assertTrue((directory / file).is_file(), file)
        self.assertFalse((self.directory(a) / "platform").exists())
        self.assertNotIn("sources", a["input"]["platform"])
        self.assertEqual((self.root / "research/A-0001/E-001/analysis.py").read_text(), ANALYSIS)
        self.assertEqual((self.root / "research/A-0001/E-001/strategy.py").read_text(), HOLD)
        self.assertTrue((self.directory(a) / "research_artifacts/table.csv").is_file())
        self.assertFalse(list((self.root / "runs").glob("run-*")))
        self.assertEqual(self.g.session()["task"]["workspace"]["experiments"][0]["run_ids"], [a["record"]["run_id"], b["record"]["run_id"]])

    def test_experiment_identity_is_required_and_source_path_must_match(self):
        for extra in ({}, {"experiment_id": "E-1"}, {"experiment_id": "E-001", "source_path": "research/A-0001/E-002/strategy.py"},
                      {"experiment_id": "E-001", "source_path": "research/A-0002/E-001/strategy.py"}, {"experiment_id": "E-001", "source_path": "research/A-0001/README.md"}):
            with self.subTest(extra=extra), self.assertRaises(LabError):
                self.p.dispatch("A-0001", "run_backtest", request_id="invalid", source=HOLD, **extra)
        self.assertEqual(self.p.dispatch("A-0001", "read_run")["used"]["checks"], 0)
        self.assertFalse((self.root / "research/A-0001/E-001").exists())
        self.assertEqual(len(list((self.root / "research/A-0001/platform/rejections").glob("*.json"))), 5)

    def test_duplicate_requests_conflict_between_experiments_and_budget_is_goal_wide(self):
        a = self.run_code()
        self.assertEqual(self.run_code(), a)
        with self.assertRaisesRegex(LabError, "内容冲突"):
            self.run_code(experiment="E-002")
        b = self.run_code("two", experiment="E-002")
        self.assertEqual(a["outcome"]["result"], b["outcome"]["result"])
        self.assertEqual(self.p.dispatch("A-0001", "read_run")["used"]["checks"], 2)
        compared = self.p.dispatch("A-0001", "compare_runs", run_ids=[a["record"]["run_id"], b["record"]["run_id"]])
        self.assertTrue(compared["comparable"])
        cfg = copy.deepcopy(self.cfg)
        cfg["budget"]["checks"] = 1
        self.p.create_task("A-0002", cfg)
        for request_id, experiment in (("one", "E-001"), ("two", "E-002")):
            if request_id == "one":
                self.p.dispatch("A-0002", "run_backtest", request_id=request_id, experiment_id=experiment, source=HOLD)
            else:
                with self.assertRaisesRegex(LabError, "额度已用完"):
                    self.p.dispatch("A-0002", "run_backtest", request_id=request_id, experiment_id=experiment, source=HOLD)
        self.assertFalse((self.root / "research/A-0002/E-002").exists())

    def test_working_file_mismatch_refused_and_later_edits_do_not_change_snapshot(self):
        path = "research/A-0001/E-001/strategy.py"
        self.write(path, "x=1")
        with self.assertRaisesRegex(LabError, "源码文件与提交内容不同"):
            self.run_code()
        self.write(path, HOLD)
        run = self.run_code()
        self.write(path, 'raise ValueError("later edit")')
        cached = self.run_code()
        self.assertEqual(cached, run)
        self.assertEqual((self.directory(run) / "source.py").read_text(), HOLD)
        self.assertEqual(self.p.dispatch("A-0001", "read_run")["used"]["checks"], 1)

    def test_failure_and_fix_keep_both_attempts_in_same_experiment(self):
        wrong = HOLD.replace('"target":1', '"target":True')
        a = self.run_code(source=wrong)
        self.assertEqual(a["record"]["status"], "failed")
        self.assertEqual(self.run_code(source=wrong), a)
        self.write("research/A-0001/E-001/strategy.py", HOLD)
        b = self.run_code("fix", retry_of=a["record"]["run_id"])
        self.assertEqual(b["record"]["status"], "completed")
        self.assertTrue(self.directory(a).is_dir())
        self.assertTrue(self.directory(b).is_dir())
        self.assertEqual(self.p.dispatch("A-0001", "read_run")["used"]["checks"], 2)

    def test_running_query_and_recovery_use_goal_local_state(self):
        source = "import time\ntime.sleep(1.2)\n"+ANALYSIS
        result = []
        t = threading.Thread(target=lambda: result.append(self.run_code("slow", source=source, operation="run_analysis")))
        t.start()
        try:
            deadline = time.monotonic()+3
            while time.monotonic() < deadline:
                state = self.p.state("A-0001")
                if state["runs"]:
                    break
                time.sleep(.01)
            run_id = state["runs"][0]["run_id"]
            status = Platform(self.root).dispatch("A-0001", "read_run", run_id=run_id)
            self.assertEqual(status["record"]["status"], "running")
            self.assertNotIn("result", status["outcome"])
            cached = self.run_code("slow", source=source, operation="run_analysis")
            self.assertEqual(cached["record"]["run_id"], run_id)
            self.assertEqual(self.p.dispatch("A-0001", "read_run")["used"]["analyses"], 1)
        finally:
            t.join(timeout=7)
        self.assertEqual(result[0]["record"]["status"], "completed")
        state = self.p.state("A-0001")
        state["runs"][0]["status"] = "running"
        state["runs"][0].pop("charged_seconds")
        atomic_json(self.p.path("A-0001"), state)
        restored = Platform(self.root).dispatch("A-0001", "read_run")
        self.assertEqual(restored["runs"][0]["status"], "interrupted")
        self.assertEqual(restored["used"]["analyses"], 1)
        self.assertEqual(restored["used"]["seconds"], 5)

    def test_run_materials_cannot_be_relabelled_as_another_experiment(self):
        run = self.run_code()
        state = self.p.state("A-0001")
        state["runs"][0]["experiment_id"] = "E-002"
        wrong_path = workspace.run_directory(self.root, state, state["runs"][0])
        wrong_path.parent.mkdir(parents=True)
        shutil.copytree(self.directory(run), wrong_path)
        atomic_json(self.p.path("A-0001"), state)
        with self.assertRaisesRegex(LabError, "实验编号与运行材料不符"):
            self.p.dispatch("A-0001", "read_run", run_id=run["record"]["run_id"])

    def test_cli_infers_experiment_and_submits_actual_source_path(self):
        path = "research/A-0001/E-003/custom_strategy.py"
        self.write(path, HOLD)
        out = io.StringIO()
        with patch.object(cli, "ROOT", self.root), patch.object(sys, "argv", ["main.py", "run_backtest", "A-0001", "--source", path, "--request-id", "cli"]), contextlib.redirect_stdout(out):
            cli.main()
        result = json.loads(out.getvalue())
        self.assertEqual(result["record"]["status"], "completed", result["outcome"])
        self.assertEqual(result["input"]["source_path"], path)
        self.assertEqual(result["input"]["experiment_id"], "E-003")

    def test_invalid_goal_number_and_recreating_goal_are_rejected(self):
        for task in ("A-1", "A-name", "A-0000000000000"):
            with self.subTest(task=task), self.assertRaises(LabError):
                self.p.create_task(task, self.cfg)
        with self.assertRaisesRegex(LabError, "不能覆盖或清零"):
            self.p.create_task("A-0001", self.cfg)
        self.p.create_task("A-0002", self.cfg)
        run = self.run_code()
        with self.assertRaisesRegex(LabError, "不属于当前任务"):
            self.p.dispatch("A-0002", "read_run", run_id=run["record"]["run_id"])


    def test_case_variants_cannot_overwrite_platform_records(self):
        platform = self.root / "research/A-0001/E-001/platform"
        platform.mkdir(parents=True)
        probe = platform / "probe.json"
        probe.write_text("original")
        for name in ("platform", "Platform", "PLATFORM", "pLaTfOrM"):
            with self.subTest(name=name), self.assertRaisesRegex(LabError, "平台生成目录"):
                self.write("research/A-0001/E-001/"+name+"/probe.json", "changed")
            self.assertEqual(probe.read_text(), "original")

    def test_copied_task_state_cannot_switch_goal_identity(self):
        self.p.create_task("A-0002", self.cfg)
        before = self.p.path("A-0001").read_bytes()
        atomic_json(self.p.path("A-0002"), self.p.state("A-0001"))
        with self.assertRaisesRegex(LabError, "任务编号与读取位置不一致"):
            self.p.dispatch("A-0002", "read_run")
        with self.assertRaisesRegex(LabError, "任务编号与读取位置不一致"):
            ResearchGateway(self.root, "A-0002").call({"operation": "write_file", "arguments": {"path": "research/A-0002/E-001/strategy.py", "content": HOLD}})
        self.assertEqual(self.p.path("A-0001").read_bytes(), before)
        self.assertFalse((self.root / "research/A-0002/E-001").exists())


if __name__ == "__main__":
    unittest.main()

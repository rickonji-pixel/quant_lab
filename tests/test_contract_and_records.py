import copy
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import backtest, fixtures, report
from core.common import LabError, atomic_json, digest, read_json
from core.data import save_version
from core.gateway import ResearchGateway
from core.records import platform_version
from core.research import OPERATIONS, Platform
from core.strategy import load_strategy

ROOT = Path(__file__).resolve().parents[1]
HOLD = 'def decide(history, holding, params):\n return {"target":1,"reason":"持有"}\n'


class ContractAndRecordsTests(unittest.TestCase):
    def setUp(self):
        base = ROOT / "tests" / "tmp"
        base.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.platform = Platform(self.root)
        config = {"scope": fixtures.scope(), "data_version": save_version(self.root, fixtures.bundle()),
                  "rules": fixtures.rules(), "budget": {"checks": 16, "backtests": 3, "analyses": 3, "total_seconds": 100},
                  "limits": {"seconds": 5, "memory_mb": 128, "output_bytes": 262144},
                  "allowed_operations": sorted(OPERATIONS), "purpose": "新版设计接口和记录故障验证"}
        self.platform.create_task("contract", config)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_code(self, request_id="one", source=HOLD, **kwargs):
        return self.platform.dispatch("contract", "run_backtest", request_id=request_id, source=source, **kwargs)

    def read(self, run):
        return self.platform.dispatch("contract", "read_run", run_id=run["record"]["run_id"])

    def compare(self, *runs):
        return self.platform.dispatch("contract", "compare_runs", run_ids=[r["record"]["run_id"] for r in runs])

    def test_invalid_strategy_contract_is_retained_as_failure(self):
        sources = [
            ("missing", "x = 1", "普通函数 decide"),
            ("arity", "def decide(history, holding): return {}", "三个位置参数"),
            ("async", "async def decide(h,s,p): return {}", "同步普通函数"),
            ("extra", HOLD.replace('"target":1', '"return":999,"target":1'), "只返回"),
            ("bool", HOLD.replace('"target":1', '"target":True'), "整数"),
            ("two", HOLD.replace('"target":1', '"target":2'), "整数"),
            ("empty", HOLD.replace('"持有"', '"   "'), "非空"),
            ("no_reason", HOLD.replace(',"reason":"持有"', ''), "只返回"),
        ]
        for request_id, source, message in sources:
            with self.subTest(request_id=request_id):
                result = self.run_code(request_id, source)
                self.assertEqual(result["record"]["status"], "failed")
                self.assertIn(message, result["outcome"]["error"])
                self.assertEqual(self.read(result)["record"]["status"], "failed")
        state = self.platform.dispatch("contract", "read_run")
        self.assertEqual(state["used"]["checks"], len(sources))
        good = self.run_code("good")
        with self.assertRaises(LabError):
            self.compare(result, good)

    def test_loader_rejects_callable_objects_defaults_and_generators(self):
        for source in (
            "class C:\n def __call__(self,h,s,p): return {}\ndecide=C()",
            "def decide(h,s,p=None): return {}",
            "def decide(*args): return {}",
            "def decide(h,s,p): yield {}",
        ):
            with self.subTest(source=source), self.assertRaises(LabError):
                load_strategy(source)

    def test_module_loaded_once_random_sequence_advances_and_reproduces(self):
        source = '''import random
counter = 0
def decide(h,s,p):
 global counter
 counter += 1
 return {"target": 1, "reason": str(counter)+":"+str(random.random())}
'''
        a = self.run_code(source=source, seed=34)
        b = self.run_code("replay", source, seed=34)
        self.assertEqual(a["outcome"]["result"], b["outcome"]["result"])
        reasons = [r["reason"] for r in a["outcome"]["result"]["decisions"]]
        self.assertEqual(len(set(reasons)), len(reasons))
        self.assertEqual([int(r.split(":")[0]) for r in reasons], list(range(1, len(reasons)+1)))
        rng = random.Random(34)
        self.assertEqual([float(r.split(":")[1]) for r in reasons], [rng.random() for _ in reasons])

    def test_failed_script_preserves_log_output(self):
        result = self.run_code(source='print("before_failure_marker")\nraise ValueError("bad script")')
        self.assertEqual(result["record"]["status"], "failed")
        self.assertIn("before_failure_marker", "\n".join(result["outcome"]["logs"]))

    def test_result_write_error_is_not_success(self):
        version = platform_version()
        version["sources"]["core/records.py"] = version["sources"]["core/records.py"].replace(
            "def save_outcome(directory, snapshot, bundle, outcome):",
            'def save_outcome(directory, snapshot, bundle, outcome):\n    raise OSError("injected result disk failure")')
        version["sha256"] = digest(version["sources"])
        with patch("core.research.platform_version", return_value=version):
            result = self.run_code()
        self.assertEqual(result["record"]["status"], "failed")
        self.assertIn("injected result disk failure", result["outcome"]["error"])
        self.assertEqual(self.read(result)["record"]["status"], "failed")

    def test_final_task_commit_failure_stays_interrupted_and_cannot_compare(self):
        failed_once = False

        def fail_completed(path, value):
            nonlocal failed_once
            if not failed_once and any(r["status"] == "completed" for r in value.get("runs", [])):
                failed_once = True
                raise OSError("injected task commit failure")
            atomic_json(path, value)

        with patch("core.research.atomic_json", side_effect=fail_completed):
            with self.assertRaisesRegex(LabError, "task commit failure"):
                self.run_code()
        state = self.platform.dispatch("contract", "read_run")
        self.assertEqual(state["runs"][0]["status"], "interrupted")
        self.assertEqual(state["used"]["checks"], 1)
        incomplete = self.run_code()  # identical request returns the interrupted attempt
        self.assertEqual(incomplete["outcome"]["status"], "interrupted")
        self.assertNotIn("result", incomplete["outcome"])
        good = self.run_code("retry", retry_of=incomplete["record"]["run_id"])
        with self.assertRaises(LabError):
            self.compare(incomplete, good)

    def test_missing_materials_or_outcome_hash_rejected(self):
        for index, name in enumerate(("outcome.json", "platform/core/account.py")):
            run = self.run_code("missing"+str(index))
            if name.startswith("platform/"):
                path = self.root / "artifacts/platform" / run["input"]["platform"]["sha256"] / name.removeprefix("platform/")
            else:
                path = self.root / "runs" / run["record"]["run_id"] / name
            saved = path.read_bytes()
            path.unlink()
            try:
                with self.subTest(name=name), self.assertRaises(LabError):
                    self.read(run)
            finally:
                path.write_bytes(saved)
        run = self.run_code("no_hash")
        path = self.platform.path("contract")
        state = read_json(path)
        state["runs"][-1].pop("outcome_sha256")
        atomic_json(path, state)
        with self.assertRaisesRegex(LabError, "结果指纹"):
            self.read(run)

    def test_platform_source_tampering_is_detected(self):
        run = self.run_code()
        path = self.root / "artifacts/platform" / run["input"]["platform"]["sha256"] / "core/account.py"
        path.write_text(path.read_text()+"\n# edited saved file\n")
        with self.assertRaisesRegex(LabError, "平台代码副本"):
            self.read(run)

    def test_incomplete_result_rejected_even_if_checksum_matches(self):
        run = self.run_code()
        path = self.root / "runs" / run["record"]["run_id"] / "outcome.json"
        outcome = read_json(path)
        outcome["result"].pop("ledger")
        atomic_json(path, outcome)
        state = read_json(self.platform.path("contract"))
        state["runs"][0]["outcome_sha256"] = digest(outcome)
        atomic_json(self.platform.path("contract"), state)
        with self.assertRaisesRegex(LabError, "ledger"):
            self.read(run)

    def test_saved_account_facts_and_metrics_are_reconciled(self):
        bundle, scope, rules = fixtures.bundle(), fixtures.scope(), fixtures.rules()
        result = backtest.run(bundle, scope, rules, lambda h,s,p: {"target": 1, "reason": "test"}, {})
        backtest.validate_result(result, bundle, scope, rules)
        for key in ("cash", "receivable", "equity"):
            changed = copy.deepcopy(result)
            changed["daily"][1][key] = "999999"
            with self.subTest(key=key), self.assertRaises(LabError):
                backtest.validate_result(changed, bundle, scope, rules)
        changed = copy.deepcopy(result)
        changed["metrics"]["return"] = "100"
        with self.assertRaisesRegex(LabError, "统计"):
            backtest.validate_result(changed, bundle, scope, rules)

    def test_read_compare_are_read_only_and_session_includes_instructions(self):
        a, b = self.run_code(), self.run_code("two")
        before = read_json(self.platform.path("contract"))
        self.read(a)
        self.compare(a, b)
        session = ResearchGateway(self.root, "contract").session()
        self.assertIn("decide", session["instructions"])
        self.assertEqual(read_json(self.platform.path("contract")), before)

    def test_comparison_reports_capital_period_and_runtime_differences(self):
        a = self.run_code()
        for key in ("rules", "scope", "platform"):
            b = copy.deepcopy(a)
            if key == "rules":
                b["input"][key]["initial_cash"] = "20000"
            elif key == "scope":
                b["input"][key]["start"] = "2024-01-03"
            else:
                b["input"][key]["python"] = "different-runtime"
            result = report.compare([a, b])
            self.assertFalse(result["comparable"])
            self.assertIn("platform_version" if key == "platform" else key, result["differences"])
            self.assertNotIn("net_profit_difference_from_first", result["rows"][1])


if __name__ == "__main__":
    unittest.main()

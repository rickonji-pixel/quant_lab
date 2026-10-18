import copy
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core import fixtures
from core.common import LabError, atomic_json, read_json
from core.data import save_version
from core.records import platform_version
from core.research import Platform, OPERATIONS
from core.sandbox import Worker

ROOT = Path(__file__).resolve().parents[1]
HOLD = 'def decide(h,s,p):\n return {"target":1,"reason":"hold"}\n'


class SimplificationTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "tests/tmp").mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=ROOT / "tests/tmp"))
        self.p = Platform(self.root)
        self.cfg = {"scope": fixtures.scope(), "rules": fixtures.rules(), "data_version": save_version(self.root, fixtures.bundle()),
                    "budget": {"checks": 8, "backtests": 3, "analyses": 3, "total_seconds": 100},
                    "limits": {"seconds": 6, "memory_mb": 128, "output_bytes": 262144},
                    "allowed_operations": sorted(OPERATIONS), "purpose": "简化运行方式的工程回归"}
        self.p.create_task("new", self.cfg)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_code(self, request_id="one", source=HOLD, operation="run_backtest"):
        return self.p.dispatch("new", operation, request_id=request_id, source=source)

    def test_default_process_does_not_use_os_sandbox(self):
        marker = self.root / "outside-worker.txt"
        marker.write_text("ordinary host access")
        with patch("core.sandbox.profile", side_effect=AssertionError("must not request sandbox")):
            with Worker(f'def analyze(d,p,o): return open({str(marker)!r}).read()', "analysis", self.cfg["limits"], self.root) as w:
                self.assertEqual(w.exchange({"data": [], "params": {}}), "ordinary host access")
            with Worker(HOLD, "strategy", self.cfg["limits"], self.root) as w:
                self.assertEqual(w.decide([], {}, {})["target"], 1)
        run = self.run_code()
        self.assertEqual(run["record"]["status"], "completed", run["outcome"])
        self.assertEqual(run["input"]["execution_mode"], "process")

    def test_explicit_unavailable_sandbox_fails_without_fallback(self):
        with patch("core.sandbox.sys.platform", "linux"), patch("core.sandbox.subprocess.Popen") as start:
            with self.assertRaisesRegex(LabError, "不自动降级"):
                Worker(HOLD, "strategy", self.cfg["limits"], self.root, execution_mode="seatbelt")
            start.assert_not_called()
        self.assertFalse(list(self.root.glob("worker-*")))
        # Also exercise the saved supervisor: requested mode must remain visible
        # on a failed run, never be relabelled as a successful process-mode run.
        version = platform_version()
        version["sources"]["core/sandbox.py"] = version["sources"]["core/sandbox.py"].replace(
            'require(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(),', 'require(False,')
        from core.common import digest
        version["sha256"] = digest(version["sources"])
        cfg = copy.deepcopy(self.cfg)
        cfg["execution_mode"] = "seatbelt"
        self.p.create_task("strict-unavailable", cfg)
        with patch("core.research.platform_version", return_value=version):
            run = self.p.dispatch("strict-unavailable", "run_backtest", request_id="no-fallback", source=HOLD)
        self.assertEqual(run["record"]["status"], "failed")
        self.assertEqual(run["input"]["execution_mode"], "seatbelt")
        self.assertIn("不自动降级", run["outcome"]["error"])

    def test_live_queries_and_duplicate_request_preserve_running_state_and_budget(self):
        a, b = self.run_code("a"), self.run_code("b")
        source = 'import time\ntime.sleep(2.5)\n'+HOLD
        results, errors = [], []

        def compute():
            try:
                results.append(self.run_code("slow", source))
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=compute)
        t.start()
        try:
            deadline = time.monotonic()+3
            while time.monotonic() < deadline:
                state = self.p.state("new")
                if len(state["runs"]) == 3:
                    break
                time.sleep(.01)
            self.assertEqual(len(state["runs"]), 3)
            rid = state["runs"][-1]["run_id"]
            # A partially written/uncommitted outcome must never leak to readers.
            (self.root / "runs" / rid / "outcome.json").write_text('{"status":"completed",')
            query = Platform(self.root)
            before = self.p.path("new").read_bytes()
            self.assertEqual(query.dispatch("new", "read_run")["runs"][-1]["status"], "running")
            pending = query.dispatch("new", "read_run", run_id=rid)
            self.assertEqual(pending["outcome"]["status"], "running")
            self.assertNotIn("result", pending["outcome"])
            self.assertEqual(query.dispatch("new", "inspect_data")["rows"], 6)
            self.assertTrue(query.dispatch("new", "compare_runs", run_ids=[a["record"]["run_id"], b["record"]["run_id"]])["comparable"])
            same = query.dispatch("new", "run_backtest", request_id="slow", source=source)
            self.assertEqual(same["record"]["run_id"], rid)
            self.assertEqual(same["record"]["status"], "running")
            with self.assertRaisesRegex(LabError, "内容冲突"):
                query.dispatch("new", "run_backtest", request_id="slow", source=source+"\n# changed")
            with self.assertRaisesRegex(LabError, "read_run"):
                query.dispatch("new", "run_backtest", request_id="new-work", source=HOLD)
            self.assertEqual(self.p.path("new").read_bytes(), before)
            self.assertEqual(query.dispatch("new", "read_run")["used"]["checks"], 3)
        finally:
            t.join(timeout=8)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results[0]["record"]["status"], "completed", results[0]["outcome"])
        final = self.p.dispatch("new", "read_run")
        self.assertEqual(final["used"]["checks"], 3)
        self.assertEqual(len(final["rejections"]), 2)

    def test_normal_and_timeout_runs_clean_up_ordinary_children(self):
        for mode in ("normal", "timeout"):
            marker = self.root / (mode+".pid")
            setup = f'''import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-S", "-c", "import time; time.sleep(30)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
open({str(marker)!r}, "w").write(str(child.pid))
'''
            if mode == "timeout":
                cfg = copy.deepcopy(self.cfg)
                cfg["limits"]["seconds"] = 1
                self.p.create_task("short", cfg)
                r = self.p.dispatch("short", "run_backtest", request_id="timeout", source=setup+"time.sleep(30)\n"+HOLD)
                self.assertEqual(r["record"]["status"], "failed")
                self.assertIn("超时", r["outcome"]["error"])
            else:
                r = self.run_code(mode, setup+HOLD)
                self.assertEqual(r["record"]["status"], "completed", r["outcome"])
            pid = int(marker.read_text())
            for _ in range(50):
                status = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
                if not status or status.startswith("Z"):
                    break
                time.sleep(.02)
            self.assertTrue(not status or status.startswith("Z"), (pid, status))

    def test_preflight_and_real_run_use_separate_strategy_state(self):
        from core.prepare_data import build_bundle, load_documents
        bundle = build_bundle("600036.SH", "2023-12-01", "2024-12-31", load_documents(ROOT / "tests/fixtures/tushare-600036/source"))
        cfg = copy.deepcopy(self.cfg)
        cfg["data_version"] = save_version(self.root, bundle)
        cfg["scope"] = {"symbol": "600036.SH", "frequency": "1d", "price_type": "hfq", "history_start": "2023-12-01", "start": "2024-01-01", "end": "2024-01-05"}
        self.p.create_task("real", cfg)
        source = '''import random
counter = 0
print("loaded_once")
def decide(h,s,p):
 global counter
 counter += 1
 return {"target":0,"reason":str(counter)+":"+str(random.random())}
'''
        runs = [self.p.dispatch("real", "run_backtest", request_id=n, source=source, seed=34) for n in ("one", "two")]
        self.assertEqual(runs[0]["outcome"]["result"], runs[1]["outcome"]["result"])
        result = runs[0]["outcome"]
        self.assertEqual(len(result["logs"]), 2)
        self.assertEqual([log.count("loaded_once") for log in result["logs"]], [1, 1])
        reasons = [d["reason"] for d in result["result"]["decisions"]]
        rng = random.Random(34)
        self.assertEqual(reasons, [str(i+1)+":"+str(rng.random()) for i in range(len(reasons))])


if __name__ == "__main__":
    unittest.main()

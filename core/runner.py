"""Trusted, bounded computation supervisor. The independent alarm survives caller loss."""
import os
import signal
import sys
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from core.common import atomic_json, digest, immutable_text, read_json, require
from core.sandbox import Worker
from core.daily_policy import DailyStrategy
from core import cpp_backtest
from core import data
from core import fixtures
from core.records import save_outcome


def compute(run_dir, deadline=None):
    run_dir = Path(run_dir)
    cfg = read_json(run_dir / "input.json")
    source = (run_dir / "source.py").read_text(encoding="utf-8")
    scratch = run_dir / "scratch"
    scratch.mkdir(exist_ok=True)
    limits = cfg["limits"]
    logs = []

    @contextmanager
    def logged_worker(mode):
        if mode == "strategy" and cfg["rules"]["model"] == "opening_window_v4":
            worker = DailyStrategy(source, limits, scratch, cfg["seed"], cfg["execution_mode"])
            try:
                yield worker
            finally:
                logs.append(worker.stderr.decode(errors="replace"))
            return
        with Worker(source, mode, limits, scratch, cfg["seed"], cfg["execution_mode"]) as worker:
            try:
                yield worker
            finally:
                logs.append(worker.stderr.decode(errors="replace"))

    def expire(*_):
        signal.setitimer(signal.ITIMER_REAL, 0)
        # Kill worker process groups before stopping the supervisor. This also
        # handles ordinary child processes in the default execution mode.
        try:
            atomic_json(run_dir / "outcome.json", {"status": "failed", "error": "整次计算超时，已终止计算进程组", "failure_kind": "timeout"})
        finally:
            # Disk failure must never prevent terminating the computation.
            try:
                for worker in list(Worker.active):
                    worker.stop()
            finally:
                os.killpg(os.getpgrp(), signal.SIGKILL)

    signal.signal(signal.SIGALRM, expire)
    signal.signal(signal.SIGTERM, expire)
    remaining = min(limits["seconds"], float(deadline)-time.time()) if deadline is not None else limits["seconds"]
    if remaining <= 0:
        expire()
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        bundle = read_json(run_dir / "data.json")
        data.validate(bundle)
        if cfg["operation"] == "run_analysis":
            with logged_worker("analysis") as w:
                value = w.exchange({"data": data.view(bundle, cfg["scope"]["history_start"], cfg["scope"]["end"]), "params": cfg["params"]})
                w.stop()  # seal files before collection, avoid symlink replacement races
                artifacts = w.artifacts()
                for name, content in artifacts.items():
                    immutable_text(run_dir / "research_artifacts" / name, content)
                result = {"label": "研究脚本产物，非平台账户结果；SVG 按不可信文本保存，不自动执行", "value": value, "artifacts": artifacts,
                          "artifact_sha256": {name:digest(content.encode()) for name,content in artifacts.items()}}
        else:
            # Platform fixture is mandatory before any real-data account run.
            if bundle["metadata"]["kind"] == "real":
                with logged_worker("strategy") as w:
                    check = cpp_backtest.run(fixtures.bundle(), fixtures.scope(), fixtures.rules(), w, cfg["params"], run_dir, int(limits["seconds"])+1)
                    require(check["daily"], "手工数据接口检查失败")
            with logged_worker("strategy") as w:
                result = cpp_backtest.run(bundle, cfg["scope"], cfg["rules"], w, cfg["params"], run_dir, int(limits["seconds"])+1)
                if isinstance(w, DailyStrategy) and w.month is not None:
                    result["monthly_preparations"] = w.preparations
                result["preflight"] = "platform_fixture_completed" if bundle["metadata"]["kind"] == "real" else "synthetic_account_check"
        save_outcome(run_dir, cfg, bundle, {"status": "completed", "result": result, "logs": logs})
    except BaseException:
        atomic_json(run_dir / "outcome.json", {"status": "failed", "error": traceback.format_exc(limit=10)[-16000:], "logs": logs})
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    compute(sys.argv[1])

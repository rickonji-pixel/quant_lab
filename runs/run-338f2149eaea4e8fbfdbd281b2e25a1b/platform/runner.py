"""Trusted, bounded computation supervisor. The independent alarm survives caller loss."""
import os
import signal
import sys
import time
import traceback
from pathlib import Path
from common import atomic_json, digest, immutable_text, read_json, require
from sandbox import Worker
import backtest
import data
import fixtures


def compute(run_dir, deadline=None):
    run_dir = Path(run_dir)
    cfg = read_json(run_dir / "input.json")
    source = (run_dir / "source.py").read_text(encoding="utf-8")
    scratch = run_dir / "scratch"
    scratch.mkdir(exist_ok=True)
    limits = cfg["limits"]
    logs = []

    def expire(*_):
        signal.setitimer(signal.ITIMER_REAL, 0)
        # Each worker is a session leader: it cannot setsid/setpgid its way out.
        # User code cannot fork/spawn. Explicitly kill all worker sessions first.
        atomic_json(run_dir / "outcome.json", {"status": "failed", "error": "整次计算超时，已终止计算进程组", "failure_kind": "timeout"})
        for worker in list(Worker.active):
            worker.stop()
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
            with Worker(source, "analysis", limits, scratch, cfg["seed"]) as w:
                value = w.exchange({"data": data.view(bundle, cfg["scope"]["history_start"], cfg["scope"]["end"]), "params": cfg["params"]})
                w.stop()  # seal files before collection, avoid symlink replacement races
                artifacts = w.artifacts()
                for name, content in artifacts.items():
                    immutable_text(run_dir / "research_artifacts" / name, content)
                logs.append(w.stderr.decode(errors="replace"))
                result = {"label": "研究脚本产物，非平台账户结果；SVG 按不可信文本保存，不自动执行", "value": value, "artifacts": artifacts,
                          "artifact_sha256": {name:digest(content.encode()) for name,content in artifacts.items()}}
        else:
            # Platform fixture is mandatory before any real-data account run.
            if bundle["metadata"]["kind"] == "real":
                with Worker(source, "strategy", limits, scratch, cfg["seed"]) as w:
                    check = backtest.run(fixtures.bundle(), fixtures.scope(), fixtures.rules(), w.decide, cfg["params"])
                    require(check["daily"], "手工数据接口检查失败")
                    logs.append(w.stderr.decode(errors="replace"))
            with Worker(source, "strategy", limits, scratch, cfg["seed"]) as w:
                result = backtest.run(bundle, cfg["scope"], cfg["rules"], w.decide, cfg["params"])
                logs.append(w.stderr.decode(errors="replace"))
                result["preflight"] = "platform_fixture_completed" if bundle["metadata"]["kind"] == "real" else "synthetic_account_check"
        atomic_json(run_dir / "outcome.json", {"status": "completed", "result": result, "logs": logs})
    except BaseException:
        atomic_json(run_dir / "outcome.json", {"status": "failed", "error": traceback.format_exc(limit=10)[-16000:], "logs": logs})
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    compute(sys.argv[1])

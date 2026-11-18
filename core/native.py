"""把实际运行的 C++ 程序绑定到实验。复算沿用首次绑定的可执行文件。"""
import ast
import os
from pathlib import Path
import re
import tempfile

from core.common import digest, require
from core import workspace


def trade_root():
    return Path(__file__).resolve().parents[2] / "quant_trade"


def installed_binary():
    return trade_root() / "build" / "backtest" / "cpp_backtest"


def include_native_sources(sources):
    # 快照自身已含这三份文件。宿主生成新版本时才读取相邻仓库。
    if "core/_cpp_engine.py" in sources:
        return
    binary = installed_binary()
    require(binary.is_file(), f"请先构建 C++ 回测程序 {binary}")
    sources["core/_cpp_engine.py"] = "SHA256 = " + repr(digest(binary.read_bytes())) + "\n"
    bridge = trade_root() / "backtest" / "tools"
    for name, filename in (("_trade_bridge", "run_python_strategy.py"), ("_trade_prepare", "prepare_data.py")):
        sources[f"core/{name}.py"] = (bridge / filename).read_text(encoding="utf-8")


def binary_hash(manifest):
    prefix = "SHA256 = "
    require(manifest.startswith(prefix), "C++ 程序指纹格式错误")
    value = ast.literal_eval(manifest[len(prefix):].strip())
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "C++ 程序指纹格式错误")
    return value


def bind_binary(root, manifest):
    sha = binary_hash(manifest)
    target = workspace.safe_path(root, "artifacts/engines/" + sha + "/cpp_backtest")
    if not target.exists():
        content = installed_binary().read_bytes()
        require(digest(content) == sha, "C++ 程序在绑定期间发生变化")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as pending:
            try:
                pending.write(content)
                pending.flush()
                os.fchmod(pending.fileno(), 0o555)
                os.fsync(pending.fileno())
                try:
                    os.link(pending.name, target)
                except FileExistsError:
                    pass
            finally:
                os.unlink(pending.name)
    require(digest(target.read_bytes()) == sha, "已绑定的 C++ 回测程序指纹不符")


def pinned_binary():
    from core._cpp_engine import SHA256
    artifacts = Path(__file__).resolve().parents[3]
    path = artifacts / "engines" / SHA256 / "cpp_backtest"
    require(path.is_file() and digest(path.read_bytes()) == SHA256, "实验绑定的 C++ 回测程序缺失或被改动")
    return path, SHA256

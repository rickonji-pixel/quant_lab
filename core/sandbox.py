"""Independent script processes; optional explicit macOS Seatbelt isolation."""
import json
import os
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from itertools import chain
from pathlib import Path
from core.common import LabError, dumps, require


def interpreter():
    # python.org's bin/python is a launcher using posix_spawn. Invoke the actual
    # interpreter so process-fork can stay denied from the very first instruction.
    app = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
    return str(app.resolve() if app.exists() else Path(sys.executable).resolve())


def training_packages():
    prefix = Path(sys.executable).parent.parent
    if (prefix / "pyvenv.cfg").is_file():
        return sysconfig.get_path("purelib", scheme="venv", vars={"base": str(prefix), "platbase": str(prefix)})
    return sysconfig.get_path("purelib")


def profile(work, packages=None):
    require(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "显式选择的 macOS 系统沙箱不可用；本次不执行，不自动降级为普通进程")
    work = Path(work).resolve()
    executable = interpreter()
    runtime = str(Path(sys.base_prefix).resolve())
    q = json.dumps
    return '\n'.join([
        '(version 1)', '(deny default)',
        f'(allow process-exec (literal {q(executable)}))',
        '(deny process-fork)', '(allow sysctl-read)',
        '(allow signal (target self))',
        '(allow file-read-metadata)',
        '(allow file-read* (literal "/") (subpath "/System/Library") (subpath "/usr/lib"))',
        f'(allow file-read* (subpath {q(runtime)}) (subpath {q(str(work))}))',
        *([f'(allow file-read* (subpath {q(os.path.realpath(packages))}))'] if packages else []),
        '(allow file-read* (literal "/dev/urandom") (literal "/dev/random") (literal "/dev/null"))',
        f'(allow file-write* (subpath {q(str(work / "artifacts"))}) (subpath {q(str(work / "tmp"))}) (literal "/dev/null"))',
        '(deny network*)',
    ])


class Worker:
    active = set()

    def __init__(self, source, mode, limits, scratch_parent, seed=0, execution_mode="process"):
        require(execution_mode in ("process", "seatbelt"), "执行方式只能是 process 或 seatbelt")
        require(os.name == "posix", "当前进程控制支持 macOS/Linux，不支持此系统")
        self.execution_mode = execution_mode
        self.limits = limits
        self.directory = Path(tempfile.mkdtemp(prefix="worker-", dir=scratch_parent)).resolve()
        self.seq = 0
        self.received = 0
        self.stderr = bytearray()
        self.buffer = bytearray()
        self.deadline = time.monotonic() + limits["seconds"]
        self.proc = None
        self.selector = selectors.DefaultSelector()
        (self.directory / "source.py").write_text(source, encoding="utf-8")
        shutil.copyfile(Path(__file__).with_name("worker.py"), self.directory / "worker.py")
        # The same contract code is used by the platform and the script process.
        helpers = self.directory / "core"
        helpers.mkdir()
        for name in ("__init__.py", "common.py", "strategy.py", "neural_model.py", "neural_walk.py", "torch_training.py"):
            shutil.copyfile(Path(__file__).with_name(name), helpers / name)
        (self.directory / "artifacts").mkdir()
        (self.directory / "tmp").mkdir()
        env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONHASHSEED": str(seed),
               "TMPDIR": str(self.directory / "tmp")}
        packages = None
        if mode in ("analysis", "prepare_month") or "prepare_month" in source:
            packages = training_packages()
            env["QUANT_LAB_TORCH_PACKAGES"] = packages
        try:
            command = [interpreter(),
                "-P", "-s", "-S", "-B", "-u", str(self.directory / "worker.py"), mode,
                str(limits["seconds"]), str(limits["memory_mb"]), str(limits["output_bytes"]), str(seed)
            ]
            if execution_mode == "seatbelt":
                self.policy = profile(self.directory, packages)
                (self.directory / "policy.sb").write_text(self.policy)
                command = ["/usr/bin/sandbox-exec", "-f", str(self.directory / "policy.sb"), *command]
            self.proc = subprocess.Popen(command,
                cwd=self.directory, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True, start_new_session=True)
            Worker.active.add(self)
            os.set_blocking(self.proc.stdin.fileno(), False)
            self.selector.register(self.proc.stdout, selectors.EVENT_READ, "out")
            self.selector.register(self.proc.stderr, selectors.EVENT_READ, "err")
        except BaseException:
            self.close()
            raise

    def check_resources(self):
        require(time.monotonic() < self.deadline, "研究代码执行超时")
        sample = subprocess.run(["/bin/ps", "-axo", "pgid=,rss="], capture_output=True, text=True, timeout=1)
        require(sample.returncode == 0, "无法检查研究进程内存占用")
        rss = sum(int(parts[1]) for line in sample.stdout.splitlines()
                  if len(parts := line.split()) == 2 and parts[0] == str(self.proc.pid))
        require(rss <= self.limits["memory_mb"] * 1024, "研究进程组超出内存上限")
        size, count = 0, 0
        for path in chain((self.directory / "artifacts").rglob("*"), (self.directory / "tmp").rglob("*")):
            try:
                s = path.lstat()
            except FileNotFoundError:
                continue  # a library may already have removed its temporary file
            require(stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode), "产物只能是普通文件和目录，不能是链接或设备")
            count += 1
            size += s.st_size
            require(count <= 128 and size + self.received <= self.limits["output_bytes"], "研究产物超过数量或总输出上限")

    def exchange(self, payload):
        self.seq += 1
        pending = memoryview((dumps({"seq": self.seq, **payload})+"\n").encode())
        self.selector.register(self.proc.stdin, selectors.EVENT_WRITE, "in")
        while True:
            self.check_resources()
            if b"\n" in self.buffer:
                require(not pending, "研究进程在输入完整传入前返回了结果")
                line, _, self.buffer = self.buffer.partition(b"\n")
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    raise LabError("研究代码返回无效 JSON") from None
                require(isinstance(value, dict) and value.get("seq") == self.seq, "研究代码响应序号错误")
                require(value.get("ok") is True, "研究代码失败：" + str(value.get("error", "未知错误")))
                return value["value"]
            ready = self.selector.select(.05)
            for key, _ in ready:
                if key.data == "in":
                    try:
                        sent = os.write(key.fileobj.fileno(), pending[:65536])
                        pending = pending[sent:]
                        if not pending:
                            self.selector.unregister(key.fileobj)
                    except BlockingIOError:
                        pass
                    except BrokenPipeError:
                        self.selector.unregister(key.fileobj)
                        pending = memoryview(b"")
                    continue
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    self.selector.unregister(key.fileobj)
                    continue
                self.received += len(chunk)
                require(self.received <= self.limits["output_bytes"], "研究日志/返回内容超过输出上限")
                if key.data == "out":
                    self.buffer.extend(chunk)
                else:
                    self.stderr.extend(chunk)
            if not self.selector.get_map() and b"\n" not in self.buffer:
                raise LabError("受限进程退出：" + self.stderr.decode(errors="replace")[-8000:])

    def decide(self, history, holding, params):
        return self.exchange({"history": history, "holding": holding, "params": params})

    def artifacts(self):
        self.check_resources()
        result = {}
        for p in sorted((self.directory / "artifacts").rglob("*")):
            if p.is_file():
                require(p.suffix in (".json", ".csv", ".txt", ".svg"), "仅收集 JSON/CSV/TXT/SVG 研究产物")
                result[str(p.relative_to(self.directory / "artifacts"))] = p.read_text(encoding="utf-8")
        return result

    def stop(self):
        if self.proc:
            # Also terminate ordinary children, including those left behind by
            # an already-exited script. Deliberate process-group escape is not
            # prevented in process mode and is outside this cooperative model.
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                if self.proc.poll() is None:
                    self.proc.kill()
            self.proc.wait()
        Worker.active.discard(self)

    def close(self):
        self.stop()
        if self.proc:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                stream.close()
        self.selector.close()
        shutil.rmtree(self.directory, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

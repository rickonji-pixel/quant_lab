"""Bound-task JSON-lines tool gateway. No shell, admin operation or arbitrary path."""
import re
from pathlib import Path
from core.common import LabError, dumps, require
from core.research import OPERATIONS, Platform


class ResearchGateway:
    def __init__(self, root, task):
        self.platform = Platform(root)
        self.task = task

    def session(self):
        return {"instructions": (Path(__file__).resolve().parents[1] / "RESEARCH.md").read_text(encoding="utf-8"),
                "tools": sorted(OPERATIONS | {"write_file", "read_file"}),
                "task": self.platform.dispatch(self.task,"read_run")}

    def workspace_path(self, value):
        require(isinstance(value,str) and re.fullmatch(r"(?:strategies|analyses|notes)/[A-Za-z0-9_-]{1,80}\.(?:py|md|txt|json)",value), "只能访问研究工作区的一层普通文件")
        path = self.platform.root / value
        require(not path.is_symlink() and not path.parent.is_symlink() and path.resolve().is_relative_to(self.platform.root), "禁止符号链接或目录逃逸")
        return path

    def call(self, request):
        require(isinstance(request,dict) and set(request) == {"operation","arguments"}, "请求只允许 operation 和 arguments；不接受 role、task、root")
        op, args = request["operation"], request["arguments"]
        require(isinstance(args,dict), "arguments 必须是对象")
        if op in ("write_file","read_file"):
            require(set(args) == ({"path","content"} if op == "write_file" else {"path"}), "文件操作字段错误")
            path = self.workspace_path(args["path"])
            if op == "write_file":
                require(isinstance(args["content"],str) and len(args["content"].encode()) <= 65536, "研究文件过大")
                path.write_text(args["content"], encoding="utf-8")
                return {"saved":args["path"],"label":"研究工作文件；不能覆盖机器结果"}
            require(path.stat().st_size <= 65536,"研究文件过大")
            return {"path":args["path"],"content":path.read_text(encoding="utf-8")}
        return self.platform.dispatch(self.task,op,**args)


def serve(root,task,stdin,stdout):
    gateway = ResearchGateway(root,task)
    stdout.write(dumps({"session":gateway.session()})+"\n")
    stdout.flush()
    while True:
        line = stdin.readline(100000)
        if not line:
            break
        try:
            require(line.endswith("\n"), "单条请求超过 100000 字符或缺少换行；会话结束")
            import json
            request = json.loads(line)
            answer = {"ok":True,"value":gateway.call(request)}
        except (LabError,KeyError,ValueError,TypeError,OSError) as exc:
            answer = {"ok":False,"error":str(exc)}
        stdout.write(dumps(answer)+"\n")
        stdout.flush()
        if not line.endswith("\n"):
            break

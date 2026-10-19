"""Bound-task JSON-lines tool gateway. No shell, admin operation or arbitrary path."""
from pathlib import Path
from core.common import LabError, dumps, require
from core.research import OPERATIONS, Platform
from core import workspace


class ResearchGateway:
    def __init__(self, root, task):
        self.platform = Platform(root)
        self.task = task

    def session(self):
        task = self.platform.dispatch(self.task, "read_run")
        return {"instructions": (Path(__file__).resolve().parents[1] / "RESEARCH.md").read_text(encoding="utf-8"),
                "tools": sorted((OPERATIONS & set(task["config"]["allowed_operations"])) | {"write_file", "read_file"}),
                "task": task}

    def workspace_path(self, value):
        require(not self.platform.is_archived(self.task), "历史样例已经归档，请通过 read_run 查看材料，不再使用旧工作目录")
        if workspace.is_goal(self.task):
            self.platform.state(self.task)
        return workspace.workspace_path(self.platform.root, self.task, value)

    def call(self, request):
        require(isinstance(request,dict) and set(request) == {"operation","arguments"}, "请求只允许 operation 和 arguments；不接受 role、task、root")
        op, args = request["operation"], request["arguments"]
        require(isinstance(args,dict), "arguments 必须是对象")
        if op in ("write_file","read_file"):
            require(set(args) == ({"path","content"} if op == "write_file" else {"path"}), "文件操作字段错误")
            path = self.workspace_path(args["path"])
            if op == "write_file":
                require(isinstance(args["content"],str) and len(args["content"].encode()) <= 65536, "研究文件过大")
                path.parent.mkdir(parents=True, exist_ok=True)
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

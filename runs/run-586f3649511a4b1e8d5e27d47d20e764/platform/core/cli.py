"""Human/developer CLI and bound research gateway; separate actual command sets."""
import argparse
import json
import sys
from pathlib import Path
from core.common import LabError, dumps, read_json
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="量化研究平台第一阶段（只读历史回放，不接账户）")
    sub = parser.add_subparsers(dest="command",required=True)
    dev = sub.add_parser("developer",help="人用开发入口：导入数据、创建任务、运行工程测试")
    devsub = dev.add_subparsers(dest="action",required=True)
    devsub.add_parser("import-example")
    create = devsub.add_parser("create-task")
    create.add_argument("task")
    create.add_argument("--config",required=True)
    serve = sub.add_parser("research",help="绑定单任务的研究接入；启动即提供说明与剩余额度")
    serve.add_argument("task")
    for name in sorted(OPERATIONS):
        p = sub.add_parser(name,help="直接命令方式（宿主权限仍由启动者负责）")
        p.add_argument("task")
        p.add_argument("--request",default="{}",help="JSON 对象；复杂请求使用 --request-file")
        p.add_argument("--request-file")
        if name in ("run_analysis","run_backtest"):
            p.add_argument("--source",required=True,help="研究工作区相对路径，例如 strategies/buy_hold.py")
            p.add_argument("--request-id",required=True)
    args = parser.parse_args()
    try:
        p = Platform(ROOT)
        if args.command == "developer":
            if args.action == "import-example":
                from core.import_tushare import import_fixed
                value = {"data_version":import_fixed(ROOT)}
            else:
                value = p.create_task(args.task,read_json(args.config))
        elif args.command == "research":
            from core.gateway import serve
            serve(ROOT,args.task,sys.stdin,sys.stdout)
            return
        else:
            request = read_json(args.request_file) if args.request_file else json.loads(args.request)
            if args.command in ("run_analysis","run_backtest"):
                from core.gateway import ResearchGateway
                path = ResearchGateway(ROOT,args.task).workspace_path(args.source)
                request.update(source=path.read_text(encoding="utf-8"),request_id=args.request_id)
            value = p.dispatch(args.task,args.command,**request)
        print(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False))
    except (LabError,KeyError,ValueError,TypeError,OSError) as exc:
        print(dumps({"error":str(exc)}),file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()

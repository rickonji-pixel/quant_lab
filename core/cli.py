"""Human/developer CLI and bound research gateway; separate actual command sets."""
import argparse
import json
import sys
from pathlib import Path
from core.common import LabError, dumps, read_json
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="量化研究、评审与模拟执行")
    sub = parser.add_subparsers(dest="command",required=True)
    paper = sub.add_parser("paper-plan", help="冻结策略读取 C++ 模拟账户，为开盘执行服务生成交易意图")
    paper.add_argument("task")
    paper.add_argument("--calendar-receipt", help="可选的独立 trade_cal 回执，默认向 Tushare 查询")
    for key in ("release", "data-version", "input", "socket", "broker-config", "output"):
        paper.add_argument("--"+key, required=True)
    dev = sub.add_parser("developer",help="人用开发入口：导入数据、创建任务、运行工程测试")
    devsub = dev.add_subparsers(dest="action",required=True)
    score = devsub.add_parser("neural-score", help="按训练运行编号加载冻结权重，计算指定交易日的预测")
    score.add_argument("task")
    score.add_argument("--run-id", required=True)
    score.add_argument("--date", required=True)
    score.add_argument("--model", choices=("network", "linear"), default="network")
    score.add_argument("--market-task", help="使用另一个已授权的同标的目标提供后续行情")
    neural = devsub.add_parser("neural-experiment", help="在已有研究目标中按月重训小型网络、运行线性对照及正式账户回测")
    neural.add_argument("task")
    neural.add_argument("--experiment", required=True, help="新实验编号，例如 E-001")
    neural.add_argument("--params-file", help="可选训练和交易参数 JSON")
    devsub.add_parser("import-example")
    prepare = devsub.add_parser("prepare-data", help="按标的、日期联网取数或导入原始响应；不创建或扩展研究任务")
    prepare.add_argument("--symbol", required=True)
    prepare.add_argument("--start", required=True, help="含前置历史，YYYY-MM-DD")
    prepare.add_argument("--end", required=True)
    method = prepare.add_mutually_exclusive_group(required=True)
    method.add_argument("--plan", action="store_true", help="输出六个数据请求，供已连接的 Tushare 工具执行")
    method.add_argument("--fetch", action="store_true", help="使用环境变量 TUSHARE_TOKEN 实际联网取数")
    method.add_argument("--receipts", help="导入六份已保存的原始响应 JSON；不联网")
    create = devsub.add_parser("create-task")
    create.add_argument("task")
    create.add_argument("--config",required=True)
    enable = devsub.add_parser("enable-stage3", help="按用户授权为已有 A 开放滚动检验和送审；保留原配置及历史")
    enable.add_argument("task")
    enable.add_argument("--reason", required=True, help="用户授权依据；不会据此增加冻结授权或采用阈值")
    serve = sub.add_parser("research",help="绑定单任务的研究接入；启动即提供说明、历史用量和不限累计次数的执行规则")
    serve.add_argument("task")
    for name in sorted(OPERATIONS):
        p = sub.add_parser(name,help="直接命令方式（宿主权限仍由启动者负责）")
        p.add_argument("task")
        p.add_argument("--request",default="{}",help="JSON 对象；复杂请求使用 --request-file")
        p.add_argument("--request-file")
        if name in ("run_analysis","run_backtest"):
            p.add_argument("--source",required=True,help="工作文件相对路径，例如 research/A-0001/E-001/strategy.py")
            p.add_argument("--request-id",required=True)
            p.add_argument("--experiment", help="本次实验编号，例如 E-001；也可从源码路径推断")
    args = parser.parse_args()
    try:
        p = Platform(ROOT)
        if args.command == "paper-plan":
            from core.paper import plan
            value = plan(ROOT, args)
        elif args.command == "developer":
            if args.action == "neural-score":
                from core.neural_experiment import score
                value = score(ROOT, args.task, args.run_id, args.date, args.model, args.market_task)
            elif args.action == "neural-experiment":
                from core.neural_experiment import run
                value = run(ROOT, args.task, args.experiment, read_json(args.params_file) if args.params_file else {})
            elif args.action == "import-example":
                from core.import_tushare import import_fixed
                value = {"data_version":import_fixed(ROOT)}
            elif args.action == "enable-stage3":
                value = p.enable_stage3(args.task, args.reason)
            elif args.action == "prepare-data":
                from core.prepare_data import request_plan, fetch_documents, load_documents, prepare_data
                plan = request_plan(args.symbol, args.start, args.end)
                if args.plan:
                    value = {"requests": plan, "meaning": "仅生成请求，不联网；dividend 为该标的全部分红记录，其他接口严格使用所给日期"}
                else:
                    documents = fetch_documents(args.symbol, args.start, args.end) if args.fetch else load_documents(args.receipts)
                    value = prepare_data(ROOT, args.symbol, args.start, args.end, documents)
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
                from core.workspace import is_goal
                if is_goal(args.task):
                    request["experiment_id"] = args.experiment or request.get("experiment_id") or Path(args.source).parts[2]
                    request["source_path"] = args.source
                elif args.experiment:
                    raise LabError("实验编号只用于 A 编号研究目标")
            value = p.dispatch(args.task,args.command,**request)
        print(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False))
    except (LabError,KeyError,ValueError,TypeError,OSError) as exc:
        print(dumps({"error":str(exc)}),file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()

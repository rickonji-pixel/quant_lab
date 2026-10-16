"""Human setup for bounded engineering examples. Never resets an existing task."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.common import atomic_json, dumps, require
from core.data import save_version
from core.import_tushare import import_fixed
from core.research import OPERATIONS, Platform
from core import fixtures


def setup(prefix='stage1'):
    p=Platform(ROOT)
    real=import_fixed(ROOT)
    hand=save_version(ROOT,fixtures.bundle())
    for task,version,scope,rules in [
        (prefix+'-hand',hand,fixtures.scope(),fixtures.rules()),
        (prefix+'-real',real,{"symbol":"600036.SH","frequency":"1d","history_start":"2023-12-01","start":"2024-01-01","end":"2024-12-31","price_type":"hfq"},
         {**fixtures.rules(),"initial_cash":"100000","commission":"0.0003","minimum_fee":"5","sell_tax":"0.0005","transfer_fee":"0.00001",
          "slippage":"0.001","invest_fraction":"0.95","dividend_tax":"0.20"})]:
        cfg={"scope":scope,"data_version":version,"rules":rules,"budget":{"backtests":3,"analyses":1,"checks":3,"total_seconds":180},
             "limits":{"seconds":30,"memory_mb":256,"output_bytes":1048576},"allowed_operations":sorted(OPERATIONS),
             "purpose":"第一阶段工程样例，不是自主策略搜索；预先固定买入持有、5日均线、同输入复算。费率和20%固定分红税仅为测试情景。"}
        config_path=ROOT/'config'/(task+'.json')
        atomic_json(config_path,cfg)
        if p.path(task).exists():
            require(p.state(task)['config']==cfg,'已有样例任务配置不同，停止；不能重置历史')
            print(dumps({'task':task,'status':'existing_kept','remaining':p.dispatch(task,'read_run')['remaining']}))
        else:
            print(dumps(p.create_task(task,cfg)))


if __name__=='__main__':
    import argparse
    from core.common import identifier
    parser=argparse.ArgumentParser(description='人用工程任务准备，不是研究入口')
    parser.add_argument('--prefix',default='stage1')
    setup(identifier(parser.parse_args().prefix))

"""Run only the fixed engineering examples, never search parameters."""
import argparse
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.common import dumps, immutable_text, require
from core.research import Platform


def demo(task):
    p=Platform(ROOT)
    inspection=p.dispatch(task,'inspect_data',fields=['date','raw_close','close','volume'])
    rows=[]
    for name in ('buy_hold','ma5','buy_hold_replay'):
        strategy='buy_hold' if name.endswith('replay') else name
        result=p.dispatch(task,'run_backtest',request_id=name,source=(ROOT/'strategies'/(strategy+'.py')).read_text(encoding='utf-8'),
                          params={},question='固定样例的工程验证，不检验策略有效性')
        require(result['record']['status']=='completed',str(result['outcome']))
        rows.append(result)
    analysis=p.dispatch(task,'run_analysis',request_id='overview',source=(ROOT/'analyses/overview.py').read_text(encoding='utf-8'),params={},question='导出价格表和图，核对研究产物路径')
    require(analysis['record']['status']=='completed',str(analysis['outcome']))
    require(rows[0]['outcome']['result']==rows[2]['outcome']['result'],'同输入业务结果不一致')
    summary={"task":task,"inspection":{"rows":inspection['rows'],"version":inspection['data_version'],"metadata":inspection['metadata']},
             "comparison":p.dispatch(task,'compare_runs',run_ids=[r['record']['run_id'] for r in rows]),
             "runs":{name:r['record']['run_id'] for name,r in zip(('buy_hold','ma5','buy_hold_replay'),rows)},
             "analysis_run":analysis['record']['run_id'],"reproducible":True,"remaining":p.dispatch(task,'read_run')['remaining']}
    path=ROOT/'evidence'/(task+'-summary.json')
    if not path.exists():immutable_text(path,dumps(summary)+'\n')
    print(dumps(summary))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('task',help='已由人用入口创建的样例任务编号')
    demo(parser.parse_args().task)

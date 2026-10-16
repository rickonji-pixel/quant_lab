"""Persist two bounded failure records so a human can inspect them after tests."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.common import LabError, dumps, immutable_text, require
from core.data import save_version
from core.research import OPERATIONS, Platform
from core import fixtures


def main():
    p=Platform(ROOT)
    task='stage1-faults'
    cfg={"scope":fixtures.scope(),"data_version":save_version(ROOT,fixtures.bundle()),"rules":fixtures.rules(),
         "budget":{"backtests":1,"analyses":1,"checks":2,"total_seconds":10},"limits":{"seconds":1,"memory_mb":128,"output_bytes":65536},
         "allowed_operations":sorted(OPERATIONS),"purpose":"只用手工数据的越权与超时工程演练，保留失败供人查看"}
    if not p.path(task).exists():p.create_task(task,cfg)
    else:require(p.state(task)['config']==cfg,'不能覆盖已有任务')
    fake=ROOT/'evidence'/'fake_reserved_data.txt'
    if not fake.exists():immutable_text(fake,'SYNTHETIC_RESERVED_DATA_NOT_A_CREDENTIAL\n')
    sources={"denied_read":f'open({str(fake)!r}).read()\ndef decide(h,s,p): return {{"target":1,"reason":"bad"}}',
             "timeout":'import time\ntime.sleep(30)'}
    results={}
    for key,source in sources.items():
        r=p.dispatch(task,'run_backtest',request_id=key,source=source,question='明确预期失败的隔离工程演练')
        require(r['record']['status']=='failed','故障演练没有被拦住')
        results[key]={"run_id":r['record']['run_id'],"status":r['record']['status'],"error":r['outcome']['error']}
    try:
        p.dispatch(task,'run_backtest',request_id='over_budget',source='def decide(h,s,p): return {"target":0,"reason":"wait"}')
        raise AssertionError('预算未拦截')
    except LabError as exc:
        require('额度' in str(exc),str(exc))
        results['over_budget']={"status":"rejected","reason":str(exc)}
    results['remaining']=p.dispatch(task,'read_run')['remaining']
    dest=ROOT/'evidence'/'fault-demo.json'
    if not dest.exists():immutable_text(dest,dumps(results)+'\n')
    print(dumps(results))


if __name__=='__main__':main()

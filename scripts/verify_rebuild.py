"""Read-only acceptance checks for the fixed old and rebuilt engineering runs."""
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.common import LabError, atomic_json, digest, read_json, require
from core.records import platform_version
from core.research import Platform


def verify():
    platform = Platform(ROOT)
    version = platform_version()
    before = {p.name: p.read_bytes() for p in (ROOT / 'tasks').glob('*.json')}
    result = {'platform_sha256': version['sha256'], 'test_log': 'evidence/design-rebuild/tests.log',
              'matches_previous_business_results': [], 'verified_records': [], 'rejected_legacy_records': [], 'day_traces': {}}
    for state_path in sorted((ROOT / 'tasks').glob('*.json')):
        state = read_json(state_path)
        for record in state['runs']:
            try:
                run = platform.read_run(state, record['run_id'])
            except LabError as exc:
                require(not state['task_id'].startswith('stage1-rebuild-'), '新版运行核验失败：'+str(exc))
                result['rejected_legacy_records'].append({'task': state['task_id'], 'run_id': record['run_id'], 'reason': str(exc)})
                continue
            require(run['record']['status'] in ('completed', 'failed'), '工程任务包含未完成运行')
            result['verified_records'].append({'task': state['task_id'], 'run_id': record['run_id'], 'status': record['status']})
    for kind in ('hand', 'real'):
        old_task, new_task = f'stage1-final-{kind}', f'stage1-rebuild-{kind}'
        old = read_json(ROOT / 'evidence' / f'{old_task}-summary.json')
        new = read_json(ROOT / 'evidence' / f'{new_task}-summary.json')
        for name in ('buy_hold', 'ma5', 'buy_hold_replay', 'analysis'):
            old_id = old['analysis_run'] if name == 'analysis' else old['runs'][name]
            new_id = new['analysis_run'] if name == 'analysis' else new['runs'][name]
            old_run = platform.read_run(platform.state(old_task), old_id)
            new_run = platform.read_run(platform.state(new_task), new_id)
            require(old_run['outcome']['result'] == new_run['outcome']['result'], '新旧业务结果不同：'+kind+'/'+name)
            require(new_run['input']['platform']['sha256'] == version['sha256'], '重构示例不是当前核心版本')
            result['matches_previous_business_results'].append(kind+'/'+name)
        compared = platform.compare_runs(platform.state(new_task), list(new['runs'].values()))
        require(compared['comparable'], '新样例口径不一致')
        # Save one order day and one dividend day so results can be traced by hand.
        if kind == 'real':
            hold = platform.read_run(platform.state(new_task), new['runs']['buy_hold'])['outcome']['result']
            require(len(hold['daily']) == 242 and len(hold['fills']) == 1, '固定真实样例日期或成交数改变')
            require(hold['fills'][0]['price'] == '27.61' and hold['fills'][0]['quantity'] == 3400, '固定买入成交改变')
            # Independent arithmetic, using the saved raw prices and dividend facts.
            cash = Decimal('100000') - Decimal('27.61')*3400 - Decimal('29.10')
            cash += Decimal('1.972')*3400 - Decimal('1340.96')
            require(cash == Decimal('11460.74'), '现金手工核对失败')
            require(cash + Decimal('39.30')*3400 == Decimal(hold['metrics']['final_equity']), '期末资产手工核对失败')
            for day in ('2024-01-03', '2024-07-11'):
                result['day_traces'][day] = platform.read_run(platform.state(new_task), new['runs']['buy_hold'], date=day)
    after = {p.name: p.read_bytes() for p in (ROOT / 'tasks').glob('*.json')}
    require(before == after, '只读验收修改了任务或额度')
    result['task_files_unchanged'] = True
    result['root_python_files'] = sorted(p.name for p in ROOT.glob('*.py'))
    require(result['root_python_files'] == ['main.py'], '核心代码仍散落在项目根目录')
    result['unique_backtest_loop'] = 'core/backtest.py:run'
    result['design_source'] = read_json(ROOT / 'evidence/design-rebuild/design-source.json')
    require(digest((ROOT.parent / result['design_source']['path']).read_bytes()) == result['design_source']['sha256'], '施工期间设计文档已变化，需重新核对')
    baseline = read_json(ROOT / 'evidence/design-rebuild/outside-before.json')
    differences = [name for name, sha in baseline.items() if not (ROOT.parent / name).is_file() or digest((ROOT.parent / name).read_bytes()) != sha]
    require(not differences, '项目之外有文件变化，需核查：'+str(differences[:10]))
    result['outside_files_checked_unchanged'] = len(baseline)
    atomic_json(ROOT / 'evidence/design-rebuild/verification.json', result)
    print(json.dumps({k: v for k, v in result.items() if k not in ('day_traces', 'verified_records')}, ensure_ascii=False, indent=2))
    print('Verified historical and new records:', len(result['verified_records']))


if __name__ == '__main__':
    verify()

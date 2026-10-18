"""Fixed fault-injection demonstration of one platform version per experiment."""
import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import periods, fixtures, records
from core.common import digest, dumps, immutable_text, read_json, require
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform
from core.workspace import is_goal

SOURCE = 'def analyze(data, params, output_dir): return {"rows":len(data)}\n'
MARKER = 'engineering injected platform fault'


def main():
    parser = argparse.ArgumentParser(description='固定故障注入示例：E 固定平台版本，不开展策略研究')
    parser.add_argument('--goal', default='A-9006')
    parser.add_argument("--output", required=True, help="独立工程工作区，例如 /tmp/quant-goal-demo；不能使用项目根目录或正式研究目录")
    args = parser.parse_args()
    task = args.goal
    output = Path(args.output).expanduser().resolve()
    require(output != ROOT and not output.is_relative_to(ROOT / "research"), "演示必须使用独立工作区，不能写正式研究目录")
    require(is_goal(task), '工程示例使用 A 编号')
    p = Platform(output)
    config = {'scope': fixtures.scope(), 'rules': fixtures.rules(), 'data_version': save_version(output, fixtures.bundle()),
              'budget': {'analyses': 3, 'backtests': 1, 'checks': 1, 'total_seconds': 60},
              'limits': {'seconds': 10, 'memory_mb': 128, 'output_bytes': 1048576},
              'allowed_operations': sorted(OPERATIONS),
              'purpose': 'E 固定平台版本工程演示：手工数据与受控故障注入；E-001 固定故障版，开发修复后 E-002 接正常版，不作策略研究结论。'}
    if not p.path(task).exists():
        p.create_task(task, config)
    config['partition'] = periods.partition(config['scope'], fixtures.bundle())
    require(p.state(task)['config'] == config, '已有任务配置不同，不覆盖或续开')
    g = ResearchGateway(output, task)
    transcript = [{'session': g.session()}]

    def call(operation, **arguments):
        result = g.call({'operation': operation, 'arguments': arguments})
        transcript.append({'operation': operation, 'arguments': arguments, 'response': result})
        return result

    def write(relative, content):
        path = output/relative
        if path.exists():
            require(path.read_text() == content, '已有文件不同，不覆盖：'+relative)
        else:
            call('write_file', path=relative, content=content)

    # The broken source is a separate immutable snapshot; live core files are untouched.
    broken = records.platform_version()
    needle = '        if cfg["operation"] == "run_analysis":'
    require(needle in broken['sources']['core/runner.py'], '故障注入位置不匹配')
    broken['sources']['core/runner.py'] = broken['sources']['core/runner.py'].replace(
        needle, needle+'\n            raise RuntimeError('+repr(MARKER)+')')
    broken['sha256'] = digest(broken['sources'])
    write(f'research/{task}/E-001/analysis.py', SOURCE)
    with patch('core.research.platform_version', return_value=broken):
        first = call('run_analysis', experiment_id='E-001', request_id='E-001-first', source=SOURCE,
                     question='固定工程故障注入：首次运行绑定故障版')
    # Restoring the normal platform does not rebind the existing E.
    repeated = call('run_analysis', experiment_id='E-001', request_id='E-001-after-fix', source=SOURCE,
                    question='开发修复后，同一 E 仍沿用故障版')
    write(f'research/{task}/E-002/analysis.py', SOURCE)
    fixed = call('run_analysis', experiment_id='E-002', request_id='E-002-fixed', source=SOURCE,
                 retry_of=first['record']['run_id'], question='新 E 使用正常平台，继续原分析问题')
    require(first['record']['status'] == repeated['record']['status'] == 'failed', '故障版状态错误')
    require(MARKER in first['outcome']['error'] and MARKER in repeated['outcome']['error'], '未执行指定故障版')
    require(first['input']['platform']['sha256'] == repeated['input']['platform']['sha256'], '同一 E 改换了版本')
    require(fixed['record']['status'] == 'completed' and fixed['outcome']['result']['value'] == {'rows': 6}, '新 E 未成功恢复')
    require(fixed['input']['platform']['sha256'] != first['input']['platform']['sha256'], '新 E 未接入修复版')
    for experiment, text in (
        ('E-001', '本例故障由工程脚本受控注入，并非真实策略问题。首次绑定故障版；开发修复和测试属于本次问题处理。同一 E 的再次研究运行仍使用故障版，修复后正式验证交给 E-002。'),
        ('E-002', '沿用同一 A 和原数据、额度，在新 E 绑定正常版，继续原分析问题并得到六行数据的结果。')):
        write(f'research/{task}/{experiment}/notes.md', '# '+experiment+' 工程记录\n\n'+text+'\n')
    state = call('read_run')
    summary = {'goal': task, 'fault_injection': True,
               'runs': {name: {'run_id': run['record']['run_id'], 'experiment_id': run['input']['experiment_id'],
                               'platform_sha256': run['input']['platform']['sha256'], 'status': run['record']['status']}
                        for name, run in (('first', first), ('same_e_after_fix', repeated), ('next_e', fixed))},
               'same_e_kept_original_version': True, 'next_e_used_fixed_version': True,
               'used': state['used'], 'workspace': state['workspace']}
    for name, value in (('version-demo-interactions.json', transcript), ('version-demo-summary.json', summary)):
        path = p.path(task).parent/name
        if not path.exists():
            immutable_text(path, dumps(value)+'\n')
        if name.endswith('summary.json'):
            require(read_json(path) == value, '已有工程结果不同，不覆盖')
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

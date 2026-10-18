import shutil
import tempfile
import unittest
from pathlib import Path

from core import fixtures
from core.common import LabError
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]
HOLD = 'def decide(h,s,p):\n return {"target":1,"reason":"hold"}\n'
OLD_DIRS = ('strategies', 'analyses', 'notes', 'tasks', 'runs')


class ArchiveCleanupTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'tests/tmp').mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=ROOT / 'tests/tmp'))
        self.p = Platform(self.root)
        self.cfg = {'scope': fixtures.scope(), 'rules': fixtures.rules(),
                    'data_version': save_version(self.root, fixtures.bundle()),
                    'budget': {'analyses': 1, 'backtests': 1, 'checks': 3, 'total_seconds': 60},
                    'limits': {'seconds': 5, 'memory_mb': 128, 'output_bytes': 262144},
                    'allowed_operations': sorted(OPERATIONS), 'purpose': '目录归档工程验证'}

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_new_goal_execution_and_restart_do_not_recreate_old_root_directories(self):
        self.p.create_task('A-0001', self.cfg)
        run = self.p.dispatch('A-0001', 'run_backtest', experiment_id='E-001', request_id='one', source=HOLD)
        self.assertEqual(run['record']['status'], 'completed', run['outcome'])
        restarted = Platform(self.root)
        self.assertEqual(restarted.dispatch('A-0001', 'read_run')['used']['checks'], 1)
        self.assertEqual(restarted.dispatch('A-0001', 'read_run', run_id=run['record']['run_id']), run)
        self.assertTrue((self.root / '.runtime/writer.lock').is_file())
        for name in OLD_DIRS:
            self.assertFalse((self.root / name).exists(), name)

    def test_archived_results_stay_readable_and_comparable_without_new_computation(self):
        self.p.create_task('legacy', self.cfg)
        runs = [self.p.dispatch('legacy', 'run_backtest', request_id=rid, source=HOLD) for rid in ('one', 'two')]
        for run in runs:
            self.assertEqual(run['record']['status'], 'completed', run['outcome'])
        # read_run reports the task's current remaining quota, so capture both
        # expected responses after the second run has consumed its quota.
        runs = [self.p.dispatch('legacy', 'read_run', run_id=r['record']['run_id']) for r in runs]
        archive = self.root / 'archive/stage1'
        archive.mkdir(parents=True)
        for name in OLD_DIRS:
            shutil.move(self.root/name, archive/name)
        before = (archive/'tasks/legacy.json').read_bytes()
        restarted = Platform(self.root)
        state = restarted.dispatch('legacy', 'read_run')
        self.assertEqual(state['used']['checks'], 2)
        for rid, run in zip(('one', 'two'), runs):
            self.assertEqual(restarted.dispatch('legacy', 'read_run', run_id=run['record']['run_id']), run)
            self.assertEqual(restarted.dispatch('legacy', 'run_backtest', request_id=rid, source=HOLD), run)
        comparison = restarted.dispatch('legacy', 'compare_runs', run_ids=[r['record']['run_id'] for r in runs])
        self.assertTrue(comparison['comparable'])
        self.assertEqual(restarted.dispatch('legacy', 'inspect_data')['rows'], 6)
        with self.assertRaisesRegex(LabError, '历史样例已经归档'):
            restarted.dispatch('legacy', 'run_backtest', request_id='new', source=HOLD)
        gateway = ResearchGateway(self.root, 'legacy')
        for operation in ('read_file', 'write_file'):
            arguments = {'path': 'strategies/new.py'}
            if operation == 'write_file':
                arguments['content'] = HOLD
            with self.assertRaisesRegex(LabError, '历史样例已经归档'):
                gateway.call({'operation': operation, 'arguments': arguments})
        with self.assertRaisesRegex(LabError, '不能覆盖或清零'):
            restarted.create_task('legacy', self.cfg)
        self.assertEqual((archive/'tasks/legacy.json').read_bytes(), before)
        self.assertEqual(len(list((archive/'runs').glob('run-*'))), 2)
        for name in OLD_DIRS:
            self.assertFalse((self.root / name).exists(), name)

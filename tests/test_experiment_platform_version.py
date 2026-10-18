import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import fixtures, records, workspace
from core.common import LabError, atomic_json, digest, read_json
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]
ANALYSIS = 'def analyze(d,p,o): return {"rows":len(d)}\n'
HOLD = 'def decide(h,s,p): return {"target":1,"reason":"hold"}\n'


class ExperimentPlatformVersionTests(unittest.TestCase):
    def setUp(self):
        (ROOT/'tests/tmp').mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=ROOT/'tests/tmp'))
        self.p = Platform(self.root)
        cfg = {'scope': fixtures.scope(), 'rules': fixtures.rules(),
               'data_version': save_version(self.root, fixtures.bundle()),
               'budget': {'checks': 6, 'backtests': 1, 'analyses': 6, 'total_seconds': 100},
               'limits': {'seconds': 5, 'memory_mb': 128, 'output_bytes': 262144},
               'allowed_operations': sorted(OPERATIONS), 'purpose': 'E 平台版本绑定工程验证'}
        self.p.create_task('A-0001', cfg)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_code(self, request_id='one', experiment='E-001', operation='run_analysis'):
        return self.p.dispatch('A-0001', operation, experiment_id=experiment, request_id=request_id,
                               source=ANALYSIS if operation == 'run_analysis' else HOLD)

    def broken_version(self):
        version = records.platform_version()
        source = version['sources']['core/runner.py']
        needle = '        if cfg["operation"] == "run_analysis":'
        self.assertIn(needle, source)
        version['sources']['core/runner.py'] = source.replace(needle, needle+'\n            raise RuntimeError("platform bug in pinned version")')
        version['sha256'] = digest(version['sources'])
        return version

    def input_path(self, run):
        return workspace.run_directory(self.root, self.p.state('A-0001'), run['record'])/'input.json'

    def downgrade_to_legacy(self, run, experiment=None):
        state = self.p.state('A-0001')
        rec = next(r for r in state['runs'] if r['run_id'] == run['record']['run_id'])
        old_dir = workspace.run_directory(self.root, state, rec)
        saved = read_json(old_dir/'input.json')
        if experiment:
            rec['experiment_id'] = experiment
            new_dir = workspace.run_directory(self.root, state, rec)
            new_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(old_dir, new_dir)
            saved['experiment_id'] = experiment
            saved['source_path'] = f'research/A-0001/{experiment}/analysis.py'
            old_dir = new_dir
        saved['record_version'] = 5
        saved.pop('experiment_binding_sha256')
        atomic_json(old_dir/'input.json', saved)
        rec['input_sha256'] = digest(saved)
        rec['request_hash'] = self.p.request_identity(state, 'run_analysis',
            {'request_id': rec['request_id'], 'experiment_id': rec['experiment_id'], 'source': ANALYSIS})[1]
        atomic_json(self.p.path('A-0001'), state)
        return old_dir/'input.json'

    def test_platform_fix_is_adopted_by_next_experiment_even_after_a_failed_first_run(self):
        broken = self.broken_version()
        with patch('core.research.platform_version', return_value=broken):
            first = self.run_code()
        self.assertEqual(first['record']['status'], 'failed')
        self.assertIn('platform bug in pinned version', first['outcome']['error'])
        # The host code is fixed now, but an existing E must retain its first version.
        self.p = Platform(self.root)
        again = self.run_code('same-experiment')
        next_e = self.run_code('fixed', experiment='E-002')
        self.assertEqual(again['record']['status'], 'failed')
        self.assertEqual(again['input']['platform']['sha256'], broken['sha256'])
        self.assertEqual(next_e['record']['status'], 'completed', next_e['outcome'])
        self.assertEqual(next_e['input']['platform']['sha256'], records.platform_version()['sha256'])
        self.assertNotEqual(first['input']['platform']['sha256'], next_e['input']['platform']['sha256'])
        session = ResearchGateway(self.root, 'A-0001').session()['task']
        self.assertEqual(session['workspace']['experiments'][0]['platform_sha256'], broken['sha256'])
        self.assertEqual(session['used']['analyses'], 3)

    def test_analysis_backtest_and_restart_use_bound_code_without_reading_current_sources(self):
        first = self.run_code()
        binding_path = workspace.experiment_binding_path(self.root, 'A-0001', 'E-001')
        saved_binding = binding_path.read_bytes()
        self.p = Platform(self.root)
        with patch('core.research.platform_version', side_effect=AssertionError('must not read current core')):
            backtest = self.run_code('backtest', operation='run_backtest')
            replay = self.run_code('replay')
        for run in (first, backtest, replay):
            self.assertEqual(run['record']['status'], 'completed', run['outcome'])
            self.assertEqual(run['input']['record_version'], 6)
            self.assertEqual(run['input']['platform']['sha256'], first['input']['platform']['sha256'])
        self.assertEqual(binding_path.read_bytes(), saved_binding)
        self.assertEqual(len(list((self.root/'artifacts/platform').iterdir())), 1)

    def test_binding_tampering_or_missing_binding_refuses_reads_and_new_runs_without_charge(self):
        run = self.run_code()
        path = workspace.experiment_binding_path(self.root, 'A-0001', 'E-001')
        original = path.read_bytes()
        before = self.p.path('A-0001').read_bytes()
        for mode in ('changed-version', 'missing', 'wrong-experiment'):
            path.write_bytes(original)
            if mode == 'missing':
                path.unlink()
            else:
                value = read_json(path)
                value['platform_sha256' if mode == 'changed-version' else 'experiment_id'] = '0'*64 if mode == 'changed-version' else 'E-002'
                atomic_json(path, value)
            with self.subTest(mode=mode):
                with self.assertRaises(LabError):
                    self.p.dispatch('A-0001', 'read_run')
                with self.assertRaises(LabError):
                    self.p.dispatch('A-0001', 'read_run', run_id=run['record']['run_id'])
                with self.assertRaises(LabError):
                    self.run_code('new-'+mode)
                self.assertEqual(self.p.path('A-0001').read_bytes(), before)
        path.write_bytes(original)
        self.assertEqual(self.p.dispatch('A-0001', 'read_run')['used']['analyses'], 1)

    def test_old_single_version_experiment_continues_original_code_without_rewriting_old_run(self):
        run = self.run_code()
        old = self.downgrade_to_legacy(run)
        original = old.read_bytes()
        workspace.experiment_binding_path(self.root, 'A-0001', 'E-001').unlink()
        with patch('core.research.platform_version', return_value=self.broken_version()):
            continued = self.run_code('continued')
        self.assertEqual(continued['record']['status'], 'completed', continued['outcome'])
        self.assertEqual(continued['input']['platform']['sha256'], run['input']['platform']['sha256'])
        self.assertEqual(old.read_bytes(), original)
        self.assertTrue(workspace.experiment_binding_path(self.root, 'A-0001', 'E-001').is_file())

    def test_old_mixed_version_experiment_stays_readable_but_requires_new_e_to_continue(self):
        a = self.run_code()
        with patch('core.research.platform_version', return_value=self.broken_version()):
            b = self.run_code('two', experiment='E-002')
        a_path = self.downgrade_to_legacy(a)
        b_path = self.downgrade_to_legacy(b, experiment='E-001')
        for e in ('E-001', 'E-002'):
            workspace.experiment_binding_path(self.root, 'A-0001', e).unlink()
        old_files = {p: p.read_bytes() for p in (a_path, b_path)}
        for run in (a, b):
            self.p.dispatch('A-0001', 'read_run', run_id=run['record']['run_id'])
        before = self.p.path('A-0001').read_bytes()
        with self.assertRaisesRegex(LabError, '历史实验存在多个平台版本'):
            self.run_code('mixed')
        self.assertFalse(workspace.experiment_binding_path(self.root, 'A-0001', 'E-001').exists())
        self.assertEqual(self.p.path('A-0001').read_bytes(), before)
        self.assertEqual(self.run_code('next', experiment='E-003')['record']['status'], 'completed')
        for path, saved in old_files.items():
            self.assertEqual(path.read_bytes(), saved)

    def test_writing_notes_and_reading_session_do_not_bind_before_first_computation(self):
        g = ResearchGateway(self.root, 'A-0001')
        g.call({'operation': 'write_file', 'arguments': {'path': 'research/A-0001/E-001/notes.md', 'content': '准备验证平台问题'}})
        self.assertNotIn('platform_sha256', g.session()['task']['workspace']['experiments'][0])
        self.assertFalse(workspace.experiment_binding_path(self.root, 'A-0001', 'E-001').exists())
        broken = self.broken_version()
        with patch('core.research.platform_version', return_value=broken):
            run = self.run_code()
        self.assertEqual(run['input']['platform']['sha256'], broken['sha256'])
        self.assertEqual(workspace.read_experiment_binding(self.root, 'A-0001', 'E-001')['platform_sha256'], broken['sha256'])

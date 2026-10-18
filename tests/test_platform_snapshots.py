import copy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import fixtures, records, workspace
from core.common import LabError, atomic_json, digest, read_json
from core.data import save_version
from core.research import OPERATIONS, Platform

ROOT = Path(__file__).resolve().parents[1]
HOLD = 'def decide(h,s,p):\n return {"target":1,"reason":"hold"}\n'
ANALYSIS = 'def analyze(d,p,o): return {"rows":len(d)}\n'


class PlatformSnapshotTests(unittest.TestCase):
    def setUp(self):
        (ROOT/'tests/tmp').mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=ROOT/'tests/tmp'))
        self.p = Platform(self.root)
        self.cfg = {'scope': fixtures.scope(), 'rules': fixtures.rules(),
                    'data_version': save_version(self.root, fixtures.bundle()),
                    'budget': {'checks': 6, 'backtests': 1, 'analyses': 4, 'total_seconds': 100},
                    'limits': {'seconds': 5, 'memory_mb': 128, 'output_bytes': 262144},
                    'allowed_operations': sorted(OPERATIONS), 'purpose': '共享平台快照工程验证'}
        self.p.create_task('A-0001', self.cfg)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_code(self, request_id='one', task='A-0001', experiment='E-001', operation='run_backtest'):
        return self.p.dispatch(task, operation, experiment_id=experiment, request_id=request_id,
                               source=ANALYSIS if operation == 'run_analysis' else HOLD)

    def read(self, run, task='A-0001'):
        return self.p.dispatch(task, 'read_run', run_id=run['record']['run_id'])

    def test_goals_experiments_and_operations_reuse_one_snapshot_without_inline_sources(self):
        self.p.create_task('A-0002', self.cfg)
        runs = [self.run_code(), self.run_code('two', experiment='E-002'),
                self.run_code('analysis', task='A-0002', operation='run_analysis')]
        for run in runs:
            self.assertEqual(run['record']['status'], 'completed', run['outcome'])
            directory = workspace.run_directory(self.root, self.p.state(run['input']['task_id']), run['record'])
            saved = read_json(directory/'input.json')
            self.assertEqual(saved['record_version'], 6)
            self.assertNotIn('sources', saved['platform'])
            self.assertFalse((directory/'platform').exists())
        self.assertEqual(len({r['input']['platform']['sha256'] for r in runs}), 1)
        snapshots = list((self.root/'artifacts/platform').iterdir())
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(len(list(snapshots[0].glob('core/*.py'))), len(records.platform_version()['sources']))
        comparison = self.p.dispatch('A-0001', 'compare_runs', run_ids=[r['record']['run_id'] for r in runs[:2]])
        self.assertTrue(comparison['comparable'])
        first = records.verify_platform(self.root, runs[0]['input']['platform'])
        before = {str(p.relative_to(first)): p.stat().st_mtime_ns for p in first.rglob('*') if p.is_file()}
        self.run_code('three')
        self.assertEqual(before, {str(p.relative_to(first)): p.stat().st_mtime_ns for p in first.rglob('*') if p.is_file()})

    def test_changed_version_is_saved_separately_and_is_the_code_actually_executed(self):
        original = self.run_code(operation='run_analysis')
        altered = records.platform_version()
        old = '        if cfg["operation"] == "run_analysis":'
        self.assertIn(old, altered['sources']['core/runner.py'])
        altered['sources']['core/runner.py'] = altered['sources']['core/runner.py'].replace(
            old, old+'\n            raise RuntimeError("saved supervisor variant")')
        altered['sha256'] = digest(altered['sources'])
        with patch('core.research.platform_version', return_value=altered):
            changed = self.run_code('changed', experiment='E-002', operation='run_analysis')
        self.assertEqual(changed['record']['status'], 'failed')
        self.assertIn('saved supervisor variant', changed['outcome']['error'])
        self.assertNotEqual(original['input']['platform']['sha256'], changed['input']['platform']['sha256'])
        self.assertEqual(len(list((self.root/'artifacts/platform').iterdir())), 2)
        reread = self.read(original)
        self.assertEqual(reread['outcome'], original['outcome'])
        self.assertEqual(reread['record'], original['record'])
        self.assertEqual(self.run_code('current', operation='run_analysis')['record']['status'], 'completed')

    def test_damaged_shared_snapshot_blocks_all_references_and_reuse_before_quota_charge(self):
        a, b = self.run_code(), self.run_code('two')
        directory = records.platform_directory(self.root, a['input']['platform']['sha256'])
        path = directory/'core/account.py'
        path.write_text(path.read_text()+'\n# changed shared code\n')
        before = self.p.path('A-0001').read_bytes()
        for run in (a, b):
            with self.assertRaisesRegex(LabError, '平台代码副本'):
                self.read(run)
        with self.assertRaisesRegex(LabError, '平台代码副本'):
            self.run_code('new')
        self.assertEqual(self.p.path('A-0001').read_bytes(), before)
        self.assertEqual(len(list((self.root/'research/A-0001/E-001/platform').glob('run-*'))), 2)

    def test_extra_files_manifest_tampering_and_symlinks_are_rejected(self):
        version = records.platform_version()
        reference = records.save_platform(self.root, version)
        directory = records.platform_directory(self.root, reference['sha256'])
        extra = directory/'core/injected.py'
        extra.write_text('x=1')
        with self.assertRaisesRegex(LabError, '额外文件'):
            records.verify_platform(self.root, reference)
        extra.unlink()
        source = directory/'core/account.py'
        original = source.read_text()
        source.write_text(original+'\n# edit code and manifest together\n')
        manifest = read_json(directory/'manifest.json')
        manifest['files']['core/account.py'] = digest(source.read_bytes())
        atomic_json(directory/'manifest.json', manifest)
        with self.assertRaisesRegex(LabError, '平台版本指纹'):
            records.verify_platform(self.root, reference)
        source.write_text(original)
        manifest['files']['core/account.py'] = digest(source.read_bytes())
        atomic_json(directory/'manifest.json', manifest)
        target = self.root/'outside.py'
        target.write_text(original)
        source.unlink()
        source.symlink_to(target)
        with self.assertRaisesRegex(LabError, '符号链接'):
            records.verify_platform(self.root, reference)
        source.unlink()
        source.write_text(original)
        saved = (directory/'manifest.json').read_bytes()
        (directory/'manifest.json').unlink()
        external = self.root/'external-manifest.json'
        external.write_bytes(saved)
        (directory/'manifest.json').symlink_to(external)
        with self.assertRaisesRegex(LabError, '符号链接'):
            records.verify_platform(self.root, reference)

    def test_platform_fingerprint_checks_original_bytes_including_line_endings(self):
        reference = records.save_platform(self.root, records.platform_version())
        path = records.platform_directory(self.root, reference['sha256'])/'core/account.py'
        saved = path.read_bytes()
        changed = saved.replace(b'\n', b'\r\n')
        self.assertNotEqual(changed, saved)
        path.write_bytes(changed)
        with self.assertRaisesRegex(LabError, '平台代码副本'):
            records.verify_platform(self.root, reference)

    def test_interrupted_snapshot_save_does_not_publish_a_partial_version(self):
        version = records.platform_version()
        original = records.immutable_text
        def fail_manifest(path, content):
            if Path(path).name == 'manifest.json':
                raise OSError('injected manifest save error')
            return original(path, content)
        with patch('core.records.immutable_text', side_effect=fail_manifest), self.assertRaisesRegex(OSError, 'manifest save error'):
            records.save_platform(self.root, version)
        self.assertFalse(records.platform_directory(self.root, version['sha256']).exists())
        self.assertEqual(list((self.root/'artifacts/platform').iterdir()), [])
        reference = records.save_platform(self.root, version)
        self.assertTrue(records.verify_platform(self.root, reference).is_dir())

    def test_legacy_embedded_platform_record_still_verifies_without_shared_store(self):
        run = self.run_code()
        current = workspace.run_directory(self.root, self.p.state('A-0001'), run['record'])
        legacy = self.root/'legacy-run'
        legacy.mkdir()
        snapshot = read_json(current/'input.json')
        snapshot['record_version'] = 4
        snapshot['platform'] = records.platform_version()
        records.save_inputs(legacy, snapshot, (current/'source.py').read_text(), read_json(current/'data.json'))
        shutil.copyfile(current/'outcome.json', legacy/'outcome.json')
        rec = copy.deepcopy(run['record'])
        rec['input_sha256'] = digest(snapshot)
        (self.root/'artifacts/platform').rename(self.root/'unused-shared-store')
        saved, outcome = records.verify_run(legacy, rec)
        self.assertEqual(saved, snapshot)
        self.assertEqual(outcome, run['outcome'])

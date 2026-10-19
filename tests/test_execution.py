import copy
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from core.common import LabError, atomic_json, read_json, digest
from core.data import save_version
from core.gateway import ResearchGateway
from core.research import OPERATIONS, Platform
from core.sandbox import Worker
from core import fixtures

ROOT=Path(__file__).resolve().parents[1]
HOLD='def decide(history, holding, params):\n return {"target":1,"reason":"hold"}\n'


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        base=ROOT/'tests'/'tmp';base.mkdir(exist_ok=True)
        self.root=Path(tempfile.mkdtemp(dir=base))
        self.p=Platform(self.root)
        self.config={"scope":fixtures.scope(),"data_version":save_version(self.root,fixtures.bundle()),"rules":fixtures.rules(),
                     "budget":{"checks":8,"backtests":3,"analyses":3,"total_seconds":100},
                     "limits":{"seconds":5,"memory_mb":128,"output_bytes":262144},"allowed_operations":sorted(OPERATIONS),"purpose":"工程测试"}
        self.p.create_task('test',self.config)

    def tearDown(self):shutil.rmtree(self.root)

    def run_code(self,request_id='one',source=HOLD,operation='run_backtest',**kw):
        return self.p.dispatch('test',operation,request_id=request_id,source=source,**kw)

    def test_repeat_request_restart_recompute_and_conflict(self):
        a=self.run_code()
        self.assertEqual(a['record']['status'],'completed',a.get('outcome'))
        self.p=Platform(self.root)
        b=self.run_code()
        self.assertEqual(a,b)
        with self.assertRaises(LabError):self.run_code(source=HOLD+'\n# change')
        c=self.run_code('two',retry_of=a['record']['run_id'])
        self.assertEqual(a['outcome']['result'],c['outcome']['result'])
        state=self.p.dispatch('test','read_run')
        self.assertEqual(state['used']['checks'],2)
        compared=self.p.dispatch('test','compare_runs',run_ids=[a['record']['run_id'],c['record']['run_id']])
        self.assertTrue(compared['comparable'])
        self.assertEqual(compared['rows'][1]['net_profit_difference_from_first'],'0.00')

    def test_legacy_budget_is_ignored_across_restart_without_rewriting_history(self):
        self.p.create_task('one',self.config)
        # Emulate a persisted pre-upgrade task before recording its first run.
        path=self.p.path('one');state=read_json(path)
        state['config']['budget']={'checks':1,'backtests':1,'analyses':1,'total_seconds':1}
        state['config_hash']=digest(state['config']);atomic_json(path,state)
        original_config=copy.deepcopy(state['config'])
        a=self.p.dispatch('one','run_backtest',request_id='a',source=HOLD)
        first_input=(self.root/'runs'/a['record']['run_id']/'input.json').read_bytes()
        restarted=Platform(self.root)
        b=restarted.dispatch('one','run_backtest',request_id='b',source=HOLD)
        self.assertEqual(b['record']['status'],'completed',b['outcome'])
        analyze='def analyze(data, params, output_dir):\n return {"ok": True}\n'
        for request_id in ('analysis-1','analysis-2'):
            out=restarted.dispatch('one','run_analysis',request_id=request_id,source=analyze)
            self.assertEqual(out['record']['status'],'completed',out['outcome'])
        summary=restarted.dispatch('one','read_run')
        self.assertEqual(summary['quota_policy'],{'mode':'unlimited','legacy_budget_ignored':True})
        self.assertTrue(all(x is None for x in summary['remaining'].values()))
        self.assertGreater(summary['used']['seconds'],1)
        self.assertEqual(summary['config'],original_config)
        self.assertEqual(restarted.dispatch('one','run_backtest',request_id='a',source=HOLD),a)
        self.assertEqual((self.root/'runs'/a['record']['run_id']/'input.json').read_bytes(),first_input)
        with self.assertRaises(LabError):restarted.create_task('one',self.config)
        g=ResearchGateway(self.root,'one')
        with self.assertRaises(LabError):g.call({'operation':'create_task','arguments':{}})
        with self.assertRaises(LabError):g.call({'operation':'run_backtest','arguments':{'request_id':'b','source':HOLD,'limits':{'seconds':999}}})
        self.assertEqual(restarted.dispatch('one','read_run')['used']['checks'],2)
        self.assertEqual(restarted.dispatch('one','read_run')['used']['analyses'],2)

    def test_new_task_needs_no_budget_and_old_templates_do_not_create_a_limit(self):
        cfg=copy.deepcopy(self.config);cfg.pop('budget')
        self.p.create_task('unlimited',cfg)
        self.assertNotIn('budget',self.p.state('unlimited')['config'])
        self.assertNotIn('budget',self.p.state('test')['config'])
        self.assertEqual(self.p.summary(self.p.state('unlimited'))['quota_policy']['mode'],'unlimited')

    def test_failure_retained_and_counted(self):
        result=self.run_code(source='raise RuntimeError("intentional")')
        self.assertEqual(result['record']['status'],'failed')
        self.assertIn('intentional',result['outcome']['error'])
        self.assertEqual(self.p.dispatch('test','read_run')['used']['checks'],1)
        fixed=self.run_code('fixed')
        self.assertEqual(fixed['record']['status'],'completed')
        self.assertEqual(len(self.p.dispatch('test','read_run')['runs']),2)

    def test_source_copy_used_even_if_working_file_changes(self):
        path=self.root/'strategies'/'candidate.py';path.write_text(HOLD)
        original=subprocess.Popen
        def modified(*args,**kwargs):
            path.write_text('raise RuntimeError("changed after submission")')
            return original(*args,**kwargs)
        with patch('core.research.subprocess.Popen',side_effect=modified):
            result=self.run_code(source=path.read_text())
        self.assertEqual(result['record']['status'],'completed',result['outcome'])
        snapshot=self.root/'runs'/result['record']['run_id']/'source.py'
        self.assertEqual(snapshot.read_text(),HOLD)
        self.assertNotEqual(snapshot.read_text(),path.read_text())

    def test_gateway_file_permissions_traversal_and_other_tasks(self):
        g=ResearchGateway(self.root,'test')
        g.call({'operation':'write_file','arguments':{'path':'strategies/new.py','content':HOLD}})
        self.assertEqual((self.root/'strategies/new.py').read_text(),HOLD)
        for path in ('account.py','tasks/test.json','runs/result.json','../secret','strategies/../../account.py'):
            for op in ('write_file','read_file'):
                args={'path':path,**({'content':'bad'} if op=='write_file' else {})}
                with self.subTest(path=path,op=op),self.assertRaises(LabError):g.call({'operation':op,'arguments':args})
        (self.root/'strategies/link.py').symlink_to(self.root/'tasks/test.json')
        with self.assertRaises(LabError):g.call({'operation':'read_file','arguments':{'path':'strategies/link.py'}})
        with self.assertRaises(LabError):g.call({'operation':'shell','arguments':{'command':'echo bad'}})
        with self.assertRaises(LabError):g.call({'operation':'read_run','arguments':{},'role':'developer'})
        with self.assertRaises(LabError):self.p.dispatch('test','read_run',run_id='another-task-run')
        with self.assertRaises(LabError):self.p.dispatch('test','start_paper_trading')

    def test_data_scope_and_field_refusals(self):
        for request in ({'symbol':'OTHER'},{'start':'2023-01-01'},{'end':'2025-01-01'},{'frequency':'1m'},{'fields':['future_return']},{'price_type':'qfq'}):
            with self.subTest(request=request),self.assertRaises(LabError):self.p.dispatch('test','inspect_data',**request)
        self.assertEqual(self.p.dispatch('test','inspect_data')['rows'],6)

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "可选 macOS 沙箱环境不可用")
    def test_load_time_read_denied_and_account_file_write_denied(self):
        self.config["execution_mode"]="seatbelt"
        self.p.create_task("strict",self.config)
        self.run_code=lambda request_id="one",source=HOLD,operation="run_backtest",**kw: self.p.dispatch("strict",operation,request_id=request_id,source=source,**kw)
        secret=self.root/'data'/'reserved.json';secret.write_text('FAKE_SECRET_ONLY')
        source=f'open({str(secret)!r}).read()\n'+HOLD
        result=self.run_code(source=source)
        self.assertEqual(result['record']['status'],'failed')
        self.assertIn('PermissionError',result['outcome']['error'])
        self.assertNotIn('FAKE_SECRET_ONLY',json.dumps(result))
        target=self.root/'tasks'/'test.json';before=target.read_text()
        source=f'open({str(target)!r},"w").write("bad")\n'+HOLD
        result=self.run_code('write',source)
        self.assertEqual(result['record']['status'],'failed')
        self.assertEqual(read_json(target)['config'],json.loads(before)['config'])

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "可选 macOS 沙箱环境不可用")
    def test_strategy_cannot_read_future_analysis_cache_or_saved_source(self):
        self.config["execution_mode"]="seatbelt"
        self.p.create_task("strict",self.config)
        self.run_code=lambda request_id="one",source=HOLD,operation="run_backtest",**kw: self.p.dispatch("strict",operation,request_id=request_id,source=source,**kw)
        for index,relative in enumerate(('data/future.json','analyses/cache.json','notes/fake_credentials.txt')):
            path=self.root/relative;path.write_text('SENTINEL')
            result=self.run_code('deny'+str(index),f'def decide(h,s,p):\n open({str(path)!r}).read()\n return {{"target":1,"reason":"bad"}}')
            self.assertEqual(result['record']['status'],'failed')
            self.assertIn('PermissionError',result['outcome']['error'])
        result=self.run_code('selfwrite','open("source.py","w").write("bad")\n'+HOLD)
        self.assertEqual(result['record']['status'],'failed')

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "可选 macOS 沙箱环境不可用")
    def test_network_fork_spawn_and_session_escape_denied(self):
        self.config["execution_mode"]="seatbelt"
        self.p.create_task("strict",self.config)
        self.run_code=lambda request_id="one",source=HOLD,operation="run_backtest",**kw: self.p.dispatch("strict",operation,request_id=request_id,source=source,**kw)
        tests={
            'network':'import socket\nsocket.create_connection(("127.0.0.1",9),timeout=1)',
            'fork':'import os\nos.fork()',
            'spawn':'import subprocess\nsubprocess.run(["/bin/echo","bad"],check=True)',
            'setsid':'import os\nos.setsid()',
            'setpgid':'import os\nos.setpgid(0,os.getppid())',
        }
        for name,code in tests.items():
            with self.subTest(name=name):
                result=self.run_code(name,code+'\n'+HOLD)
                self.assertEqual(result['record']['status'],'failed',result)
                self.assertIn('PermissionError',result['outcome']['error'])

    def test_timeout_kills_worker_no_background_child(self):
        self.config['limits']['seconds']=.7
        self.p.create_task('short',self.config)
        result=self.p.dispatch('short','run_backtest',request_id='loop',source='while True: pass')
        self.assertEqual(result['record']['status'],'failed')
        self.assertIn('超时',result['outcome']['error'])
        live=subprocess.run(['/bin/ps','-axo','pid=,command='],capture_output=True,text=True,check=True).stdout
        self.assertFalse(any(result['record']['run_id'] in x and ('worker.py' in x or 'runner_entry.py' in x) for x in live.splitlines()))

    def test_stdout_and_artifact_limits_and_memory_threshold(self):
        for req,source,op in [
            ('flood','print("x"*300000)\n'+HOLD,'run_backtest'),
            ('artifact','def analyze(d,p,o):\n open(o+"/large.txt","w").write("x"*300000)\n return {}','run_analysis'),
            ('memory','import time\nx=bytearray(160*1024*1024)\ntime.sleep(2)\n'+HOLD,'run_backtest')]:
            with self.subTest(req=req):
                result=self.run_code(req,source,op)
                self.assertEqual(result['record']['status'],'failed',result)
        result=self.run_code('memory2','import time\nx=bytearray(160*1024*1024)\ntime.sleep(2)\n'+HOLD)
        self.assertIn('内存',result['outcome']['error'])

    def test_large_input_does_not_block_memory_monitor(self):
        code='import time\nx=bytearray(160*1024*1024)\ntime.sleep(10)\n'+HOLD
        began=time.monotonic()
        with Worker(code,'strategy',self.config['limits'],self.root) as worker:
            with self.assertRaisesRegex(LabError,'内存'):
                worker.decide([{'blob':'x'*200000}],{}, {})
        self.assertLess(time.monotonic()-began,3)

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").exists(), "可选 macOS 沙箱环境不可用")
    def test_signal_to_supervisor_denied(self):
        self.config["execution_mode"]="seatbelt"
        self.p.create_task("strict",self.config)
        self.run_code=lambda request_id="one",source=HOLD,operation="run_backtest",**kw: self.p.dispatch("strict",operation,request_id=request_id,source=source,**kw)
        result=self.run_code(source='import os, signal\nos.kill(os.getppid(), signal.SIGTERM)\n'+HOLD)
        self.assertEqual(result['record']['status'],'failed')
        self.assertIn('PermissionError',result['outcome']['error'])

    def test_platform_change_is_not_silently_comparable(self):
        from core.research import platform_version
        a=self.run_code()
        altered=platform_version();altered['sources']['core/account.py']+='\n# version change test\n';altered['sha256']=digest(altered['sources'])
        with patch('core.research.platform_version',return_value=altered):b=self.run_code('changed')
        compared=self.p.dispatch('test','compare_runs',run_ids=[a['record']['run_id'],b['record']['run_id']])
        self.assertFalse(compared['comparable'])
        self.assertEqual(compared['differences'],['platform_version'])

    def test_analysis_artifacts_separate_from_account_and_symlinks_denied(self):
        source='from pathlib import Path\ndef analyze(d,p,o):\n Path(o+"/table.csv").write_text("x,y\\n1,2\\n")\n return {"claimed_return":999}'
        result=self.run_code('analysis',source,'run_analysis')
        self.assertEqual(result['record']['status'],'completed',result['outcome'])
        r=result['outcome']['result']
        self.assertIn('非平台账户',r['label']);self.assertNotIn('metrics',r)
        self.assertIn('table.csv',r['artifacts'])
        symlink='import os\ndef analyze(d,p,o):\n os.symlink("/etc/passwd",o+"/leak.txt")\n return {}'
        result=self.run_code('symlink',symlink,'run_analysis')
        self.assertEqual(result['record']['status'],'failed')

    def test_crash_recovery_keeps_interrupted_usage(self):
        result=self.run_code()
        path=self.root/'tasks/test.json';state=read_json(path)
        state['runs'][0]['status']='running';state['runs'][0].pop('charged_seconds')
        atomic_json(path,state)
        restored=Platform(self.root).dispatch('test','read_run')
        self.assertEqual(restored['runs'][0]['status'],'interrupted')
        self.assertEqual(restored['used']['seconds'],5)
        self.assertEqual(restored['used']['checks'],1)
        again=self.run_code()
        self.assertEqual(again['record']['status'],'interrupted')

    def test_result_tampering_detected_and_platform_snapshot_kept(self):
        result=self.run_code();r=self.root/'runs'/result['record']['run_id']
        self.assertTrue((self.root/'artifacts/platform'/result['input']['platform']['sha256']/'core/account.py').exists())
        self.assertFalse((r/'platform').exists())
        outcome=read_json(r/'outcome.json');outcome['result']['metrics']['final_equity']='999999'
        atomic_json(r/'outcome.json',outcome)
        with self.assertRaises(LabError):self.p.dispatch('test','read_run',run_id=result['record']['run_id'])

    def test_global_single_writer_without_cumulative_time_limit(self):
        with self.p.lock():
            self.assertEqual(Platform(self.root).dispatch('test','read_run')['used']['checks'],0)
            with self.assertRaises(LabError):self.run_code()
        self.config['budget']['total_seconds']=1
        self.p.create_task('notime',self.config)
        out=self.p.dispatch('notime','run_backtest',request_id='x',source=HOLD)
        self.assertEqual(out['record']['status'],'completed',out['outcome'])
        self.assertEqual(self.p.dispatch('notime','read_run')['used']['checks'],1)

    def test_caller_killed_supervisor_keeps_lock_and_times_out(self):
        self.config['limits']['seconds']=1.5
        self.p.create_task('crash',self.config)
        code='import sys;sys.path.insert(0,sys.argv[1]);from core.research import Platform;Platform(sys.argv[2]).dispatch("crash","run_backtest",request_id="crash",source="import time\\ntime.sleep(30)")'
        caller=subprocess.Popen([sys.executable,'-I','-S','-B','-c',code,str(ROOT),str(self.root)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        deadline=time.monotonic()+3
        run_id=None
        while time.monotonic()<deadline:
            state=read_json(self.root/'tasks/crash.json')
            if state['runs']:
                run_id=state['runs'][0]['run_id']
                if list((self.root/'runs'/run_id/'scratch').glob('worker-*/worker.py')):break
            time.sleep(.02)
        self.assertIsNotNone(run_id)
        caller.kill();caller.wait()
        self.assertEqual(Platform(self.root).dispatch('crash','read_run')['runs'][0]['status'],'running')
        time.sleep(1.8)
        restored=Platform(self.root).dispatch('crash','read_run')
        self.assertEqual(restored['runs'][0]['status'],'interrupted')
        self.assertEqual(restored['used']['seconds'],1.5)
        self.assertEqual(restored['used']['checks'],1)
        live=subprocess.run(['/bin/ps','-axo','command='],capture_output=True,text=True,check=True).stdout
        self.assertFalse(any(run_id in x and ('worker.py' in x or 'runner_entry.py' in x) for x in live.splitlines()))


if __name__=='__main__':unittest.main()

from pathlib import Path
import json,hashlib,shutil,tempfile
from core import records,workspace
from core.research import Platform,REVIEW_OPERATIONS
from core.gateway import ResearchGateway
from core.review import HOLD
from core.review_plan import CHECKS
root=Path('.').resolve()
baseline=json.loads(Path('/tmp/quant-stage3-enable-baseline.json').read_text())
tmp=Path(tempfile.mkdtemp(prefix='quant-stage3-a9007-copy-'))
for name in baseline:
    target=tmp/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(root/name,target)
p=Platform(tmp);old=p.state('A-9007');before=p.summary(old)['used']
p.enable_stage3('A-9007','工程副本验证用户要求的入口开放')
assert p.state('A-9007')['config']==old['config']
assert p.state('A-9007')['config_hash']==old['config_hash']
assert REVIEW_OPERATIONS <= set(ResearchGateway(tmp,'A-9007').session()['tools'])
walk=p.dispatch('A-9007','walk_forward',request_id='engineering-walk',experiment_id='E-007',source=HOLD,
    params_grid=[{}],start='2024-01-01',end='2024-03-29',train_months=1,test_months=1,step_months=1,
    expanding=True,selection_metric='return',seed=0)
assert walk['record']['status']=='completed',walk
candidate=p.dispatch('A-9007','run_backtest',request_id='engineering-candidate',experiment_id='E-008',source=HOLD)
assert candidate['record']['status']=='completed',candidate
sent=p.dispatch('A-9007','submit_review',request_id='engineering-submit',
    candidates=[{'run_id':candidate['record']['run_id'],'reason':'验证公开入口能够实际执行检查，不作策略采用结论'}],
    history={'complete':False,'analysis':[],'external':[]})
auto=sent['automatic_review'];check=auto['inspection']['result']
assert auto['inspection']['record']['status']=='completed',auto
assert auto['status']=='deferred',auto
assert set(check['checks'])==set(CHECKS)
assert 'historical_availability' in check['blockers']
assert '未事先配置采用条件' in check['blockers']
assert not p.state('A-9007').get('releases')
assert Platform(tmp).dispatch('A-9007','read_review',request_id='engineering-submit')==sent
for rec in old['runs']:records.verify_run(workspace.run_directory(tmp,old,rec),rec,root=tmp)
for name,sha in baseline.items():assert hashlib.sha256((root/name).read_bytes()).hexdigest()==sha,name
result={'workspace':str(tmp),'formal_research_modified':False,'old_runs_verified':len(old['runs']),
 'base_config_unchanged':True,'base_config_hash':old['config_hash'],'before_used':before,
 'after_used':p.summary(p.state('A-9007'))['used'],'walk_forward_status':walk['result']['status'],
 'walk_forward_windows':len(walk['result']['windows']),'review_status':auto['status'],'review_blockers':check['blockers'],
 'review_checks':{k:v['status'] for k,v in check['checks'].items()},'freeze_authorized':check['policy']['freeze_authorized'],
 'adoption_conditions':check['policy']['conditions'],'release_created':False,
 'platform_source_sha256':records.platform_version()['sha256']}
Path('/tmp/quant-stage3-enable-copy-proof.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
print(json.dumps(result,ensure_ascii=False,indent=2))

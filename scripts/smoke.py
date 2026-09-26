#!/usr/bin/env python3
"""Explicit, paid/subscription smoke. Never invoked by pytest or the demo."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scratch import fresh_home

root=fresh_home()
root.mkdir(parents=True,mode=0o700)
config=root/'config'; config.mkdir()
(config/'PERSONAL.md').write_text('Fictional smoke owner. Work only in the scratch project. Never send messages.\n')
os.environ['AGENTBUS_CONFIG_HOME']=str(config)
os.environ['AGENTBUS_DEPTH']='0'
os.environ['AGENTBUS_MAX_GLOBAL']='1'
os.environ['AGENTBUS_MAX_CODEX']='1'
os.environ['AGENTBUS_MAX_CLAUDE']='1'
os.environ['AGENTBUS_JOB_TIMEOUT']='600'
repo=root/'repo';repo.mkdir()
(repo/'calc.py').write_text('def add(a, b):\n    return a - b\n')
(repo/'test_calc.py').write_text('from calc import add\nassert add(2, 3) == 5\nassert add(-1, 1) == 0\nprint("2 assertions passed")\n')
(repo/'.gitignore').write_text('__pycache__/\n')
for args in (['init','-q','-b','master'],['add','.'],['-c','user.name=Smoke','-c','user.email=smoke@example.invalid','commit','-qm','Plant addition bug']):
    subprocess.run(['git',*args],cwd=repo,check=True)
baseline=subprocess.run([sys.executable,'test_calc.py'],cwd=repo,capture_output=True,text=True)
from agentbus_core import service as bus
from agentbus_core.security import scrub
records={'baseline_exit_code':baseline.returncode,'delegates':[]}
def wait(jid):
    while True:
        result=bus.job_result(jid,50)
        if result['status'] not in {'queued','running','testing','cancelling'}: return result
        print('Still running:',result['agent'],result['status'],flush=True)
def public(r):
    return {k:r.get(k) for k in ['job_id','agent','model','effort','status','exit_code','duration_s','answer','usage','cost_usd_equiv','tests','diffstat']}
for agent,model,answer in [('codex','gpt-5.6-luna','CODEX_SMOKE_OK'),('claude','haiku','CLAUDE_SMOKE_OK')]:
    job=bus.delegate(agent,'Reply with exactly '+answer+'. Do not use any tools.',str(repo),model=model,effort='low')
    result=wait(job['job_id'])
    records['delegates'].append(public(result))
    print(scrub(json.dumps(public(result))),flush=True)
    (root/'results.json').write_text(json.dumps(records,indent=2))
f=bus.fanout('Fix the one-line bug in calc.py: add(a, b) currently subtracts. Change only that return line to add. Do not modify tests or add dependencies. Leave changes uncommitted. Finish with one sentence.',
    [{'agent':'codex','model':'gpt-5.6-luna','effort':'low'},{'agent':'claude','model':'haiku','effort':'low'}],str(repo),f'{sys.executable} test_calc.py')
records['fanout_id']=f['fanout_id'];records['candidates']=[]
for jid in f['jobs']:
    result=wait(jid)
    records['candidates'].append(public(result))
    print(scrub(json.dumps(public(result))),flush=True)
    (root/'results.json').write_text(json.dumps(records,indent=2))
for n,result in enumerate(records['candidates'],1):
    if result['status']=='done' and result['tests']['status']=='pass':
        records['pick']=bus.pick(f['fanout_id'],n)
        records['discard']=bus.discard(f['fanout_id'])
        break
(root/'results.json').write_text(json.dumps(records,indent=2))
print('Real smoke finished; results saved in the scratch workspace.',flush=True)

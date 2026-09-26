#!/usr/bin/env python3
"""Populate ONLY a new scratch AGENTBUS_HOME with fictional harness jobs.
Run with this repository's venv. No real coding CLI or private config is used.

HOME must also point into the scratch tree, so every path the cockpit shows is a
neutral ~/projects/demo or ~/agentbus path. See the README for the exact commands.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scratch import fresh_home, inside

root=fresh_home()
if not inside(Path.home()):
    raise SystemExit('Run the demo with HOME set inside the scratch root as well.')
root.mkdir(parents=True,mode=0o700)
(root/'DEMO').write_text('Fictional local jobs; no real account usage.\n')
config=Path(os.environ.get('AGENTBUS_CONFIG_HOME') or Path.home()/'.config/agentbus').resolve()
if not inside(config):
    raise SystemExit('AGENTBUS_CONFIG_HOME must be inside the scratch root.')
config.mkdir(parents=True)
os.environ['AGENTBUS_CONFIG_HOME']=str(config)
os.environ['AGENTBUS_DEPTH']='0'
(config/'PERSONAL.md').write_text('Owner: Mira, a fictional developer. Keep changes local.\n')
repo=Path.home()/'projects'/'demo'
repo.mkdir(parents=True)
(repo/'counter.py').write_text('def next_count(value):\n    return value - 1\n')
(repo/'test_counter.py').write_text('from counter import next_count\nassert next_count(2) == 3\n')
(repo/'.gitignore').write_text('__pycache__/\n')
for args in (['init','-q','-b','master'],['add','.'],['-c','user.name=Demo','-c','user.email=demo@example.invalid','commit','-qm','Plant example counter bug']):
    subprocess.run(['git',*args],cwd=repo,check=True)
(config/'orgmap.yaml').write_text('projects:\n  - name: Counter service\n    path: ~/projects/demo\n    stack: Python\n    test_command: python test_counter.py\n    owner_notes: Fictional demo project\n    do_not_touch: [production/]\nglobal_rules:\n  - Keep work local until reviewed.\n')
fake=root/'fake-bin'
fake.mkdir()
source=r'''
import json,sys,time
from pathlib import Path
prompt=sys.stdin.read()
agent=Path(sys.argv[0]).name
if any(text in prompt for text in ['Review cancellation', 'Inspect the project', 'Check queue fairness', 'Review the continuation', 'Check snapshot handling']):
    for i in range(180):
        print(json.dumps({'type':'progress','message':'Reviewing local fixture','step':i+1}),flush=True)
        time.sleep(1)
else:
    time.sleep(.3)
if 'counter bug' in prompt:
    Path('counter.py').write_text('def next_count(value):\n    return value + 1\n')
answer='Reviewed the fixture. The counter now advances by one. The local assertion passes.' if 'counter bug' in prompt else 'Review complete. The fictional fixture is ready for a human to inspect.'
if agent=='codex':
    Path(sys.argv[sys.argv.index('-o')+1]).write_text(answer)
    print(json.dumps({'type':'turn.completed','usage':{'input_tokens':1260,'output_tokens':184}}))
else:
    print(json.dumps({'result':answer,'usage':{'input_tokens':940,'output_tokens':126},'total_cost_usd':.0026}))
if 'Check the retry boundary' in prompt:
    print('Fixture exits nonzero to demonstrate a failed job.')
    sys.exit(1)
'''
for name in ('codex','claude'):
    p=fake/name
    p.write_text('#!'+sys.executable+'\n'+source)
    p.chmod(0o755)
os.environ['PATH']=str(fake)+':'+os.environ['PATH']
from agentbus_core import service as bus
from agentbus_core import storage as s
bus.board_post('Done: isolated candidate changes and ran the counter assertion.\nNext: compare both candidates, then pick a branch.\nFiles: counter.py and test_counter.py.','Mira','Counter service')
f=bus.fanout('Fix the counter bug and explain the smallest change.',[{'agent':'codex','model':'gpt-5.6-luna','effort':'low'},{'agent':'claude','model':'haiku','effort':'low'}],str(repo),f'{sys.executable} test_counter.py')
for jid in f['jobs']:
    bus.job_result(jid,10)
failed=bus.delegate('codex','Check the retry boundary.',str(repo),model='gpt-5.6-luna',effort='low')
bus.job_result(failed['job_id'],10)
active=[]
for agent,task in [('codex','Review cancellation during worker startup'),('claude','Inspect the project boundaries'),('codex','Check queue fairness across harnesses'),('claude','Review the continuation packet'),('codex','Check snapshot handling for new files')]:
    active.append(bus.delegate(agent,task,str(repo),model='haiku' if agent=='claude' else 'gpt-5.6-luna',effort='low')['job_id'])
(root/'demo-ids.json').write_text(json.dumps({'fanout':f['fanout_id'],'job':f['jobs'][0],'active':active}))
print('Fictional demo ready. Start serve with the same HOME, AGENTBUS_HOME and AGENTBUS_CONFIG_HOME.')

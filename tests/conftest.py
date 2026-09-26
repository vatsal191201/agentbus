import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentbus_core import service as bus, storage as s

FAKE = r'''
import json, os, sys, time
from pathlib import Path
prompt = sys.stdin.read()
a = Path(sys.argv[0]).name
args = sys.argv[1:]
assert not any(k in os.environ for k in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','CODEX_API_KEY','ANTHROPIC_AUTH_TOKEN'))
assert not any(k in os.environ for k in os.environ.get('FAKE_FORBIDDEN','').split(',') if k)
assert os.environ['AGENTBUS_DEPTH'] == '1'
print(json.dumps({'event':'start','agent':a}), flush=True)
time.sleep(float(os.environ.get('FAKE_SLEEP','0.05')))
if os.environ.get('FAKE_EDIT') == '1':
    Path('calc.py').write_text('def add(a, b):\n    return a + b\n')
    Path('new file.txt').write_text('created by ' + a + '\n')
answer = 'fake ' + a + ' completed'
if a == 'codex':
    Path(args[args.index('-o')+1]).write_text(answer)
    print(json.dumps({'type':'turn.completed','usage':{'input_tokens':23,'cached_input_tokens':7,'output_tokens':11}}))
else:
    print(json.dumps({'result':answer,'usage':{'input_tokens':13,'output_tokens':9,'cache_read_input_tokens':5},'total_cost_usd':0.003,'is_error':False}))
sys.exit(int(os.environ.get('FAKE_EXIT','0')))
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    config = tmp_path / 'config'
    config.mkdir()
    (config / 'PERSONAL.md').write_text('Fictional owner. Keep private.')
    monkeypatch.setenv('AGENTBUS_HOME', str(root))
    monkeypatch.setenv('AGENTBUS_CONFIG_HOME', str(config))
    monkeypatch.setenv('AGENTBUS_DEPTH', '0')
    monkeypatch.setenv('AGENTBUS_JOB_TIMEOUT', '10')
    monkeypatch.setenv('AGENTBUS_TEST_TIMEOUT', '2')
    for name, limit in [('CLAUDE','1'),('CODEX','2'),('GLOBAL','3')]:
        monkeypatch.setenv('AGENTBUS_MAX_' + name, limit)
    for key, value in {'ROOT':root,'JOBS':root/'jobs','WORKTREES':root/'worktrees',
                       'FANOUTS':root/'fanouts','BOARD':root/'board.jsonl','CONFIG':config}.items():
        monkeypatch.setattr(s, key, value)
    bins = tmp_path / 'bin'
    bins.mkdir()
    for name in ('codex','claude'):
        exe = bins / name
        exe.write_text('#!' + sys.executable + '\n' + FAKE)
        exe.chmod(0o755)
    monkeypatch.setenv('PATH', str(bins) + ':' + os.environ['PATH'])
    repo = tmp_path / 'repo'
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=repo, text=True).strip()
    git('init', '-q', '-b', 'master')
    git('config', 'user.name', 'Test owner')
    git('config', 'user.email', 'test@example.invalid')
    (repo / 'calc.py').write_text('def add(a, b):\n    return a - b\n')
    (repo / '.gitignore').write_text('__pycache__/\n')
    git('add', '.')
    git('commit', '-qm', 'fixture')
    yield repo, git
    for row in s.metas():
        if row.get('status') in s.ACTIVE:
            bus.job_cancel(row['job_id'])
    end = time.time() + 5
    while time.time() < end and any(s.alive(r) for r in s.metas()):
        time.sleep(.05)
    for row in s.metas():
        s.signal_owned(row, sig=9)
        s.signal_owned(row, 'child', sig=9)


def wait(job_id):
    result = bus.job_result(job_id, 10)
    assert result['status'] not in s.ACTIVE, result
    return result

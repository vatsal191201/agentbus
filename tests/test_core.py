import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agentbus_core import gitops, harness, service as bus, storage as s
from conftest import wait


def test_delegate_compatibility_and_usage(env, monkeypatch):
    repo, git = env
    for key in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','CODEX_API_KEY','ANTHROPIC_AUTH_TOKEN'):
        monkeypatch.setenv(key, 'synthetic-test-value')
    for agent in ('codex', 'claude'):
        out = bus.delegate(agent, 'read this', str(repo), effort='low')
        assert out['branch'] is None
        r = wait(out['job_id'])
        assert r['status'] == 'done'
        assert r['answer'] == f'fake {agent} completed'
        assert r['usage']['input_tokens'] > 0
        assert r['cost_usd_equiv'] == (.003 if agent == 'claude' else None)
        assert r['exit_code'] == 0 and r['duration_s'] > 0
        assert r['tests']['status'] == 'not run'


def test_fanout_pick_and_discard_preserve_checkout(env, monkeypatch):
    repo, git = env
    monkeypatch.setenv('FAKE_EDIT','1')
    (repo/'private-untracked').write_text('must stay')
    (repo/'calc.py').write_text('user uncommitted edit\n')
    before = git('status','--porcelain')
    head = git('rev-parse','HEAD')
    f = bus.fanout('fix it', [{'agent':'codex'},{'agent':'claude'}], str(repo),
                   f'{sys.executable} -c "from calc import add; assert add(1,2)==3"')
    assert len(f['jobs']) == 2
    for jid in f['jobs']:
        r = wait(jid)
        assert r['tests']['status'] == 'pass'
        assert r['diffstat'] == {'files':2,'added':2,'removed':1}
    comp = bus.compare(f['fanout_id'])
    assert len(comp['candidates']) == 2
    assert 'not reported' in comp['table']
    assert '+    return a + b' in comp['candidates'][0]['diff_preview']
    winner = bus.pick(f['fanout_id'],1)
    assert git('status','--porcelain') == before
    assert git('rev-parse','HEAD') == head
    assert git('branch','--show-current') == 'master'
    assert git('show',winner['branch'] + ':new file.txt') == 'created by codex'
    assert git('log','-1','--format=%an',winner['branch']) == 'agentbus'
    assert bus.pick(f['fanout_id'],1) == winner
    with pytest.raises(ValueError):
        bus.pick(f['fanout_id'],2)
    assert bus.discard(f['fanout_id'])['removed'] == [2]
    assert Path(bus.result(f['jobs'][0])['run_dir']).exists()
    assert not Path(bus.result(f['jobs'][1])['run_dir']).exists()
    assert bus.discard(f['fanout_id'])['removed'] == []
    assert bus.compare(f['fanout_id'])['candidates'][1]['discarded']


def test_pick_rejects_external_edits(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_EDIT','1')
    f = bus.fanout('fix',[{'agent':'codex'}],str(repo))
    r = wait(f['jobs'][0])
    (Path(r['run_dir'])/'extra').write_text('not reviewed')
    with pytest.raises(ValueError, match='changed since completion'):
        bus.pick(f['fanout_id'],1)


def test_continuation_same_worktree_and_handoff(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_EDIT','1')
    bus.board_post('check edge cases','codex',repo.name)
    one = bus.delegate('codex','fix addition',str(repo),mode='write')
    r = wait(one['job_id'])
    two = bus.continue_job(one['job_id'],'review result',agent='claude',model='haiku',effort='low')
    assert two['run_dir'] == one['run_dir']
    assert two['parent_job'] == one['job_id']
    assert two['thread_id'] == one['job_id']
    packet = (s.job_dir(two['job_id'])/'prompt.md').read_text()
    for part in ('fix addition','fake codex completed','calc.py','check edge cases','+    return a + b'):
        assert part in packet
    wait(two['job_id'])
    assert 'already continued' in bus.continue_job(one['job_id'],'again')['error']
    assert bus.job_list()[0]['parent_job'] == one['job_id']


def test_compare_follows_continuation_and_freezes_pick(env, monkeypatch):
    repo, _ = env
    f = bus.fanout('fix',[{'agent':'codex'}],str(repo))
    wait(f['jobs'][0])
    nxt = bus.continue_job(f['jobs'][0],'review',agent='claude')
    wait(nxt['job_id'])
    assert bus.compare(f['fanout_id'])['candidates'][0]['job_id'] == nxt['job_id']
    bus.pick(f['fanout_id'],1)
    assert 'frozen' in bus.continue_job(nxt['job_id'],'again')['error']


def test_caps_and_queue_across_processes(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP','0.55')
    code = "from agentbus_core.service import delegate; import json,sys; print(json.dumps(delegate(sys.argv[1],'read',sys.argv[2])))"
    agents = ['claude','claude','codex','codex','codex','claude']
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = list(pool.map(lambda a: json.loads(subprocess.check_output(
            [sys.executable,'-c',code,a,str(repo)],text=True)),agents))
    assert all('job_id' in j for j in jobs)
    results = [wait(j['job_id']) for j in jobs]
    for row in results:
        at = row['started_epoch'] + .01
        active = [r for r in results if r['started_epoch'] <= at < r['finished_epoch']]
        assert len(active) <= 3
        assert sum(r['agent']=='claude' for r in active) <= 1
        assert sum(r['agent']=='codex' for r in active) <= 2
    assert any(r['started_epoch']-r['created_epoch'] > .5 for r in results)


def test_env_cap_override(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('AGENTBUS_MAX_GLOBAL','1')
    monkeypatch.setenv('FAKE_SLEEP','.2')
    jobs = [bus.delegate(a,'read',str(repo)) for a in ['codex','claude','codex']]
    rows = sorted([wait(j['job_id']) for j in jobs],key=lambda r:r['started_epoch'])
    assert all(a['finished_epoch'] <= b['started_epoch'] for a,b in zip(rows,rows[1:]))


def test_cancel_queued_and_running(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP','8')
    first = bus.delegate('claude','read',str(repo))
    second = bus.delegate('claude','read',str(repo))
    deadline = time.time()+5
    while bus.result(first['job_id'])['status']=='queued' and time.time()<deadline:
        time.sleep(.05)
    assert bus.result(second['job_id'])['status']=='queued'
    for job in [second, first]:
        bus.job_cancel(job['job_id'])
        assert wait(job['job_id'])['status']=='cancelled'
    assert not (s.job_dir(second['job_id'])/'output.log').exists()


@pytest.mark.parametrize('test_cmd,expected', [('exit 3','fail'), ('sleep 3','timeout')])
def test_test_failure_and_timeout(env, test_cmd, expected):
    repo, _ = env
    f = bus.fanout('read',[{'agent':'codex'}],str(repo),test_cmd,mode='read')
    result = wait(f['jobs'][0])
    assert result['tests']['status'] == expected
    assert result['tests']['exit_code'] != 0
    assert result['status'] == 'done'  # harness status and tests are separate facts


def test_harness_failure(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_EXIT','7')
    r = wait(bus.delegate('codex','read',str(repo))['job_id'])
    assert r['status']=='failed' and r['exit_code']==7


def test_harness_timeout(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP','3')
    monkeypatch.setenv('AGENTBUS_JOB_TIMEOUT','.2')
    r = wait(bus.delegate('codex','read',str(repo))['job_id'])
    assert r['status']=='failed' and r['timed_out']


@pytest.mark.parametrize('value', ['../etc/passwd','aa/../bb','', 'f'*12+'/meta.json','x'*12])
def test_id_traversal(env,value):
    with pytest.raises(ValueError):
        bus.job_result(value,0)
    with pytest.raises(ValueError):
        bus.compare(value)


def test_guard_validation_and_all_or_nothing_specs(env, monkeypatch):
    repo, _ = env
    assert 'error' in bus.fanout('t',[{'agent':'codex'},{'agent':'wrong'}],str(repo))
    assert not s.metas()
    assert 'error' in bus.delegate('codex','t',str(repo),model='wrong')
    monkeypatch.setenv('AGENTBUS_DEPTH','1')
    assert 'depth limit' in bus.delegate('claude','t',str(repo))['error']
    assert 'depth limit' in bus.fanout('t',[{'agent':'codex'}],str(repo))['error']


def test_active_pick_discard_continue_refused(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP','2')
    f = bus.fanout('t',[{'agent':'codex'}],str(repo))
    with pytest.raises(ValueError): bus.pick(f['fanout_id'],1)
    with pytest.raises(ValueError): bus.discard(f['fanout_id'])
    assert 'error' in bus.continue_job(f['jobs'][0],'t')


def test_board_and_personal(env):
    assert 'Fictional owner' in bus.personal_context()
    bus.board_post('one','test','alpha')
    bus.board_post('two','test','beta')
    assert bus.board_read('ALPHA')[0]['note']=='one'
    assert len(bus.board_read())==2


def test_legacy_job_read(env):
    jid = 'a'*12
    jd = s.JOBS/jid
    jd.mkdir(parents=True)
    s.save(jd/'meta.json',{'job_id':jid,'agent':'codex','model':'gpt-5.6-luna','mode':'read',
                         'branch':None,'run_dir':'/tmp','started_epoch':time.time()-2})
    (jd/'answer.md').write_text('legacy answer')
    (jd/'exit_code').write_text('0')
    assert bus.job_result(jid,0)['answer']=='legacy answer'
    assert bus.job_list()[0]['status']=='done'
    from agentbus_core.web import jobs_data
    assert jobs_data()['counts']['done']==1


def test_fanout_base_pinned_if_checkout_moves(env,monkeypatch):
    repo,git=env
    original=bus._create
    calls=[]
    def moving(*args,**kwargs):
        result=original(*args,**kwargs)
        calls.append(result)
        if len(calls)==1:
            (repo/'later.txt').write_text('later user commit')
            git('add','.');git('commit','-qm','later change')
        return result
    monkeypatch.setattr(bus,'_create',moving)
    f=bus.fanout('read',[{'agent':'codex'},{'agent':'claude'}],str(repo))
    rows=[wait(jid) for jid in f['jobs']]
    assert rows[0]['base_commit']==rows[1]['base_commit']==f['base_commit']
    assert not (Path(rows[1]['run_dir'])/'later.txt').exists()


def test_creation_rolls_back_worktree(env,monkeypatch):
    repo,git=env
    def fail(*args): raise ValueError('prompt failed')
    monkeypatch.setattr(bus,'_wrap',fail)
    assert 'error' in bus.delegate('codex','read',str(repo),mode='write')
    assert not s.metas()
    assert len(git('worktree','list','--porcelain').split('worktree '))==2
    assert not list(s.WORKTREES.iterdir())


def test_personal_private_precedence_and_legacy_fallback(env):
    (s.ROOT/'PERSONAL.md').parent.mkdir(exist_ok=True)
    (s.ROOT/'PERSONAL.md').write_text('legacy private text')
    assert 'Fictional owner' in bus.personal_context()
    (s.CONFIG/'PERSONAL.md').unlink()
    assert bus.personal_context()=='legacy private text'


def test_legacy_active_counts_toward_cap_and_can_cancel(env,monkeypatch):
    repo,_=env
    jid='b'*12
    jd=s.JOBS/jid;jd.mkdir(parents=True)
    proc=subprocess.Popen(['bash','-c','sleep 8; true'],start_new_session=True,
                          env={**os.environ,'AB_OUT':str(jd/'output.log'),'AB_EXIT':str(jd/'exit_code')})
    try:
        s.save(jd/'meta.json',{'job_id':jid,'agent':'claude','model':'haiku','mode':'read',
            'branch':None,'run_dir':str(repo),'started_epoch':time.time(),'pid':proc.pid})
        assert bus.job_result(jid,0)['status']=='running'
        new=bus.delegate('claude','read',str(repo))
        time.sleep(.3)
        assert bus.result(new['job_id'])['status']=='queued'
        assert bus.job_cancel(jid)['status']=='cancelled'
        proc.wait(timeout=3)
        assert wait(new['job_id'])['status']=='done'
        assert 'legacy' in bus.continue_job(jid,'continue')['error']
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid,9)
            proc.wait()

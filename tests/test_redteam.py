"""Regression tests for the v0.2 red-team review. Each test pins one finding."""
import base64
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agentbus_core import harness, service as bus, storage as s
from agentbus_core.security import LineScrubber, scrub
from agentbus_core.web import create_app
from conftest import wait

CODE = Path(__file__).resolve().parents[1]
SECRET_NAMES = ['VAULT_API_TOKEN', 'NOTION_API_TOKEN', 'GMAPS_KEY', 'GH_TOKEN', 'GITHUB_TOKEN',
                'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'PGPASSWORD', 'HF_TOKEN',
                'GOOGLE_APPLICATION_CREDENTIALS', 'CLAUDE_CODE_OAUTH_TOKEN']
ENCODED = base64.b64encode(b'OPENAI_API_KEY=sk-proj-' + b'q' * 40).decode()


@pytest.fixture
def client(env):
    app = create_app('redteam-token')
    with TestClient(app, base_url='http://127.0.0.1') as c:
        c.get('/?t=redteam-token')
        c.csrf = app.state.csrf
        yield c


# F1: credential-looking env vars must not reach any spawned process.
def test_secret_env_names_stripped_everywhere(env, monkeypatch):
    repo, _ = env
    for name in SECRET_NAMES:
        monkeypatch.setenv(name, 'synthetic-value-not-a-secret')
    monkeypatch.setenv('FAKE_FORBIDDEN', ','.join(SECRET_NAMES))
    spawned = harness.environment(1)
    assert not set(SECRET_NAMES) & set(spawned)
    check = 'for v in ' + ' '.join(SECRET_NAMES) + '; do [ -z "${!v}" ] || exit 9; done'
    one = bus.delegate('codex', 'read', str(repo))
    assert wait(one['job_id'])['status'] == 'done'
    f = bus.fanout('fix', [{'agent': 'claude'}], str(repo), check)
    first = wait(f['jobs'][0])
    assert first['status'] == 'done' and first['tests']['status'] == 'pass'
    nxt = bus.continue_job(f['jobs'][0], 'again', agent='codex')
    later = wait(nxt['job_id'])
    assert later['status'] == 'done' and later['tests']['status'] == 'pass'


def test_pass_env_allowlist(env, monkeypatch):
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'synthetic')
    monkeypatch.setenv('GH_TOKEN', 'synthetic')
    monkeypatch.setenv('AGENTBUS_PASS_ENV', 'CLAUDE_CODE_OAUTH_TOKEN')
    spawned = harness.environment(1)
    assert spawned['CLAUDE_CODE_OAUTH_TOKEN'] == 'synthetic'
    assert 'GH_TOKEN' not in spawned


# F2: a delegate that clears AGENTBUS_DEPTH (or points at another AGENTBUS_HOME)
# still cannot delegate, fan out, continue, pick or discard.
@pytest.mark.parametrize('call', [
    "delegate('codex','t',repo)",
    "fanout('t',[{'agent':'codex'}],repo)",
    "continue_job('a'*12,'t')",
])
def test_depth_guard_survives_cleared_env(env, call):
    repo, _ = env
    code = ('import json,sys; from agentbus_core.service import *; repo=sys.argv[1]; '
            f'print(json.dumps({call}))')
    child_env = {**os.environ, 'AGENTBUS_DEPTH': '0', 'PYTHONPATH': str(CODE)}
    # $0 of the wrapping shell mimics the worker supervisor's argv.
    out = subprocess.run(['bash', '-c', f'{sys.executable} -c "$1" "$2"; true',
                          'agentbus_core.worker', code, str(repo)],
                         env=child_env, capture_output=True, text=True, timeout=30)
    assert 'depth limit' in json.loads(out.stdout)['error']
    assert not s.metas()


def test_pick_and_discard_refused_for_delegates(env, monkeypatch):
    repo, _ = env
    f = bus.fanout('fix', [{'agent': 'codex'}], str(repo))
    wait(f['jobs'][0])
    monkeypatch.setenv('AGENTBUS_DEPTH', '1')
    for call in (lambda: bus.pick(f['fanout_id'], 1), lambda: bus.discard(f['fanout_id'])):
        with pytest.raises(ValueError, match='depth limit'):
            call()


# F3: discard and pick only touch the worktree/branch agentbus created for that candidate.
def test_discard_refuses_tampered_worktree_and_branch(env, tmp_path):
    repo, git = env
    f = bus.fanout('fix', [{'agent': 'codex'}, {'agent': 'claude'}], str(repo))
    for jid in f['jobs']:
        wait(jid)
    mine = tmp_path / 'user-worktree'
    git('worktree', 'add', '-q', '-b', 'user-feature', str(mine))
    (mine / 'unsaved.txt').write_text('uncommitted user work')
    jd = s.job_dir(f['jobs'][1])
    meta = s.read(jd / 'meta.json')
    meta.update(worktree=str(mine), branch='master')
    s.save(jd / 'meta.json', meta)
    with pytest.raises(ValueError, match='not created by agentbus'):
        bus.discard(f['fanout_id'])
    assert (mine / 'unsaved.txt').read_text() == 'uncommitted user work'
    assert git('rev-parse', '--verify', 'master')
    # Nothing was removed, not even the untampered candidate.
    assert Path(bus.result(f['jobs'][0])['worktree']).is_dir()
    with pytest.raises(ValueError, match='not created by agentbus'):
        bus.pick(f['fanout_id'], 2)


# F4: scrubber bypasses.
@pytest.mark.parametrize('sample,secret', [
    ('clone https://alice:hunter2hunter2@git.example.com/r.git', 'hunter2hunter2'),
    ('DATABASE_URL=postgres://app:S3cretPassw0rd@db.internal:5432/app', 'S3cretPassw0rd'),
    ('encoded: ' + ENCODED, ENCODED),
    ('Authorization: Basic ' + base64.b64encode(b'user:correct-horse-battery').decode(), 'dXNlcjpj'),
    ('gho_' + 'a' * 36, 'gho_' + 'a' * 36),
    ('ghs_' + 'b' * 36, 'ghs_' + 'b' * 36),
    ('ASIA' + 'B' * 16, 'ASIA' + 'B' * 16),
    ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.' + 'c' * 43, 'eyJzdWIiOiIxMjM0NTY3ODkwIn0'),
    ('AIza' + 'D' * 35, 'AIza' + 'D' * 35),
    ('sk_live_' + 'e' * 24, 'sk_live_' + 'e' * 24),
    ('hf_' + 'F' * 34, 'hf_' + 'F' * 34),
    ('npm_' + 'g' * 36, 'npm_' + 'g' * 36),
    ('xapp-1-A0-' + '1' * 20, '1' * 20),
    ('sk-\x1b[0m' + 'h' * 40, 'h' * 40),
    ('-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nQUFBQUFB\n-----END OPENSSH PRIVATE KEY-----',
     'b3BlbnNzaC1rZXktdjEAAAAA'),
    ('{"result":"-----BEGIN RSA PRIVATE KEY-----\\nMIIEpAIBAAKCAQEA\\n-----END RSA PRIVATE KEY-----"}',
     'MIIEpAIBAAKCAQEA'),
])
def test_scrubber_bypasses(sample, secret):
    assert secret not in scrub(sample)
    assert '[REDACTED' in scrub(sample)


def test_scrubber_keeps_ordinary_text_and_json():
    for text in ('see https://github.com/example/repo.git for details', 'hash 3f9a1c0d' * 3,
                 'label = "left—right"', 'user@example.com wrote a note'):
        assert scrub(text) == text
    raw = json.dumps({'result': 'key -----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY----- done'})
    assert json.loads(scrub(raw))['result'].endswith('done')


def test_line_scrubber_redacts_multiline_private_key():
    lines = ['before\n', '-----BEGIN EC PRIVATE KEY-----\n', 'MHcCAQEEIBase64Body\n',
             'MoreBody==\n', '-----END EC PRIVATE KEY-----\n', 'after\n']
    ls = LineScrubber()
    out = ''.join(ls(line) for line in lines)
    assert 'MHcCAQEEIBase64Body' not in out and 'MoreBody' not in out
    assert out.startswith('before\n') and out.endswith('after\n')


def test_test_log_scrubs_multiline_key(env):
    repo, _ = env
    cmd = "printf -- '-----BEGIN PRIVATE KEY-----\\nTESTKEYBODYLINE\\n-----END PRIVATE KEY-----\\n'"
    f = bus.fanout('read', [{'agent': 'codex'}], str(repo), cmd, mode='read')
    r = wait(f['jobs'][0])
    assert 'TESTKEYBODYLINE' not in r['tests']['output']
    assert 'TESTKEYBODYLINE' not in (s.job_dir(r['job_id']) / 'tests.log').read_text()


def test_board_author_and_topic_scrubbed(env):
    token = 'ghp_' + 'z' * 36
    posted = bus.board_post('note', token, token)['posted']
    assert token not in json.dumps(posted)
    assert token not in json.dumps(bus.board_read())


# F5: one unreadable record must not stop the queue or the cockpit.
def test_corrupt_and_foreign_records_are_skipped(client, env):
    repo, _ = env
    bad = s.JOBS / ('c' * 12)
    bad.mkdir(parents=True)
    (bad / 'meta.json').write_text('{truncated')
    foreign = s.JOBS / ('d' * 12)
    foreign.mkdir()
    s.save(foreign / 'meta.json', {'job_id': '../../elsewhere', 'agent': 'codex', 'status': 'done'})
    job = bus.delegate('codex', 'read', str(repo))
    assert wait(job['job_id'])['status'] == 'done'
    assert [j['job_id'] for j in bus.job_list()] == [job['job_id']]
    for path in ('/', '/usage', '/api/status', '/jobs/' + job['job_id']):
        assert client.get(path).status_code == 200


def test_compare_with_missing_job_record(client, env):
    repo, _ = env
    f = bus.fanout('fix', [{'agent': 'codex'}], str(repo))
    wait(f['jobs'][0])
    import shutil
    shutil.rmtree(s.JOBS / f['jobs'][0])
    with pytest.raises(ValueError, match='missing'):
        bus.compare(f['fanout_id'])
    assert client.get('/fanouts/' + f['fanout_id']).status_code == 404


# Caps: a burst of 10 concurrent requests across processes never exceeds 1/2/3.
def test_caps_hold_under_burst_of_ten(env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP', '0.4')
    code = ("from agentbus_core.service import delegate; import json,sys; "
            "print(json.dumps(delegate(sys.argv[1],'read',sys.argv[2])))")
    agents = ['claude', 'codex'] * 5
    with ThreadPoolExecutor(max_workers=10) as pool:
        jobs = list(pool.map(lambda a: json.loads(subprocess.check_output(
            [sys.executable, '-c', code, a, str(repo)], text=True)), agents))
    results = [bus.job_result(j['job_id'], 30) for j in jobs]
    assert all(r['status'] == 'done' for r in results)
    edges = sorted({r['started_epoch'] for r in results} | {r['finished_epoch'] for r in results})
    for t in edges:
        active = [r for r in results if r['started_epoch'] <= t + .001 < r['finished_epoch']]
        assert len(active) <= 3
        assert sum(r['agent'] == 'claude' for r in active) <= 1
        assert sum(r['agent'] == 'codex' for r in active) <= 2


# Delegates never receive MCP servers, so agentbus is unreachable through MCP.
def test_delegate_commands_have_no_mcp_servers(env):
    base = {'job_id': 'e' * 12, 'model': 'x', 'effort': 'low', 'run_dir': '/tmp'}
    for mode in ('read', 'write'):
        codex = harness.command({**base, 'agent': 'codex', 'mode': mode})
        assert '--ignore-user-config' in codex and 'mcp_servers={}' in codex
        claude = harness.command({**base, 'agent': 'claude', 'mode': mode})
        assert '--strict-mcp-config' in claude
        assert json.loads((s.ROOT / 'empty_mcp.json').read_text()) == {'mcpServers': {}}
        assert claude[claude.index('--setting-sources') + 1] == ''


# UI cannot supply test_cmd or start write/fanout jobs.
def test_ui_cannot_supply_test_command(client, env):
    repo, _ = env
    form = {'csrf': client.csrf, 'task': 'read', 'agent': 'codex', 'cwd': str(repo),
            'test_cmd': 'touch /tmp/agentbus-should-not-exist', 'mode': 'read'}
    assert client.post('/actions/read', data=form).status_code == 200
    job = bus.job_list()[0]
    assert job['test_cmd'] == '' and job['mode'] == 'read'
    assert client.post('/actions/fanout', data=form).status_code == 400
    wait(job['job_id'])


# Extra PATH entries come from configuration only.
def test_extra_path_is_configurable(env, monkeypatch):
    monkeypatch.delenv('AGENTBUS_EXTRA_PATH', raising=False)
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    assert harness.environment(1)['PATH'] == '/usr/bin:/bin'
    (s.CONFIG / 'extra_path').write_text('/opt/private/node/bin\n')
    assert harness.environment(1)['PATH'] == '/usr/bin:/bin:/opt/private/node/bin'
    monkeypatch.setenv('AGENTBUS_EXTRA_PATH', '/opt/a/bin:~/tools/bin')
    assert harness.environment(1)['PATH'] == f'/usr/bin:/bin:/opt/a/bin:{Path.home()}/tools/bin'

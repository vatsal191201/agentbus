"""Cockpit copy reflects real job state (owner spot checks, 26 Sep)."""
import re
import time

import pytest
from starlette.testclient import TestClient

from agentbus_core import service as bus, storage as s
from agentbus_core.web import create_app
from conftest import wait


@pytest.fixture
def client(env):
    app = create_app('labels-token')
    with TestClient(app, base_url='http://127.0.0.1') as c:
        c.get('/?t=labels-token')
        yield c


# Spot checks: honest sub-labels and a clear primary action.
def test_status_sublabels_and_action_label(client, env, monkeypatch):
    repo, _ = env
    monkeypatch.setenv('FAKE_SLEEP', '3')
    plain = bus.delegate('codex', 'plain read', str(repo))
    f = bus.fanout('tested', [{'agent': 'codex'}], str(repo), 'true', mode='read')
    deadline = time.time() + 5
    while bus.result(f['jobs'][0])['status'] != 'running' and time.time() < deadline:
        time.sleep(.05)
    page = client.get('/').text
    assert 'not run' not in page
    assert 'tests pending' in page and 'no tests' in page
    assert 'New read-only job' in page and 'Read job<' not in page
    detail = client.get('/jobs/' + f['jobs'][0]).text
    assert 'tests pending' in detail and 'not run' not in detail
    assert re.search(r'<dt>Exit code</dt><dd[^>]*>pending</dd>', detail)
    compare = client.get('/fanouts/' + f['fanout_id']).text
    assert 'tests pending' in compare and 'not run' not in compare
    bus.job_cancel(plain['job_id'])
    bus.job_cancel(f['jobs'][0])
    wait(plain['job_id'])
    wait(f['jobs'][0])
    jd = s.job_dir(plain['job_id'])
    meta = s.read(jd / 'meta.json')
    meta.update(status='lost', exit_code=None)
    s.save(jd / 'meta.json', meta)
    lost = client.get('/jobs/' + plain['job_id']).text
    assert '>None<' not in lost and 'not recorded' in lost

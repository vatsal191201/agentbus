import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agentbus_core import service as bus, storage as s
from agentbus_core.security import scrub
from agentbus_core.web import create_app, loopback_host
from conftest import wait


@pytest.fixture
def client(env):
    app=create_app('test-bootstrap-token')
    with TestClient(app,base_url='http://127.0.0.1') as c:
        c.get('/?t=test-bootstrap-token')
        c.csrf=app.state.csrf
        yield c


@pytest.mark.parametrize('sample', ['sk-'+'a'*40,'ghp_'+'b'*36,'github_pat_'+'c'*40,
    'xoxb-'+'1234567890-'*4,'AKIA'+'A'*16,'Bearer '+'d'*40,
    'token = '+ 'a'*64, 'password: "'+'Y'*40+'"', 'secret '+'Z'*32])
def test_scrubber(sample):
    output=scrub(sample)
    assert '[REDACTED]' in output
    assert sample not in output


def test_scrub_preserves_json():
    raw=json.dumps({'token':'A'*40,'answer':'sk-'+'a'*40})
    result=json.loads(scrub(raw))
    assert result=={'token':'[REDACTED]','answer':'[REDACTED]'}


def test_every_request_requires_auth(env):
    app=create_app('bootstrap')
    with TestClient(app,base_url='http://127.0.0.1') as c:
        for path in ('/','/board','/org','/usage','/fanouts','/static/style.css','/api/status','/events/'+'a'*12):
            response=c.get(path)
            assert response.status_code==401
            assert response.headers['referrer-policy']=='same-origin'
        response=c.post('/actions/board',data={'csrf':app.state.csrf,'note':'x'},
                        headers={'Origin':'null','Sec-Fetch-Site':'same-origin'})
        assert response.status_code==401
        assert bus.board_read()==[]
        assert c.get('/?t=wrong').status_code==401
        response=c.get('/?t=bootstrap',follow_redirects=False)
        assert response.status_code==303
        # Suppress cross-origin Referer, including on the token-bearing bootstrap URL.
        assert response.headers['referrer-policy']=='same-origin'
        assert 'HttpOnly' in response.headers['set-cookie']
        assert 'SameSite=strict' in response.headers['set-cookie']
        assert response.headers['location']=='/'
        assert c.get('/').status_code==200
        assert c.get('/',headers={'Host':'attacker.invalid'}).status_code==400
        assert c.get('/static/style.css').status_code==200
        assert c.get('/').headers['referrer-policy']=='same-origin'
        assert 'frame-ancestors' in c.get('/').headers['content-security-policy']


@pytest.mark.parametrize('host',['0.0.0.0','192.168.1.2','example.com','::','127.0.0.1.attacker.invalid'])
def test_non_loopback_refused(host):
    with pytest.raises(ValueError): loopback_host(host)


def test_loopback_normalized():
    assert loopback_host('127.0.0.1')=='127.0.0.1'
    assert loopback_host('localhost')=='127.0.0.1'
    assert loopback_host('::1')=='127.0.0.1'


def test_escaping_and_scrubbing_all_views(client,env):
    repo,_=env
    payload='<script>alert("x")</script> sk-'+'s'*40
    job=bus.delegate('codex',payload,str(repo))
    r=wait(job['job_id'])
    jd=s.job_dir(job['job_id'])
    (jd/'answer.md').write_text(payload)
    (jd/'output.log').write_text(payload)
    (jd/'diff.patch').write_text('+'+payload)
    bus.board_post(payload,payload,payload)
    for path in ('/','/jobs/'+job['job_id'],'/board','/api/status'):
        response=client.get(path)
        assert response.status_code==200
        assert 'sk-'+'s'*40 not in response.text
        if path!='/api/status':
            assert '<script>alert' not in response.text
            assert '&lt;script&gt;' in response.text
    event=client.get('/events/'+job['job_id'])
    assert 'event: update' in event.text
    assert 'event: complete' in event.text
    assert '[REDACTED]' in event.text
    assert 'sk-'+'s'*40 not in event.text


@pytest.mark.parametrize('headers',[
    {},
    {'Origin':'http://127.0.0.1'},
    {'Origin':'null','Sec-Fetch-Site':'same-origin'},
])
def test_csrf_and_origin(client,headers):
    for token in ({},{'csrf':'wrong'}):
        response=client.post('/actions/board',data={**token,'note':'x'},headers=headers)
        assert response.status_code==400
        assert 'Invalid form token' in response.text
    assert bus.board_read()==[]
    response=client.post('/actions/board',data={'csrf':client.csrf,'note':'handoff','author':'operator','topic':'demo'},headers=headers)
    assert response.status_code==200
    assert response.url.path=='/board'
    assert 'handoff' in response.text
    assert response.headers['referrer-policy']=='same-origin'
    assert bus.board_read()[0]['note']=='handoff'


@pytest.mark.parametrize('headers',[
    {'Origin':'null'},
    {'Origin':'null','Sec-Fetch-Site':'cross-site'},
    {'Origin':'null','Sec-Fetch-Site':'same-site'},
    {'Origin':'null','Sec-Fetch-Site':'none'},
    {'Origin':'https://attacker.invalid'},
    {'Origin':'https://attacker.invalid','Sec-Fetch-Site':'same-origin'},
    {'Origin':'https://127.0.0.1','Sec-Fetch-Site':'same-origin'},
    {'Origin':'http://127.0.0.1:8765','Sec-Fetch-Site':'same-origin'},
    {'Origin':'http://127.0.0.1','Sec-Fetch-Site':'cross-site'},
    {'Sec-Fetch-Site':'cross-site'},
])
def test_cross_origin_refused(client,headers):
    response=client.post('/actions/board',data={'csrf':client.csrf,'note':'x'},headers=headers)
    assert response.status_code==400
    assert 'Cross-origin action refused' in response.text
    assert response.headers['referrer-policy']=='same-origin'
    assert bus.board_read()==[]


def test_ui_read_only(client,env):
    repo,_=env
    base={'csrf':client.csrf,'task':'read this','agent':'codex','cwd':str(repo),'effort':'low'}
    assert client.post('/actions/read',data={**base,'mode':'write'}).status_code==400
    response=client.post('/actions/read',data=base)
    assert response.status_code==200
    jobs=bus.job_list()
    assert len(jobs)==1 and jobs[0]['mode']=='read'
    wait(jobs[0]['job_id'])


def test_pick_and_discard_confirmation(client,env):
    repo,_=env
    f=bus.fanout('fix',[{'agent':'codex'},{'agent':'claude'}],str(repo))
    for jid in f['jobs']: wait(jid)
    assert client.get('/fanouts/'+f['fanout_id']).status_code==200
    base={'csrf':client.csrf,'fanout_id':f['fanout_id'],'n':'1'}
    response=client.post('/actions/pick',data=base)
    assert 'Confirm pick' in response.text
    assert bus.compare(f['fanout_id'])['picked'] is None
    response=client.post('/actions/pick',data={**base,'confirmed':'yes'})
    assert 'git -C' in response.text
    assert bus.compare(f['fanout_id'])['picked']==1
    response=client.post('/actions/discard',data=base)
    assert 'Confirm discard' in response.text
    assert not bus.result(f['jobs'][1]).get('discarded')
    client.post('/actions/discard',data={**base,'confirmed':'yes'})
    assert bus.result(f['jobs'][1])['discarded']


def test_invalid_job_ids_and_empty_views(client):
    for path in ('/jobs/%2e%2e%2fetc','/events/%2e%2e%2fetc','/jobs/'+'f'*12):
        assert client.get(path).status_code==404
    for path in ('/','/jobs/new','/org','/board','/usage','/fanouts'):
        assert client.get(path).status_code==200


def test_css_and_assets(client):
    css=client.get('/static/style.css').text
    assert 'max-width:767px' in css and 'prefers-reduced-motion' in css
    for path in ('fonts/Geist.woff2','fonts/GeistMono.woff2','icons/graph.svg','fonts/OFL.txt','icons/LICENSE'):
        assert client.get('/static/'+path).status_code==200


def test_diff_preserves_unicode_code_data(client,env):
    repo,_=env
    job=bus.delegate('codex','read',str(repo))
    wait(job['job_id'])
    patch='+ label = "left\u2014right"\n'
    (s.job_dir(job['job_id'])/'diff.patch').write_text(patch)
    response=client.get('/jobs/'+job['job_id'])
    assert 'left\u2014right' in response.text
    assert 'left-right' not in response.text

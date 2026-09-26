import json
import subprocess
from pathlib import Path

from agentbus_core import analytics, harness, service as bus, storage as s
from conftest import wait


def test_usage_reports_missing_and_partial(env):
    repo, _ = env
    for agent in ('codex','claude'):
        wait(bus.delegate(agent,'read',str(repo))['job_id'])
    rows=analytics.usage()['rows']
    codex=next(r for r in rows if r['agent']=='codex')
    claude=next(r for r in rows if r['agent']=='claude')
    assert codex['tokens']==34  # cached inputs are already included
    assert claude['tokens']==27
    assert codex['cost_usd_equiv'] is None and codex['cost_reporting_jobs']==0
    assert claude['cost_usd_equiv']==.003 and claude['cost_reporting_jobs']==1
    assert codex['minutes']>0
    jid=bus.job_list()[0]['job_id']
    meta=s.read(s.job_dir(jid)/'meta.json')
    meta['usage']=None; meta['cost_usd_equiv']=None
    s.save(s.job_dir(jid)/'meta.json',meta)
    assert next(r for r in analytics.usage()['rows'] if r['agent']==meta['agent'])['tokens'] is None


def test_routing_is_deterministic_and_starts_nothing(env,monkeypatch):
    monkeypatch.setenv('AGENTBUS_CALLER','codex')
    assert analytics.route('review the patch')['agent']=='claude'
    monkeypatch.setenv('AGENTBUS_CALLER','claude')
    assert analytics.route('second opinion')['agent']=='codex'
    assert analytics.route('large refactor')['effort']=='xhigh'
    assert analytics.route('quick question')['model']=='gpt-5.6-luna'
    assert analytics.route('implement this')['matched_rule']=='default'
    assert s.metas()==[]


def test_cli_starts_and_reads_jobs(env):
    repo, _ = env
    cli=str(s.CODE/'bin/agentbus')
    r=json.loads(subprocess.check_output([cli,'run','codex','read','--cwd',str(repo),'--model','gpt-5.6-luna','--effort','low','--wait','10'],text=True))
    assert r['status']=='done' and r['mode']=='read'
    assert json.loads(subprocess.check_output([cli,'jobs'],text=True))[0]['job_id']==r['job_id']
    assert json.loads(subprocess.check_output([cli,'show',r['job_id']],text=True))['answer']=='fake codex completed'
    bad=subprocess.run([cli,'show','../oops'],capture_output=True,text=True)
    assert bad.returncode==1


def test_unreported_and_claude_error(env):
    repo,_=env
    j=bus.delegate('claude','read',str(repo))
    wait(j['job_id'])
    meta=s.read(s.job_dir(j['job_id'])/'meta.json')
    log=s.job_dir(j['job_id'])/'output.log'
    log.write_text('{"result":"failed","is_error":true}\n')
    reported=harness.reported(meta)
    assert reported['usage'] is None and reported['cost_usd_equiv'] is None
    assert reported['reported_error']

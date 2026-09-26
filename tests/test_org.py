import yaml
import pytest

from agentbus_core import org, service as bus, storage as s
from conftest import wait


def test_longest_boundary_and_symlink_match(env, tmp_path):
    repo, _ = env
    nested = repo/'nested'
    nested.mkdir()
    (s.CONFIG/'orgmap.yaml').write_text(yaml.safe_dump({'projects':[
        {'name':'parent','path':str(repo),'test_command':'python -m pytest'},
        {'name':'child','path':str(nested),'do_not_touch':['secret/']}]}))
    assert org.org_context(str(nested/'sub'))['project']['name']=='child'
    assert org.org_context(str(repo)+'-suffix')['project'] is None
    link = tmp_path/'alias'
    link.symlink_to(nested)
    assert org.org_context(str(link))['project']['name']=='child'


def test_org_injected_in_all_start_paths(env):
    repo, _ = env
    (s.CONFIG/'orgmap.yaml').write_text(yaml.safe_dump({'projects':[
        {'name':'orbital','path':str(repo),'do_not_touch':['do-not-edit-this/']}]}))
    one = bus.delegate('codex','read',str(repo))
    wait(one['job_id'])
    two = bus.continue_job(one['job_id'],'continue',agent='claude')
    f = bus.fanout('read',[{'agent':'codex'}],str(repo),mode='read')
    for jid in [one['job_id'],two['job_id'],*f['jobs']]:
        assert 'do-not-edit-this/' in (s.job_dir(jid)/'prompt.md').read_text()
        wait(jid)


def test_remote_redaction_and_bad_yaml(env):
    assert org.clean_remote('https://user:synthetic-password@github.com/example/repo?token=abc')=='https://github.com/example/repo'
    (s.CONFIG/'orgmap.yaml').write_text('projects: [broken')
    with pytest.raises(ValueError,match='invalid private'):
        org.org_context('.')


def test_handoff_board_uses_project_name_not_directory_basename(env):
    repo,_=env
    (s.CONFIG/'orgmap.yaml').write_text(yaml.safe_dump({'projects':[
        {'name':'Orbital service','path':str(repo)}]}))
    bus.board_post('Use the documented boundary checks.','operator','Orbital service')
    job=bus.delegate('codex','read',str(repo))
    wait(job['job_id'])
    nxt=bus.continue_job(job['job_id'],'continue',agent='claude')
    assert 'Use the documented boundary checks.' in (s.job_dir(nxt['job_id'])/'prompt.md').read_text()
    wait(nxt['job_id'])

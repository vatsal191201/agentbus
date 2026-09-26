"""Transparent routing and aggregation of reported facts only."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import os

from . import storage as s
from .service import job_list, result


def queue_load() -> dict:
    with s.lock():
        s.reconcile()
        rows = [result(m['job_id']) for m in s.metas()]
    return {name: {'active': sum(r['status'] in {'running','testing','cancelling'} and
                                (name=='global' or r['agent']==name) for r in rows),
                   'queued': sum(r['status']=='queued' and (name=='global' or r['agent']==name) for r in rows),
                   'cap': cap} for name, cap in s.caps().items()}


def usage(days: int = 7) -> dict:
    """Per UTC day/agent/model: jobs, minutes, reported tokens and USD-equivalent cost.
    Unknown values stay null. Reporting counts expose partial aggregates."""
    days = max(1, min(int(days), 366))
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days-1)).isoformat()
    groups = {}
    for meta in s.metas():
        row = result(meta['job_id'])
        day = str(row.get('started') or row.get('created') or '')[:10]
        if day < cutoff:
            continue
        key = (day,row['agent'],row['model'])
        g = groups.setdefault(key, {'day':day,'agent':row['agent'],'model':row['model'],
            'jobs':0,'minutes':0,'tokens':None,'cost_usd_equiv':None,
            'token_reporting_jobs':0,'cost_reporting_jobs':0,'reported_usage':{}})
        g['jobs'] += 1
        g['minutes'] += row.get('elapsed_s',0)/60
        u = row.get('usage')
        if isinstance(u,dict):
            for field,value in u.items():
                if isinstance(value,(int,float)) and not isinstance(value,bool):
                    g['reported_usage'][field] = g['reported_usage'].get(field,0)+value
            if all(isinstance(u.get(k),(int,float)) for k in ('input_tokens','output_tokens')):
                tokens = u['input_tokens']+u['output_tokens']
                if row['agent']=='claude':
                    tokens += u.get('cache_read_input_tokens',0)+u.get('cache_creation_input_tokens',0)
                g['tokens'] = (g['tokens'] or 0)+tokens
                g['token_reporting_jobs'] += 1
        if isinstance(row.get('cost_usd_equiv'),(int,float)):
            g['cost_usd_equiv'] = (g['cost_usd_equiv'] or 0)+row['cost_usd_equiv']
            g['cost_reporting_jobs'] += 1
    for g in groups.values():
        g['minutes']=round(g['minutes'],3)
        if g['cost_usd_equiv'] is not None:
            g['cost_usd_equiv']=round(g['cost_usd_equiv'],6)
    return {'days':days,'timezone':'UTC','rows':sorted(groups.values(),key=lambda g:(g['day'],g['agent'],g['model']),reverse=True),
            'note':'Only CLI-reported tokens and USD-equivalent costs. Partial totals include reporting counts; no subscription-balance inference.'}


RULES = [
    {'id':'review','terms':['review','second opinion','second-opinion','red-team'],
     'rule':'Other harness than caller; Claude opus/high or Codex gpt-6-astra/high. Unknown caller defaults to Claude.'},
    {'id':'large-change','terms':['refactor','migration','migrate','architecture','large change'],
     'rule':'Codex gpt-6-astra/xhigh.'},
    {'id':'quick','terms':['quick','small question','one line','one-line','explain','summarize'],
     'rule':'Codex gpt-5.6-luna/low; Claude haiku/low when Codex has more queued jobs.'},
    {'id':'default','terms':[], 'rule':'Codex gpt-5.6-sol/high.'},
]


def route(task: str) -> dict:
    """Suggest, never start. First matching documented keyword rule plus current load."""
    caller = os.environ.get('AGENTBUS_CALLER','')
    if caller not in {'codex','claude'}:
        caller = 'claude' if os.environ.get('CLAUDECODE') else 'codex' if os.environ.get('CODEX_THREAD_ID') else 'unknown'
    load = queue_load()
    rule = next(r for r in RULES if not r['terms'] or any(t in task.lower() for t in r['terms']))
    agent, model, effort = 'codex','gpt-5.6-sol','high'
    if rule['id']=='review':
        agent = 'codex' if caller=='claude' else 'claude'
        model = 'gpt-6-astra' if agent=='codex' else 'opus'
    elif rule['id']=='large-change':
        model,effort='gpt-6-astra','xhigh'
    elif rule['id']=='quick':
        agent = 'claude' if load['codex']['queued']>load['claude']['queued'] else 'codex'
        model,effort=('haiku' if agent=='claude' else 'gpt-5.6-luna'),'low'
    return {'agent':agent,'model':model,'effort':effort,'caller':caller,'matched_rule':rule['id'],
            'reason':rule['rule'],'queue':load,'rules':RULES,'suggestion_only':True}

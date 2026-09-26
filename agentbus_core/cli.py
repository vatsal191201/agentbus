"""Small local CLI. Running without a subcommand preserves MCP stdio behavior."""
import argparse
import json
import os

from . import service as bus
from .analytics import route, usage
from .security import scrub


def main(argv=None):
    parser=argparse.ArgumentParser(prog='agentbus',description='Coordinate local coding harnesses')
    subs=parser.add_subparsers(dest='command',required=True)
    run=subs.add_parser('run')
    run.add_argument('agent',choices=['codex','claude'])
    run.add_argument('task')
    run.add_argument('--write',action='store_true')
    run.add_argument('--cwd',default=os.getcwd())
    run.add_argument('--model',default='')
    run.add_argument('--effort',default='high')
    run.add_argument('--wait',type=int,default=0)
    fan=subs.add_parser('fanout')
    fan.add_argument('task')
    fan.add_argument('--agents',required=True,help='codex:gpt-6-astra,claude:opus')
    fan.add_argument('--cwd',default=os.getcwd())
    fan.add_argument('--test',default='')
    fan.add_argument('--read',action='store_true')
    subs.add_parser('jobs')
    show=subs.add_parser('show'); show.add_argument('id')
    pick=subs.add_parser('pick'); pick.add_argument('fanout'); pick.add_argument('n',type=int)
    for name in ('compare','discard'):
        p=subs.add_parser(name); p.add_argument('fanout')
    cancel=subs.add_parser('cancel'); cancel.add_argument('id')
    cont=subs.add_parser('continue'); cont.add_argument('id'); cont.add_argument('instruction')
    for name in ('agent','model','effort'): cont.add_argument('--'+name,default='')
    use=subs.add_parser('usage'); use.add_argument('--days',type=int,default=7)
    suggest=subs.add_parser('route'); suggest.add_argument('task')
    serve=subs.add_parser('serve'); serve.add_argument('--host',default='127.0.0.1'); serve.add_argument('--port',type=int,default=8765)
    args=parser.parse_args(argv)
    try:
        c=args.command
        if c=='serve':
            from .web import serve
            serve(args.host,args.port)
            return 0
        if c=='run':
            out=bus.delegate(args.agent,args.task,args.cwd,args.model,args.effort,'write' if args.write else 'read')
            if args.wait and 'job_id' in out: out=bus.job_result(out['job_id'],args.wait)
        elif c=='fanout':
            agents=[]
            for item in args.agents.split(','):
                agent,_,model=item.strip().partition(':')
                agents.append({'agent':agent,'model':model})
            out=bus.fanout(args.task,agents,args.cwd,args.test,'read' if args.read else 'write')
        elif c=='jobs': out=bus.job_list(50)
        elif c=='show': out=bus.job_result(args.id,0)
        elif c=='pick': out=bus.pick(args.fanout,args.n)
        elif c=='compare': out=bus.compare(args.fanout)
        elif c=='discard': out=bus.discard(args.fanout)
        elif c=='cancel': out=bus.job_cancel(args.id)
        elif c=='continue': out=bus.continue_job(args.id,args.instruction,args.agent,args.model,args.effort)
        elif c=='usage': out=usage(args.days)
        else: out=route(args.task)
        print(scrub(json.dumps(out,indent=2,ensure_ascii=False)))
        return 1 if isinstance(out,dict) and 'error' in out else 0
    except (ValueError,OSError) as exc:
        print(json.dumps({'error':scrub(str(exc))}))
        return 1

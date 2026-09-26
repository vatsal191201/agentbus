"""Authenticated loopback cockpit. All mutations use POST plus CSRF validation."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

import uvicorn
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import analytics, org, service as bus, storage as s
from .security import scrub

UI = s.CODE / 'ui'
TEMPLATES = Environment(loader=FileSystemLoader(UI),autoescape=select_autoescape(['html']))


def clean(value):
    if isinstance(value,str):
        # Authored UI copy follows the design rules; job/code data retains its exact
        # characters, apart from explicit credential redactions.
        return scrub(value)
    if isinstance(value,dict):
        return {k:clean(v) for k,v in value.items()}
    if isinstance(value,list):
        return [clean(v) for v in value]
    return value


def duration(seconds):
    seconds=int(seconds or 0)
    return f'{seconds//60:02d}:{seconds%60:02d}'


def tokens(value):
    return 'not reported' if value is None else f'{value:,}'


TEMPLATES.filters.update(duration=duration,tokens=tokens,
                         shortpath=lambda value: str(value).replace(str(s.HOME), '~', 1))


def loopback_host(host: str) -> str:
    if host=='localhost':
        return '127.0.0.1'
    try:
        if ipaddress.ip_address(host).is_loopback:
            return '127.0.0.1'  # Always bind this exact IPv4 loopback interface.
    except ValueError:
        pass
    raise ValueError('agentbus serves on 127.0.0.1 only; non-loopback host refused')


class Authentication:
    def __init__(self,app,token):
        self.app,self.token=app,token

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':
            await self.app(scope,receive,send)
            return
        req=Request(scope,receive)
        # Keep same-origin form Origins intact without leaking bootstrap URLs cross-origin.
        headers={'Cache-Control':'no-store','Referrer-Policy':'same-origin',
                 'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
                 'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}
        def equal(value):
            return secrets.compare_digest(str(value).encode(),self.token.encode())
        if req.url.hostname not in {'127.0.0.1','localhost','::1'}:
            response=Response('Invalid host',status_code=400,headers=headers)
        elif req.method=='GET' and req.url.path=='/' and equal(req.query_params.get('t','')):
            response=RedirectResponse('/',status_code=303,headers=headers)
            response.set_cookie('agentbus_session',self.token,httponly=True,samesite='strict',path='/')
        elif not equal(req.cookies.get('agentbus_session','')):
            response=Response('Open the private URL printed by agentbus serve.',status_code=401,headers=headers)
        else:
            async def secured_send(message):
                if message['type']=='http.response.start':
                    message['headers']=list(message.get('headers',[]))+[(k.lower().encode(),v.encode()) for k,v in headers.items()]
                await send(message)
            await self.app(scope,receive,secured_send)
            return
        await response(scope,receive,send)


def render(request,view,title,**context):
    data=clean({'view':view,'title':title,'demo':(s.ROOT/'DEMO').exists(),**context})
    # The form token is not data; it must never pass through the redaction patterns.
    return HTMLResponse(TEMPLATES.get_template('page.html').render(csrf=request.app.state.csrf,**data))


def jobs_data():
    jobs=bus.job_list(100)
    all_jobs=[bus.result(m['job_id']) for m in s.metas()]
    today=datetime.now(timezone.utc).date().isoformat()
    counts={name:sum(j['status']==name for j in all_jobs) for name in ('running','queued')}
    counts['running']+=sum(j['status'] in {'testing','cancelling'} for j in all_jobs)
    for state in ('done','failed'):
        counts[state]=sum(j['status']==state and str(j.get('finished',''))[:10]==today for j in all_jobs)
    return {'jobs':jobs,'counts':counts,'load':analytics.queue_load()}


async def home(request):
    data=await run_in_threadpool(jobs_data)
    return render(request,'jobs','Jobs',**data)


async def job(request):
    try:
        row=await run_in_threadpool(bus.result,request.path_params['job_id'],full=True)
        rows=await run_in_threadpool(bus.job_list,500)
        thread=sorted([r for r in rows if r.get('thread_id',r['job_id'])==row.get('thread_id',row['job_id'])],
                      key=lambda r:r.get('created_epoch',0))
        log=s.tail(s.job_dir(row['job_id'])/'output.log')
        return render(request,'job','Job detail',job=row,thread=thread,log=log)
    except ValueError:
        return render_error(request,'Job not found',404)


async def fanouts(request):
    rows=[]
    for path in sorted(s.FANOUTS.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        rows.append(s.read(path))
    return render(request,'fanouts','Fan-outs',fanouts=rows)


async def compare(request):
    try:
        data=await run_in_threadpool(bus.compare,request.path_params['fanout_id'])
        return render(request,'compare','Compare candidates',fanout=data)
    except ValueError:
        return render_error(request,'Fan-out not found',404)


async def board(request):
    return render(request,'board','Board',notes=bus.board_read(limit=100))


async def orgmap(request):
    return render(request,'org','Org map',org=org.load())


async def usage(request):
    return render(request,'usage','Usage',usage=await run_in_threadpool(analytics.usage,7),
                  load=await run_in_threadpool(analytics.queue_load))


async def new_job(request):
    return render(request,'new','Start a read-only job')


def render_error(request,message,status=400):
    response=render(request,'error','Unable to complete action',error=message)
    response.status_code=status
    return response


async def form_values(request):
    origin=request.headers.get('origin')
    fetch_site=request.headers.get('sec-fetch-site')
    expected=f'{request.url.scheme}://{request.headers.get("host","")}'
    # A page cannot set this forbidden header; only trust an opaque Origin with
    # the browser's explicit same-origin Fetch Metadata.
    same_origin_null=origin=='null' and fetch_site=='same-origin'
    if (origin and origin!=expected and not same_origin_null) or fetch_site=='cross-site':
        raise ValueError('Cross-origin action refused')
    if request.headers.get('content-type','').split(';')[0]!='application/x-www-form-urlencoded':
        raise ValueError('Expected a form submission')
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>65536:
            raise ValueError('Form too large')
    values=parse_qs(body.decode(),max_num_fields=20)
    data={k:v[-1] for k,v in values.items()}
    if not secrets.compare_digest(data.get('csrf','').encode(),request.app.state.csrf.encode()):
        raise ValueError('Invalid form token; reload this page')
    return data


async def action(request):
    try:
        data=await form_values(request)
        name=request.path_params['action']
        if name in {'pick','discard'}:
            # Server-side confirmation keeps the action reviewable with JS disabled too.
            fanout=await run_in_threadpool(bus.compare,data.get('fanout_id',''))
            if data.get('confirmed')!='yes':
                return render(request,'confirm','Confirm '+name,action=name,fields=data,fanout=fanout)
            if name=='pick':
                out=await run_in_threadpool(bus.pick,data['fanout_id'],int(data.get('n','0')))
                return render(request,'picked','Candidate committed',picked=out)
            await run_in_threadpool(bus.discard,data['fanout_id'])
            return RedirectResponse('/fanouts/'+data['fanout_id'],status_code=303)
        if name=='cancel':
            out=await run_in_threadpool(bus.job_cancel,data.get('job_id',''))
            if 'error' in out: raise ValueError(out['error'])
            return RedirectResponse('/jobs/'+data['job_id'],status_code=303)
        if name=='board':
            out=await run_in_threadpool(bus.board_post,data.get('note',''),data.get('author','operator'),data.get('topic',''))
            if 'error' in out: raise ValueError(out['error'])
            return RedirectResponse('/board',status_code=303)
        if name=='read':
            if data.get('mode','read')!='read' or data.get('write'):
                raise ValueError('The cockpit can start read-mode jobs only')
            out=await run_in_threadpool(bus.delegate,data.get('agent',''),data.get('task',''),data.get('cwd',''),
                data.get('model',''),data.get('effort','low'),'read')
            if 'error' in out: raise ValueError(out['error'])
            return RedirectResponse('/jobs/'+out['job_id'],status_code=303)
        raise ValueError('Unknown action')
    except (ValueError,OSError) as exc:
        return render_error(request,str(exc))


async def status(request):
    return JSONResponse(clean(await run_in_threadpool(jobs_data)))


async def events(request):
    try:
        jd=s.job_dir(request.path_params['job_id'])
    except ValueError:
        return Response('Job not found',status_code=404)
    async def stream():
        previous=None
        for _ in range(900):
            if await request.is_disconnected(): break
            row=await run_in_threadpool(bus.job_result,jd.name,0)
            payload=json.dumps(clean({'status':row['status'],'elapsed_s':row['elapsed_s'],
                                      'log':s.tail(jd/'output.log')}))
            if payload!=previous:
                yield f'event: update\ndata: {payload}\n\n'
                previous=payload
            else:
                yield ': heartbeat\n\n'
            if row['status'] not in s.ACTIVE:
                yield 'event: complete\ndata: {}\n\n'
                return
            await asyncio.sleep(1)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'X-Accel-Buffering':'no'})


def create_app(token=None):
    token=token or secrets.token_urlsafe(32)
    app=Starlette(routes=[Route('/',home),Route('/jobs/new',new_job),Route('/jobs/{job_id}',job),
        Route('/fanouts',fanouts),Route('/fanouts/{fanout_id}',compare),Route('/board',board),
        Route('/org',orgmap),Route('/usage',usage),Route('/api/status',status),
        Route('/events/{job_id}',events),Route('/actions/{action}',action,methods=['POST']),
        Mount('/static',app=StaticFiles(directory=UI))])
    app.state.csrf=secrets.token_urlsafe(32)
    app.add_middleware(Authentication,token=token)
    return app


def serve(host='127.0.0.1',port=8765):
    host=loopback_host(host)
    token=secrets.token_urlsafe(32)
    # The bootstrap URL is deliberately printed once. Access logging stays disabled.
    print(f'http://{host}:{port}/?t={token}',flush=True)
    uvicorn.run(create_app(token),host=host,port=port,access_log=False,log_level='warning')

import json
import os
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agentbus_core import storage as s
from conftest import wait


def test_real_stdio_tool_discovery_and_call(env):
    repo,_=env
    async def exercise():
        params=StdioServerParameters(command=sys.executable,args=[str(s.CODE/'agentbus.py')],env=dict(os.environ))
        async with stdio_client(params) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                listing=await session.list_tools()
                names={tool.name for tool in listing.tools}
                assert names=={'delegate','job_result','job_list','job_cancel','board_post','board_read',
                    'personal_context','fanout','compare','pick','discard','continue_job','org_context','usage','route'}
                schema=next(t for t in listing.tools if t.name=='delegate').input_schema
                assert set(schema['properties'])=={'agent','task','cwd','model','effort','mode','isolate'}
                output=await session.call_tool('delegate',{'agent':'codex','task':'read','cwd':str(repo),'effort':'low'})
                assert not output.is_error
                value=json.loads(output.content[0].text)
                return value['job_id']
    job_id=anyio.run(exercise)
    assert wait(job_id)['status']=='done'  # detached worker survives MCP client disconnect


V01 = {  # tool: {param: default or REQUIRED}, exactly as shipped in v0.1
    'delegate': {'agent': ..., 'task': ..., 'cwd': '', 'model': '', 'effort': 'high', 'mode': 'read', 'isolate': True},
    'job_result': {'job_id': ..., 'wait_seconds': 50},
    'job_list': {'limit': 10},
    'job_cancel': {'job_id': ...},
    'board_post': {'note': ..., 'author': ..., 'topic': ''},
    'board_read': {'topic': '', 'limit': 20},
    'personal_context': {},
}


def test_v01_tool_signatures_unchanged(env):
    async def schemas():
        params=StdioServerParameters(command=sys.executable,args=[str(s.CODE/'agentbus.py')],env=dict(os.environ))
        async with stdio_client(params) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                tools={t.name:t.input_schema for t in (await session.list_tools()).tools}
                posted=await session.call_tool('board_post',{'note':'v0.1 call','author':'legacy'})
                listed=await session.call_tool('board_read',{})
                return tools,posted,listed
    tools,posted,listed=anyio.run(schemas)
    for name,spec in V01.items():
        schema=tools[name]
        assert set(schema.get('properties',{}))==set(spec),name
        assert set(schema.get('required',[]))=={k for k,v in spec.items() if v is ...},name
        for key,default in spec.items():
            if default is not ...:
                assert schema['properties'][key]['default']==default,(name,key)
    assert not posted.is_error and not listed.is_error
    assert 'v0.1 call' in listed.content[0].text

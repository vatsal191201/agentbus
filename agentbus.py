#!/usr/bin/env python3
"""agentbus: MCP stdio entrypoint; also the local CLI entrypoint."""
from mcp.server.mcpserver import MCPServer
from agentbus_core.analytics import route, usage

from agentbus_core.service import (
    board_post, board_read, compare, continue_job, delegate, discard, fanout,
    job_cancel, job_list, job_result, org_context, personal_context, pick,
)

mcp = MCPServer(name="agentbus", instructions=(
    "Coordinate Claude Code and Codex on one machine. Read personal_context once. "
    "delegate starts one job; fanout compares isolated candidates; continue_job carries "
    "working state across harnesses. job_result waits; compare/pick/discard review fanouts. "
    "Delegates cannot delegate again. Board notes are shared locally."
))
for tool in (delegate, job_result, job_list, job_cancel, board_post, board_read,
             personal_context, fanout, compare, pick, discard, continue_job, org_context, route, usage):
    mcp.tool()(tool)

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        from agentbus_core.cli import main
        raise SystemExit(main())
    mcp.run("stdio")

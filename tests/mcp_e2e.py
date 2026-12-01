"""Drive the installed server over real MCP stdio: list tools, call a few read tools, check a write is refused.
Usage: python tests/mcp_e2e.py [server command...]   (default: steam-mcp)"""
import asyncio
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters, stdio_client

CMD = sys.argv[1:] or ["steam-mcp"]


def mem(pid_name="steam-mcp"):
    try:
        import subprocess
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'steam-mcp' -and $_.Name -match 'python|steam-mcp' } | "
                              "% { '{0} {1} ws={2:N0}MB commit={3:N0}MB' -f $_.ProcessId, $_.Name, ($_.WorkingSetSize/1MB), ($_.PrivatePageCount/1MB) }"],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        return out
    except Exception as e:  # noqa: BLE001
        return str(e)


async def main():
    t0 = time.time()
    params = StdioServerParameters(command=CMD[0], args=CMD[1:], env={**os.environ})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print(f"initialized in {time.time() - t0:.1f}s")
            tools = (await s.list_tools()).tools
            print(f"{len(tools)} tools:", ", ".join(t.name for t in tools))

            async def call(tool, **args):
                res = await s.call_tool(tool, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                print(f"{'ERR' if res.is_error else 'OK '} {tool}: {text[:200]}")
                return res

            await call("players_current", games=["dragona", "edda"])
            await call("reviews_summary", games=["iris"])
            res = await call("build_set_live", game="dragona", buildid="1", branch="public", confirm=True)
            assert res.is_error, "default-branch set-live must be refused"
            print("memory:", mem())


asyncio.run(main())

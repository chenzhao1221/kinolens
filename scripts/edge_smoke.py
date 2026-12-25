"""Companion for edge_smoke.cjs. Uses the actual MCP stdio transport."""
import asyncio
import json
import os
import sys
import time
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main():
    params = StdioServerParameters(command=sys.executable, args=["-m", "kinolens.mcp_server", "--browser"],
                                   env=dict(os.environ))
    async with stdio_client(params) as (r, w), ClientSession(r, w, read_timeout_seconds=60) as s:
        await s.initialize()
        assert len((await s.list_tools()).tools) == 5
        for _ in range(38):
            res = await s.call_tool("watch_video", {"url": "https://www.douyin.com/video/123"})
            if not res.is_error:
                break
            await asyncio.sleep(.5)
        assert not res.is_error, res.content[0].text
        start = time.monotonic()
        jid = json.loads(res.content[0].text)["job_id"]
        previous = None
        for _ in range(250):
            r = await s.call_tool("get_job_status", {"job_id": jid})
            status = json.loads(r.content[0].text)
            if status["state"] != previous:
                previous = status["state"]
                print(previous, status["error"], flush=True)
            if previous in ("FAILED", "READY", "CANCELED"):
                break
            await asyncio.sleep(.4)
        assert previous == "READY"
        t = await s.call_tool("get_transcript", dict(job_id=jid, start_sec=12, end_sec=16))
        assert json.loads(t.content[0].text)["segments"]
        print("words", time.monotonic()-start)
        im = await s.call_tool("get_frames", dict(job_id=jid, timestamps=[12.34]))
        assert im.content[1].type == "image"
        print("image", time.monotonic()-start, im.content[0].text)


if __name__ == "__main__":
    asyncio.run(main())

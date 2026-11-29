#!/usr/bin/env python3
"""Smoke harness for M1 voice path.

Uses the official `mcp` Python SDK's Streamable HTTP client.

Usage:
    BRIDGE_TOKEN=<token> python scripts/smoke_voice.py "Hello, this is a smoke test."

The harness:
  1. Connects to the SSE endpoint /sse.
  2. Initializes an MCP session.
  3. Lists tools (sanity check).
  4. Calls ask_human with the prompt.
  5. Prints the result.

The ask_human tool blocks until the user replies (or doesn't, in which case
the bridge keeps the request open indefinitely per Q10 — this harness times
Out at `WAIT_TIMEOUT_S` and exits so it doesn't hang forever).
"""
import asyncio
import os
import sys
import time

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


WAIT_TIMEOUT_S = int(os.environ.get("WAIT_TIMEOUT_S", "600"))


async def main():
    prompt = " ".join(sys.argv[1:]) or "Hello, this is a smoke test from the bridge."
    host = os.environ.get("BRIDGE_BIND_HOST", "127.0.0.1")
    port = int(os.environ.get("BRIDGE_BIND_PORT", "8843"))
    bearer = os.environ.get("BRIDGE_TOKEN", "")

    url = f"http://{host}:{port}/mcp"
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}

    print(f"[smoke] Connecting to {url} (transport=sse, timeout={WAIT_TIMEOUT_S}s)")
    started = time.time()

    try:
        async with streamablehttp_client(url, headers=headers) as (
            read_stream,
            write_stream,
            _get_session_id,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                print("[smoke] SSE connected. Initializing MCP session...")
                await asyncio.wait_for(session.initialize(), timeout=15.0)
                print("[smoke] MCP session initialized.")

                tools_list = await session.list_tools()
                tool_names = [t.name for t in tools_list.tools]
                print(f"[smoke] server tools: {tool_names}")

                if "ask_human" not in tool_names:
                    print(f"[smoke] FATAL: ask_human not in tool list")
                    sys.exit(2)

                print(f"[smoke] calling ask_human:")
                print(f"        prompt = {prompt!r}")
                print(f"        (your phone should ring now)")

                result = await asyncio.wait_for(
                    session.call_tool(
                        "ask_human",
                        {
                            "prompt_text": prompt,
                            "urgency": "high",
                            "topic": "smoke",
                            "source_agent": "smoke-harness",
                        },
                    ),
                    timeout=WAIT_TIMEOUT_S,
                )

                elapsed = time.time() - started
                print(f"[smoke] call returned after {elapsed:.1f}s")
                print(f"[smoke] isError={result.isError}")
                for content in result.content:
                    text = getattr(content, "text", None)
                    if text:
                        print(f"[smoke] <result> {text}")
    except asyncio.TimeoutError as exc:
        elapsed = time.time() - started
        print(f"[smoke] TIMEOUT after {elapsed:.1f}s on: {exc}")
        print(f"[smoke] (the bridge is still serving the call in the background)")
        sys.exit(3)


if __name__ == "__main__":
    asyncio.run(main())

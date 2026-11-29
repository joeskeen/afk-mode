#!/usr/bin/env python3
"""Exercise two queued voice requests and the Zulip fallback over MCP.

Run inside the bridge container, where BRIDGE_TOKEN and the MCP client SDK are
already available. The script intentionally does not print human reply text.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import os
import sys

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--submit-only",
        action="store_true",
        help="submit the two requests, print ticket IDs, and exit",
    )
    mode.add_argument(
        "--wait-for",
        nargs="+",
        metavar="REQUEST_ID",
        help="wait for existing tickets instead of submitting new calls",
    )
    parser.add_argument(
        "--topic",
        help="Zulip topic; defaults to a unique timestamped smoke-test topic",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=None,
        help="optional per-ticket timeout; by default, wait indefinitely",
    )
    return parser.parse_args()


def _text(result) -> str:
    return "\n".join(
        text
        for item in result.content
        if (text := getattr(item, "text", None))
    )


async def _call_tool(session: ClientSession, name: str, arguments: dict):
    result = await session.call_tool(name, arguments)
    if result.isError:
        raise RuntimeError(f"MCP tool {name} returned an error")
    return result


async def _wait_for_ticket(
    session: ClientSession,
    request_id: str,
    timeout_seconds: float | None,
) -> None:
    wait = _call_tool(
        session,
        "check_human_response",
        {"request_id": request_id},
    )
    result = (
        await asyncio.wait_for(wait, timeout=timeout_seconds)
        if timeout_seconds is not None
        else await wait
    )
    response_text = _text(result)
    print(
        f"completed request_id={request_id} response_chars={len(response_text)}",
        flush=True,
    )


async def _run(args: argparse.Namespace) -> None:
    host = os.environ.get("BRIDGE_BIND_HOST", "127.0.0.1")
    port = int(os.environ.get("BRIDGE_BIND_PORT", "8843"))
    token = os.environ.get("BRIDGE_TOKEN", "")
    if not token:
        raise RuntimeError("BRIDGE_TOKEN is missing from the environment")

    topic = args.topic or datetime.now(timezone.utc).strftime("smoke-%Y%m%d-%H%M%S")
    url = f"http://{host}:{port}/mcp"
    headers = {"Authorization": f"Bearer {token}"}

    async with streamablehttp_client(url, headers=headers) as (
        read_stream,
        write_stream,
        _get_session_id,
    ):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            if args.wait_for:
                request_ids = args.wait_for
                print(f"waiting_for_existing_tickets={len(request_ids)}", flush=True)
            else:
                prompts = (
                    "Smoke test call one: please answer, say the word one, and hang up.",
                    "Smoke test call two: please leave this call unanswered. Reply 'two' "
                    "in the Zulip fallback topic to complete this test.",
                )
                request_ids = []
                for index, prompt in enumerate(prompts, start=1):
                    result = await _call_tool(
                        session,
                        "submit_human_request",
                        {
                            "prompt_text": prompt,
                            "urgency": "high",
                            "topic": topic,
                            "source_agent": "smoke-test",
                            "context_label": "queued voice and Zulip fallback test",
                        },
                    )
                    request_id = _text(result).strip()
                    if not request_id:
                        raise RuntimeError(f"submit request {index} returned no ticket")
                    request_ids.append(request_id)
                    print(
                        f"submitted request_{index}={request_id} topic={topic}",
                        flush=True,
                    )

                if args.submit_only:
                    return

            for request_id in request_ids:
                await _wait_for_ticket(session, request_id, args.timeout_seconds)


def main() -> int:
    args = _arguments()
    try:
        asyncio.run(_run(args))
    except asyncio.TimeoutError:
        print(
            "wait timed out; the bridge keeps the ticket. Re-run with "
            "--wait-for REQUEST_ID to retrieve it later.",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"smoke test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

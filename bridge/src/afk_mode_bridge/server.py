"""FastMCP server entry point.

Wires:
  - state     (SQLite + AsyncCallLock)
  - audio     (piper-tts + faster-whisper)
  - asterisk  (AMI client)
  - voice     (VoicePath orchestrator)
  - zulip_bot (missed-call fallback and typed-reply listener)

Exposes three MCP tools:
  - ask_human(prompt_text, urgency="high", topic="general", source_agent="default")
  - submit_human_request(...) -> returns a ticket (request_id)
  - check_human_response(request_id) -> returns the response text or blocks
"""
import asyncio
import hmac
import logging
import os

import uvicorn
from mcp.server.fastmcp import FastMCP

from .asterisk_client import AMIClient
from .audio import AudioPipeline
from .config import Config
from .state import AsyncCallLock, StateStore, STATUS_DELIVERY_FAILED
from .voice_path import VoicePath
from .zulip_bot import ZulipBot

logging.basicConfig(
    level=os.environ.get("BRIDGE_LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("afk_mode_bridge.server")


class BearerAuthMiddleware:
    """Require the configured bearer token on every HTTP MCP request."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        authorization = next(
            (
                value
                for name, value in scope.get("headers", [])
                if name.lower() == b"authorization"
            ),
            b"",
        )
        if not hmac.compare_digest(authorization, self.expected):
            body = b'{"error":"unauthorized"}'
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b"Bearer"),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


async def main_async(argv: list[str]) -> None:
    cfg = Config.from_env()
    if not cfg.bearer_token:
        raise RuntimeError("BRIDGE_TOKEN must be configured")
    state = StateStore(cfg.sqlite_path)
    await state.init()
    audio = AudioPipeline(cfg)
    zulip = ZulipBot(
        state=state,
        site=cfg.zulip_site,
        email=cfg.zulip_bot_email,
        api_key=cfg.zulip_bot_api_key,
        stream=cfg.zulip_stream,
    )
    await zulip.start()

    ami = AMIClient(
        host=cfg.asterisk_ami_host,
        port=cfg.asterisk_ami_port,
        user=cfg.asterisk_ami_user,
        secret=cfg.asterisk_ami_secret,
        target_ext=cfg.asterisk_target_extension,
        context=cfg.asterisk_context,
        ring_timeout_seconds=cfg.asterisk_ring_timeout_seconds,
    )
    await ami.connect()

    call_lock = AsyncCallLock(cooldown_seconds=5.0)
    voice = VoicePath(
        state=state,
        audio=audio,
        ami=ami,
        call_lock=call_lock,
        zulip=zulip,
    )

    # Run the call lock dispatch loop in the background.
    dispatch_task = asyncio.create_task(call_lock.dispatch_loop(voice.drive))

    # Bind the FastMCP server with the tools below.
    mcp = build_server(cfg, state, call_lock)

    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, token=cfg.bearer_token)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=cfg.bind_host,
            port=cfg.bind_port,
            log_level=os.environ.get("BRIDGE_LOG_LEVEL", "info").lower(),
        )
    )

    try:
        await server.serve()
    finally:
        dispatch_task.cancel()
        try:
            await dispatch_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        await ami.close()


def build_server(
    cfg: Config, state: StateStore, call_lock: AsyncCallLock
) -> FastMCP:
    mcp = FastMCP(
        "afk-mode-bridge",
        host=cfg.bind_host,
        port=cfg.bind_port,
        instructions=(
            "AFK response service. Use ask_human, submit_human_request, or"
            " check_human_response only after the user explicitly activates AFK mode or"
            " explicitly requests asynchronous response handling. Do not invoke"
            " it for ordinary interactive questions. Each request should contain"
            " one concise question; ask_human waits for the answer and returns it"
            " as text. Delivery details are abstracted away. context_label may"
            " provide a short, non-sensitive workstream label."
        ),
    )

    @mcp.tool()
    async def ask_human(
        prompt_text: str,
        urgency: str = "high",
        topic: str = "general",
        source_agent: str = "default",
        context_label: str = "",
    ) -> str:
        """Use only after the user explicitly activates AFK mode or requests an
        asynchronous human response. Wait for one concise question to be answered.

        Returns the user's answer as text. Delivery and response channels are
        intentionally abstracted; do not infer or expose them. Optionally pass
        a short, non-sensitive context_label to distinguish concurrent work."""
        if urgency not in ("high", "low"):
            # Unknown urgency values retain the voice-first behavior.
            urgency = "high"
        record = await state.create_request(
            source_agent=source_agent,
            topic=topic,
            urgency=urgency,
            prompt_text=prompt_text,
            context_label=context_label,
        )
        event = await call_lock.enqueue(record)
        await event.wait()  # we're now at the head of the lock

        # Poll until status reaches terminal/paused.
        # Since drive() is sequential, the moment drive finishes dispatch
        # for THIS request, its status is COMPLETED or ASYNC_FALLBACK.
        await asyncio.sleep(0)
        return await _await_response(state, record.request_id)

    @mcp.tool()
    async def submit_human_request(
        prompt_text: str,
        urgency: str = "high",
        topic: str = "general",
        source_agent: str = "default",
        context_label: str = "",
    ) -> str:
        """In AFK mode, submit one question and return a request_id ticket.

        Pair with check_human_response to wait for the user's answer. The
        delivery channel is intentionally abstracted. Do not use this unless
        the user explicitly asked for asynchronous response handling."""
        if urgency not in ("high", "low"):
            urgency = "high"
        record = await state.create_request(
            source_agent=source_agent,
            topic=topic,
            urgency=urgency,
            prompt_text=prompt_text,
            context_label=context_label,
        )
        await call_lock.enqueue(record)
        return record.request_id

    @mcp.tool()
    async def check_human_response(request_id: str) -> str:
        """In AFK mode, wait for the specified request to receive an answer and
        return it as text. Blocks while the user is still responding. Use only
        for a request the user explicitly asked to send through AFK mode."""
        return await _await_response(state, request_id)

    return mcp


async def _await_response(state: StateStore, request_id: str) -> str:
    """Block until request_id is completed and return the response text."""
    poll_interval = 0.5
    last_seen_status = None
    while True:
        record = await state.get(request_id)
        if record is None:
            raise ValueError(f"unknown request_id: {request_id}")
        if record.status != last_seen_status:
            log.debug(
                "await_response checking req=%s status=%s",
                request_id, record.status,
            )
            last_seen_status = record.status
        if record.status == "STATE_COMPLETED":
            return record.response_text or ""
        if record.status == STATUS_DELIVERY_FAILED:
            raise RuntimeError(record.response_text or "Human response delivery failed")
        # Requests remain pending until the user supplies a response.
        await asyncio.sleep(poll_interval)

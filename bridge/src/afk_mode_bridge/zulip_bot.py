"""Zulip async fallback: post missed-call questions and accept typed replies."""

import asyncio
import logging
import threading
from html.parser import HTMLParser
from typing import Any

from .state import STATUS_ASYNC_FALLBACK, STATUS_COMPLETED, StateStore

log = logging.getLogger("afk_mode_bridge.zulip")


class _PlainText(HTMLParser):
    """Extract readable text from Zulip's rendered-HTML message content."""

    _BLOCK_TAGS = {"br", "div", "li", "p"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _message_text(content: str) -> str:
    parser = _PlainText()
    parser.feed(content)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line).strip()


class ZulipBot:
    """Async wrapper around Zulip's synchronous Python API client.

    The API calls run in worker threads so they do not block the MCP event loop.
    Zulip's event listener runs in a daemon thread and hands message events back
    to the asyncio loop for matching against pending fallback requests.
    """

    def __init__(
        self,
        *,
        state: StateStore,
        site: str,
        email: str,
        api_key: str,
        stream: str = "agent",
        client: Any | None = None,
    ) -> None:
        self.state = state
        self.site = site.rstrip("/")
        self.email = email.strip()
        self.api_key = api_key
        self.stream = stream.strip() or "agent"
        self._client = client
        self._event_client: Any | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bot_user_id: int | None = None
        self._startup_error: str | None = None
        self.enabled = False

    async def start(self) -> None:
        """Validate configured credentials, subscribe, and start event polling."""
        if not self.email and not self.api_key:
            log.info("Zulip credentials are unset; async fallback is disabled")
            self._startup_error = "Zulip fallback is not configured"
            return
        if not self.site or not self.email or not self.api_key:
            self._startup_error = (
                "ZULIP_SITE, ZULIP_BOT_EMAIL, and ZULIP_BOT_API_KEY must be set together"
            )
            log.error("%s", self._startup_error)
            return

        try:
            if self._client is None:
                self._client = await asyncio.to_thread(
                    _create_client,
                    site=self.site,
                    email=self.email,
                    api_key=self.api_key,
                )

            client = self._client
            assert client is not None
            profile = await asyncio.to_thread(client.get_profile)
            _require_success(profile, "load bot profile")
            self._bot_user_id = int(profile["user_id"])

            subscriptions = await asyncio.to_thread(client.get_subscriptions)
            _require_success(subscriptions, "list bot subscriptions")
            subscribed = any(
                item.get("name") == self.stream
                for item in subscriptions.get("subscriptions", [])
            )
            if not subscribed:
                result = await asyncio.to_thread(
                    client.add_subscriptions,
                    [{"name": self.stream, "description": "AFK-mode human responses"}],
                )
                _require_success(result, f"subscribe bot to stream {self.stream!r}")

            if self._client is not None and self.email and self.api_key:
                # Keep the long-polling requests.Session isolated from API
                # requests that post fallback messages.
                self._event_client = await asyncio.to_thread(
                    _create_client,
                    site=self.site,
                    email=self.email,
                    api_key=self.api_key,
                )
            else:
                self._event_client = self._client

            self._loop = asyncio.get_running_loop()
            listener = threading.Thread(
                target=self._listen_forever,
                name="zulip-event-listener",
                daemon=True,
            )
            listener.start()
            self.enabled = True
            log.info("Zulip fallback ready stream=%s", self.stream)
        except Exception as exc:  # noqa: BLE001
            self._startup_error = "Zulip connection or bot setup failed"
            log.exception("%s: %s", self._startup_error, exc)

    async def post_fallback(
        self,
        *,
        source_agent: str,
        request_id: str,
        topic: str,
        prompt_text: str,
        reason: str,
    ) -> tuple[int, str]:
        if not self.enabled or self._client is None:
            raise RuntimeError(self._startup_error or "Zulip fallback is unavailable")

        safe_source = " ".join(source_agent.split()).replace("`", "'")[:80] or "agent"
        safe_topic = topic.strip() or "general"
        opening = (
            "This is an asynchronous check-in."
            if reason == "low urgency"
            else "I couldn't reach you by phone."
        )
        content = (
            f"**[{safe_source}]** {opening} Reply in this topic with your answer.\n\n"
            f"{prompt_text.strip()}\n\n"
            f"Request ID: `{request_id}`"
        )
        response = await asyncio.to_thread(
            self._client.send_message,
            {
                "type": "stream",
                "to": self.stream,
                "topic": safe_topic,
                "content": content,
            },
        )
        _require_success(response, "send fallback message")
        message_id = int(response["id"])
        log.info(
            "posted Zulip fallback request_id=%s stream=%s topic=%s",
            request_id,
            self.stream,
            safe_topic,
        )
        return message_id, safe_topic

    def _listen_forever(self) -> None:
        assert self._event_client is not None
        assert self._loop is not None
        try:
            self._event_client.call_on_each_event(
                self._on_event,
                event_types=["message"],
                narrow=[["stream", self.stream]],
            )
        except Exception:  # noqa: BLE001
            log.exception("Zulip event listener stopped unexpectedly")

    def _on_event(self, event: dict[str, Any]) -> None:
        if event.get("type") != "message":
            return
        message = event.get("message")
        if not isinstance(message, dict):
            return
        assert self._loop is not None
        future = asyncio.run_coroutine_threadsafe(self._handle_message(message), self._loop)
        try:
            future.result()
        except Exception:  # noqa: BLE001
            log.exception("Failed to process Zulip message event")

    async def _handle_message(self, message: dict[str, Any]) -> None:
        sender_id = message.get("sender_id")
        sender_email = message.get("sender_email", "")
        if sender_id == self._bot_user_id or sender_email == self.email:
            return

        recipient = message.get("display_recipient")
        if isinstance(recipient, str) and recipient != self.stream:
            return

        topic = message.get("topic") or message.get("subject") or ""
        reply = _message_text(str(message.get("content", "")))
        if not topic or not reply:
            return

        pending = await self.state.list_pending_in_topic(topic)
        if not pending:
            return

        request = pending[0]
        await self.state.update_status(
            request.request_id,
            STATUS_COMPLETED,
            response_text=reply,
        )
        log.info(
            "Zulip reply resolved request_id=%s topic=%s reply_len=%d",
            request.request_id,
            topic,
            len(reply),
        )


def _create_client(*, site: str, email: str, api_key: str) -> Any:
    import zulip

    return zulip.Client(
        email=email,
        api_key=api_key,
        site=site,
        client="afk-mode-bridge",
    )


def _require_success(response: dict[str, Any], action: str) -> None:
    if response.get("result") != "success":
        # Do not log request data or credentials; Zulip's `msg` is safe API
        # diagnostics and does not include the bot API key.
        raise RuntimeError(f"Zulip failed to {action}: {response.get('msg', 'unknown error')}")

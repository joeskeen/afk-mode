import tempfile
from pathlib import Path

import pytest

from afk_mode_bridge.state import StateStore, STATUS_ASYNC_FALLBACK, STATUS_COMPLETED
from afk_mode_bridge.zulip_bot import ZulipBot


@pytest.fixture
async def store():
    db_file = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    db_file.close()
    state = StateStore(db_file.name)
    await state.init()
    yield state
    Path(db_file.name).unlink(missing_ok=True)


class FakeZulipClient:
    def __init__(self):
        self.sent = []

    def send_message(self, message):
        self.sent.append(message)
        return {"result": "success", "id": 441}


async def test_post_fallback_sends_to_configured_stream_and_topic(store):
    client = FakeZulipClient()
    bot = ZulipBot(
        state=store,
        site="https://zulip.example.test",
        email="agent-bot@example.test",
        api_key="test-only",
        stream="agent",
        client=client,
    )
    bot.enabled = True

    message_id, topic = await bot.post_fallback(
        source_agent="mcp-client-a",
        request_id="request-123",
        topic="billing migration",
        prompt_text="Should we proceed?",
        reason="phone call was unanswered",
    )

    assert message_id == 441
    assert topic == "billing migration"
    assert client.sent == [
        {
            "type": "stream",
            "to": "agent",
            "topic": "billing migration",
            "content": (
                "**[mcp-client-a]** I couldn't reach you by phone. "
                "Reply in this topic with your answer.\n\n"
                "Should we proceed?\n\nRequest ID: `request-123`"
            ),
        }
    ]


async def test_typed_reply_completes_oldest_pending_request(store: StateStore):
    first = await store.create_request(
        source_agent="test", topic="shared topic", urgency="high", prompt_text="one"
    )
    second = await store.create_request(
        source_agent="test", topic="shared topic", urgency="high", prompt_text="two"
    )
    await store.update_status(first.request_id, STATUS_ASYNC_FALLBACK)
    await store.update_status(second.request_id, STATUS_ASYNC_FALLBACK)
    bot = ZulipBot(
        state=store,
        site="https://zulip.example.test",
        email="agent-bot@example.test",
        api_key="test-only",
        client=FakeZulipClient(),
    )
    bot._bot_user_id = 1

    await bot._handle_message(
        {
            "sender_id": 2,
            "display_recipient": "agent",
            "subject": "shared topic",
            "content": "<p>Use the <strong>blue</strong> button.</p>",
        }
    )

    completed_first = await store.get(first.request_id)
    pending_second = await store.get(second.request_id)
    assert completed_first is not None
    assert completed_first.status == STATUS_COMPLETED
    assert completed_first.response_text == "Use the blue button."
    assert pending_second is not None
    assert pending_second.status == STATUS_ASYNC_FALLBACK


async def test_bot_ignores_its_own_messages(store: StateStore):
    pending = await store.create_request(
        source_agent="test", topic="topic", urgency="high", prompt_text="question"
    )
    await store.update_status(pending.request_id, STATUS_ASYNC_FALLBACK)
    bot = ZulipBot(
        state=store,
        site="https://zulip.example.test",
        email="agent-bot@example.test",
        api_key="test-only",
        client=FakeZulipClient(),
    )
    bot._bot_user_id = 1

    await bot._handle_message(
        {
            "sender_id": 1,
            "display_recipient": "agent",
            "subject": "topic",
            "content": "<p>Bot's own fallback post</p>",
        }
    )

    unchanged = await store.get(pending.request_id)
    assert unchanged is not None
    assert unchanged.status == STATUS_ASYNC_FALLBACK
    assert unchanged.response_text is None

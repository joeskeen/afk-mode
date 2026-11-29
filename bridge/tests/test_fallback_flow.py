import tempfile
from pathlib import Path

import pytest

from afk_mode_bridge.state import (
    AsyncCallLock,
    StateStore,
    STATUS_ASYNC_FALLBACK,
    STATUS_DELIVERY_FAILED,
)
from afk_mode_bridge.voice_path import VoicePath


@pytest.fixture
async def store():
    db_file = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    db_file.close()
    state = StateStore(db_file.name)
    await state.init()
    yield state
    Path(db_file.name).unlink(missing_ok=True)


class FakeAudio:
    class Config:
        human_name = ""
        asterisk_caller_id_name = "AFK Mode"
        asterisk_caller_id_number = "1000"

    cfg = Config()

    async def synthesize(self, *_args):
        return None

    async def wait_for_recording(self, *_args, **_kwargs):
        return None


class FakeAMI:
    def __init__(self):
        self.calls = []

    async def originate_call(self, **_kwargs):
        self.calls.append(_kwargs)
        return {"Response": "Success"}


class FakeZulip:
    def __init__(self):
        self.calls = []

    async def post_fallback(self, **kwargs):
        self.calls.append(kwargs)
        return 81, kwargs["topic"]


async def test_unanswered_voice_call_posts_fallback_and_records_message(store):
    request = await store.create_request(
        source_agent="mcp-client-test",
        topic="topic-a",
        urgency="high",
        prompt_text="Choose A or B?",
    )
    zulip = FakeZulip()
    ami = FakeAMI()
    voice = VoicePath(
        state=store,
        audio=FakeAudio(),
        ami=ami,
        call_lock=AsyncCallLock(),
        zulip=zulip,
        recording_wait_timeout=0.01,
    )

    await voice.drive(request)

    stored = await store.get(request.request_id)
    assert stored is not None
    assert stored.status == STATUS_ASYNC_FALLBACK
    assert stored.zulip_topic == "topic-a"
    assert stored.zulip_message_id == 81
    assert zulip.calls[0]["prompt_text"] == "Choose A or B?"
    assert ami.calls[0]["caller_id"] == '"AFK Mode" <1000>'


async def test_unanswered_call_fails_cleanly_when_zulip_is_not_configured(store):
    request = await store.create_request(
        source_agent="mcp-client-test",
        topic="topic-a",
        urgency="high",
        prompt_text="Choose A or B?",
    )
    voice = VoicePath(
        state=store,
        audio=FakeAudio(),
        ami=FakeAMI(),
        call_lock=AsyncCallLock(),
        recording_wait_timeout=0.01,
    )

    await voice.drive(request)

    stored = await store.get(request.request_id)
    assert stored is not None
    assert stored.status == STATUS_DELIVERY_FAILED
    assert stored.response_text == "Zulip fallback is not configured."

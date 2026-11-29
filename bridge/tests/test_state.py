"""Tests for StateStore + AsyncCallLock.

Uses an in-memory SQLite path so each test starts from a fresh fixture.
"""
import asyncio
import sqlite3
import tempfile
import time
from pathlib import Path

import pytest

from afk_mode_bridge.state import (
    AsyncCallLock,
    StateStore,
    STATUS_ASYNC_FALLBACK,
    STATUS_COMPLETED,
    STATUS_REQUESTED,
    STATUS_SYNTHESIZING,
)


@pytest.fixture
async def store():
    f = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    f.close()
    s = StateStore(f.name)
    await s.init()
    yield s
    Path(f.name).unlink(missing_ok=True)


async def test_create_and_get(store: StateStore):
    rec = await store.create_request(
        source_agent="test",
        topic="t1",
        urgency="high",
        prompt_text="hi",
        context_label="project alpha",
    )
    assert rec.status == STATUS_REQUESTED
    assert rec.request_id
    fetched = await store.get(rec.request_id)
    assert fetched is not None
    assert fetched.prompt_text == "hi"
    assert fetched.context_label == "project alpha"


async def test_migrates_existing_requests_table_with_context_label():
    db_file = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    db_file.close()
    with sqlite3.connect(db_file.name) as conn:
        conn.executescript("""
            CREATE TABLE requests (
                request_id TEXT PRIMARY KEY,
                source_agent TEXT NOT NULL,
                topic TEXT NOT NULL,
                urgency TEXT NOT NULL,
                prompt_text TEXT NOT NULL,
                status TEXT NOT NULL,
                response_text TEXT,
                zulip_topic TEXT,
                zulip_message_id INTEGER,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                completion_event_path TEXT
            );
            INSERT INTO requests VALUES (
                'old-request', 'test', 'topic', 'high', 'question',
                'STATE_REQUESTED', NULL, NULL, NULL, 1, 1, NULL
            );
        """)

    store = StateStore(db_file.name)
    await store.init()
    existing = await store.get("old-request")
    assert existing is not None
    assert existing.context_label == ""
    Path(db_file.name).unlink(missing_ok=True)


async def test_update_status(store: StateStore):
    rec = await store.create_request(
        source_agent="test", topic="t1", urgency="high", prompt_text="hi"
    )
    await store.update_status(rec.request_id, STATUS_COMPLETED, response_text="yo")
    fetched = await store.get(rec.request_id)
    assert fetched.status == STATUS_COMPLETED
    assert fetched.response_text == "yo"


async def test_update_status_leaves_unspecified_fields_unchanged(store: StateStore):
    rec = await store.create_request(
        source_agent="test", topic="t1", urgency="high", prompt_text="hi"
    )
    await store.update_status(rec.request_id, STATUS_SYNTHESIZING)
    fetched = await store.get(rec.request_id)
    assert fetched is not None
    assert fetched.status == STATUS_SYNTHESIZING
    assert fetched.response_text is None
    assert fetched.zulip_topic is None
    assert fetched.zulip_message_id is None


async def test_zulip_delivery_metadata_does_not_change_status(store: StateStore):
    rec = await store.create_request(
        source_agent="test", topic="topic", urgency="high", prompt_text="hi"
    )
    await store.update_status(rec.request_id, STATUS_COMPLETED, response_text="typed reply")
    await store.update_zulip_message(
        rec.request_id,
        topic="topic",
        message_id=42,
    )

    fetched = await store.get(rec.request_id)
    assert fetched is not None
    assert fetched.status == STATUS_COMPLETED
    assert fetched.response_text == "typed reply"
    assert fetched.zulip_topic == "topic"
    assert fetched.zulip_message_id == 42


async def test_list_pending_in_topic_order(store: StateStore):
    """Oldest first."""
    r1 = await store.create_request(
        source_agent="a", topic="t", urgency="high", prompt_text="1"
    )
    await store.update_status(r1.request_id, STATUS_ASYNC_FALLBACK)
    r2 = await store.create_request(
        source_agent="a", topic="t", urgency="high", prompt_text="2"
    )
    await store.update_status(r2.request_id, STATUS_ASYNC_FALLBACK)
    pending = await store.list_pending_in_topic("t")
    assert [p.request_id for p in pending] == [r1.request_id, r2.request_id]


async def test_call_lock_serializes():
    """Two enqueued handlers' awaits get unblocked one after the other."""
    db_file = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    db_file.close()
    s = StateStore(db_file.name)
    await s.init()
    lock = AsyncCallLock()

    seen: list[str] = []
    active_until = asyncio.Event()

    async def handler(req):
        seen.append(f"start:{req.prompt_text}")
        await active_until.wait()
        seen.append(f"end:{req.prompt_text}")

    dispatch = asyncio.create_task(lock.dispatch_loop(handler))

    r1 = await s.create_request(
        source_agent="a", topic="t", urgency="h", prompt_text="first"
    )
    e1 = await lock.enqueue(r1)
    await e1.wait()
    assert seen == ["start:first"]  # only one running at a time

    # Enqueue a second request while the first handler is still running.
    r2 = await s.create_request(
        source_agent="a", topic="t", urgency="h", prompt_text="second"
    )
    e2 = await lock.enqueue(r2)
    # Give it a beat to make sure it really hasn't started.
    await asyncio.sleep(0.05)
    assert seen == ["start:first"], "second handler must not start yet"

    # Now let the first finish; the second must proceed.
    active_until.set()
    await e2.wait()
    await asyncio.sleep(0.05)  # give dispatch_loop a tick to write 'end:second'
    assert seen == ["start:first", "end:first", "start:second", "end:second"]
    dispatch.cancel()
    try:
        await dispatch
    except asyncio.CancelledError:
        pass
    Path(db_file.name).unlink(missing_ok=True)


async def test_call_lock_cools_down_between_handlers():
    db_file = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    db_file.close()
    store = StateStore(db_file.name)
    await store.init()
    lock = AsyncCallLock(cooldown_seconds=0.05)
    started_at: list[float] = []

    async def handler(_request):
        started_at.append(time.monotonic())

    dispatch = asyncio.create_task(lock.dispatch_loop(handler))
    first = await store.create_request(
        source_agent="test", topic="cooldown", urgency="high", prompt_text="first"
    )
    first_event = await lock.enqueue(first)
    await first_event.wait()
    second = await store.create_request(
        source_agent="test", topic="cooldown", urgency="high", prompt_text="second"
    )
    second_event = await lock.enqueue(second)
    await second_event.wait()

    assert len(started_at) == 2
    assert started_at[1] - started_at[0] >= 0.045
    dispatch.cancel()
    try:
        await dispatch
    except asyncio.CancelledError:
        pass
    Path(db_file.name).unlink(missing_ok=True)

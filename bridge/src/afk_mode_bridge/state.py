"""SQLite-backed request store + single-slot FIFO Asterisk Call Lock.

The Call Lock serializes outbound phone calls: while one Human Request is
inside STATE_RINGING / IN_CALL / TRANSCRIBING, the next request is queued
FIFO. Each request's enqueue() returns an asyncio.Event that fires when
this request becomes the active in the lock.

Decisions baked in (see plan.md §4 and ADR 0001):
  * Strict serial, single active call at a time (Q9)
  * Voice-first even for queued requests (Q9)
  * PAUSED_WAITING_FOR_USER persists indefinitely; no timeout (Q10)
  * Oldest pending request in a topic is resolved by a Zulip reply (Q8)
"""
import asyncio
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


# Status state-machine labels
STATUS_REQUESTED = "STATE_REQUESTED"
STATUS_SYNTHESIZING = "STATE_SYNTHESIZING"
STATUS_RINGING = "STATE_RINGING"
STATUS_IN_CALL = "STATE_IN_CALL"
STATUS_TRANSCRIBING = "STATE_TRANSCRIBING"
STATUS_ASYNC_FALLBACK = "STATE_ASYNC_FALLBACK"
STATUS_COMPLETED = "STATE_COMPLETED"
STATUS_DELIVERY_FAILED = "STATE_DELIVERY_FAILED"

ALL_STATUSES = {
    STATUS_REQUESTED,
    STATUS_SYNTHESIZING,
    STATUS_RINGING,
    STATUS_IN_CALL,
    STATUS_TRANSCRIBING,
    STATUS_ASYNC_FALLBACK,
    STATUS_COMPLETED,
    STATUS_DELIVERY_FAILED,
}


class _Unset:
    """Sentinel for optional update fields that should be left unchanged."""


_UNSET = _Unset()


@dataclass(frozen=True)
class RequestRecord:
    request_id: str
    source_agent: str
    topic: str
    urgency: str
    prompt_text: str
    context_label: str
    status: str
    response_text: str | None
    zulip_topic: str | None
    zulip_message_id: int | None
    created_at: float
    updated_at: float


SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    request_id TEXT PRIMARY KEY,
    source_agent TEXT NOT NULL,
    topic TEXT NOT NULL,
    urgency TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    context_label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    response_text TEXT,
    zulip_topic TEXT,
    zulip_message_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    completion_event_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status);
CREATE INDEX IF NOT EXISTS idx_requests_topic ON requests(topic);
CREATE INDEX IF NOT EXISTS idx_requests_zulip ON requests(zulip_topic) WHERE status = 'STATE_ASYNC_FALLBACK';
"""


class StateStore:
    """Thread-safe SQLite store. asyncio tasks will await a single `_lock`. """

    def __init__(self, path: str):
        self.path = path
        self._init_lock = asyncio.Lock()
        self._initialized = False

    async def init(self) -> None:
        if self._initialized:
            return
        async with self._init_lock:
            if self._initialized:
                return
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.executescript(SCHEMA)
                columns = {
                    row["name"] for row in conn.execute("PRAGMA table_info(requests)")
                }
                if "context_label" not in columns:
                    conn.execute(
                        "ALTER TABLE requests "
                        "ADD COLUMN context_label TEXT NOT NULL DEFAULT ''"
                    )
            self._initialized = True

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
        finally:
            conn.close()

    async def create_request(
        self,
        *,
        source_agent: str,
        topic: str,
        urgency: str,
        prompt_text: str,
        context_label: str = "",
    ) -> RequestRecord:
        await self.init()
        request_id = uuid.uuid4().hex
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO requests "
                "(request_id, source_agent, topic, urgency, prompt_text, context_label, status, "
                " created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    request_id, source_agent, topic, urgency, prompt_text, context_label,
                    STATUS_REQUESTED, now, now,
                ),
            )
        return RequestRecord(
            request_id=request_id,
            source_agent=source_agent,
            topic=topic,
            urgency=urgency,
            prompt_text=prompt_text,
            context_label=context_label,
            status=STATUS_REQUESTED,
            response_text=None,
            zulip_topic=None,
            zulip_message_id=None,
            created_at=now,
            updated_at=now,
        )

    async def update_status(
        self,
        request_id: str,
        status: str,
        response_text: str | None | _Unset = _UNSET,
        zulip_topic: str | None | _Unset = _UNSET,
        zulip_message_id: int | None | _Unset = _UNSET,
    ) -> None:
        if status not in ALL_STATUSES:
            raise ValueError(f"unknown status: {status}")

        # Build a dynamic SET clause so we only update what's explicitly passed.
        sets: list[str] = ["status = ?", "updated_at = ?"]
        vals: list[object] = [status, time.time()]

        if response_text is not _UNSET:
            sets.append("response_text = ?")
            vals.append(response_text)
        if zulip_topic is not _UNSET:
            sets.append("zulip_topic = ?")
            vals.append(zulip_topic)
        if zulip_message_id is not _UNSET:
            sets.append("zulip_message_id = ?")
            vals.append(zulip_message_id)

        vals.append(request_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE requests SET {', '.join(sets)} WHERE request_id = ?",
                vals,
            )

    async def update_zulip_message(
        self,
        request_id: str,
        *,
        topic: str,
        message_id: int,
    ) -> None:
        """Store Zulip delivery metadata without overwriting a fast reply."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE requests SET zulip_topic = ?, zulip_message_id = ?, updated_at = ? "
                "WHERE request_id = ?",
                (topic, message_id, time.time(), request_id),
            )

    async def get(self, request_id: str) -> RequestRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM requests WHERE request_id = ?", (request_id,)
            ).fetchone()
        if not row:
            return None
        return RequestRecord(
            request_id=row["request_id"],
            source_agent=row["source_agent"],
            topic=row["topic"],
            urgency=row["urgency"],
            prompt_text=row["prompt_text"],
            context_label=row["context_label"],
            status=row["status"],
            response_text=row["response_text"],
            zulip_topic=row["zulip_topic"],
            zulip_message_id=row["zulip_message_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def list_pending_in_topic(self, topic: str) -> list[RequestRecord]:
        """All PAUSED_WAITING_FOR_USER requests for this topic, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM requests "
                "WHERE status = ? AND COALESCE(zulip_topic, topic) = ? "
                "ORDER BY created_at ASC",
                (STATUS_ASYNC_FALLBACK, topic),
            ).fetchall()
        return [_row_to_record(r) for r in rows]


def _row_to_record(row: sqlite3.Row) -> RequestRecord:
    return RequestRecord(
        request_id=row["request_id"],
        source_agent=row["source_agent"],
        topic=row["topic"],
        urgency=row["urgency"],
        prompt_text=row["prompt_text"],
        context_label=row["context_label"],
        status=row["status"],
        response_text=row["response_text"],
        zulip_topic=row["zulip_topic"],
        zulip_message_id=row["zulip_message_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class AsyncCallLock:
    """Single-slot FIFO Asterisk Call Lock.

    Enqueue() returns an asyncio.Event that fires when this request becomes
    the active in the lock (the dispatch_loop is calling handler(request) for
    it right now). The handler is responsible for transitioning the request
    to terminal or paused states; once it returns, the next request's event fires.
    """

    def __init__(self, cooldown_seconds: float = 0.0) -> None:
        self._pending: list[tuple[asyncio.Event, RequestRecord]] = []
        self._wake = asyncio.Event()
        self._wake.set()  # initially awake so dispatch_loop fetches first entry
        self._dispatching = False
        self._cooldown_seconds = max(0.0, cooldown_seconds)
        self._last_handler_finished_at: float | None = None

    async def enqueue(self, request: RequestRecord) -> asyncio.Event:
        """Queue a request at the tail; return an Event that fires when this
        request reaches the head and the handler is invoked for it."""
        event = asyncio.Event()
        self._pending.append((event, request))
        self._wake.set()
        return event

    async def dispatch_loop(self, handler) -> None:
        """Run forever, calling handler(request) for each entry in FIFO order."""
        while True:
            # Block while idle or while another handler is running.
            while not self._pending or self._dispatching:
                self._wake.clear()
                await self._wake.wait()

            if self._last_handler_finished_at is not None:
                remaining = self._cooldown_seconds - (
                    time.monotonic() - self._last_handler_finished_at
                )
                if remaining > 0:
                    await asyncio.sleep(remaining)

            self._dispatching = True
            event, request = self._pending.pop(0)
            event.set()
            try:
                await handler(request)
            finally:
                self._dispatching = False
                self._last_handler_finished_at = time.monotonic()
                self._wake.set()

    def queue_depth(self) -> int:
        return len(self._pending)

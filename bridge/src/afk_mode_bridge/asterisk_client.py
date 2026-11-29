"""Async AMI client.

Just two responsibilities:
  1. Send Action requests and return their responses.
  2. Surface events to a single event handler.

We don't keep a long-lived AMI session-aware call-state machine inside
this module; the bridge's tools.py drives state transitions from outside.
"""
import asyncio
import logging

log = logging.getLogger("afk_mode_bridge.asterisk")


class AMIClient:
    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        secret: str,
        *,
        target_ext: str = "1001",
        context: str = "from-baresip",
        ring_timeout_seconds: float = 30.0,
    ):
        self.host = host
        self.port = port
        self.user = user
        self.secret = secret
        self.target_ext = target_ext
        self.context = context
        self.ring_timeout_seconds = ring_timeout_seconds
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._action_futures: dict[str, asyncio.Future] = {}
        self._event_listeners: list[asyncio.Queue] = []
        self._connected_evt = asyncio.Event()
        self._read_task: asyncio.Task | None = None
        self._action_seq = 0
        self._closed = False

    def subscribe_events(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._event_listeners.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        try:
            self._event_listeners.remove(q)
        except ValueError:
            pass

    async def connect(self) -> None:
        reader, writer = await asyncio.open_connection(self.host, self.port)
        self._reader, self._writer = reader, writer

        # Start reader task FIRST so the Login response gets dispatched.
        self._read_task = asyncio.create_task(self._read_forever())

        # Login
        resp = await self._send_action({
            "Action": "Login",
            "Username": self.user,
            "Secret": self.secret,
            "Events": "on",
        })
        if resp.get("Response") != "Success":
            self._read_task.cancel()
            writer.close()
            raise RuntimeError(f"AMI login failed: {resp}")

        self._connected_evt.set()
        log.info("AMI connected to %s:%s", self.host, self.port)

    async def close(self) -> None:
        self._closed = True
        if self._writer is not None and not self._writer.is_closing():
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    async def _send_action(self, action: dict, timeout: float = 10.0) -> dict:
        if self._writer is None:
            raise RuntimeError("AMI not connected")
        action_id = action.get("ActionID", "")
        if not action_id:
            self._action_seq += 1
            action_id = f"bridge-{self._action_seq}"
            action["ActionID"] = action_id

        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._action_futures[action_id] = fut

        msg = "\r\n".join(f"{k}: {v}" for k, v in action.items()) + "\r\n\r\n"
        self._writer.write(msg.encode())
        await self._writer.drain()

        return await asymp_wait(fut, timeout=timeout)

    async def _read_forever(self) -> None:
        assert self._reader is not None
        buf = ""
        try:
            while not self._closed:
                chunk = await self._reader.read(4096)
                if not chunk:
                    raise ConnectionError("AMI socket closed")
                buf += chunk.decode("utf-8", errors="replace")
                while "\r\n\r\n" in buf:
                    msg, buf = buf.split("\r\n\r\n", 1)
                    self._dispatch(msg)
        except Exception as exc:  # noqa: BLE001
            log.warning("AMI read loop ended: %r", exc)
            for fut in list(self._action_futures.values()):
                if not fut.done():
                    fut.set_exception(exc)
            self._action_futures.clear()

    def _dispatch(self, msg: str) -> None:
        kv = {}
        for line in msg.split("\r\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                kv[k.strip()] = v.strip()
        if "Response" in kv and "ActionID" in kv:
            action_id = kv.get("ActionID", "")
            fut = self._action_futures.pop(action_id, None)
            if fut is not None and not fut.done():
                fut.set_result(kv)
            return
        if "Event" in kv:
            event_type = kv.get("Event", "")
            for q in list(self._event_listeners):
                try:
                    q.put_nowait((event_type, kv))
                except asyncio.QueueFull:
                    pass  # drop; we read in tool-loop, not here

    async def originate_call(self, request_id: str, caller_id: str | None = None) -> dict:
        """Originate PJSIP/<extension> and wait for the bounded AMI result.

        The channel variable REQUEST_ID lets the dialplan play the matching WAV.
        Asterisk's Timeout is in milliseconds; the AMI wait adds a small margin.
        """
        action_id = f"orig-{request_id}"
        action = {
            "Action": "Originate",
            "ActionID": action_id,
            "Channel": f"PJSIP/{self.target_ext}",
            "Exten": "s",
            "Context": self.context,
            "Priority": "1",
            "Variable": f"REQUEST_ID={request_id}",
            "Timeout": str(int(self.ring_timeout_seconds * 1000)),
            "Async": "no",
        }
        if caller_id:
            action["CallerID"] = caller_id
        response = await self._send_action(
            action,
            timeout=self.ring_timeout_seconds + 10.0,
        )
        if response.get("Response") != "Success":
            message = response.get("Message", "AMI Originate failed")
            raise RuntimeError(message)
        return response


async def asymp_wait(fut: asyncio.Future, timeout: float):
    try:
        return await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise RuntimeError("AMI action timed out") from exc

"""Voice-path orchestration.

The dispatch_loop in state.AsyncCallLock drives one Human Request at a time
through here. This module owns the transitions:

  STATE_REQUESTED
    -> STATE_SYNTHESIZING   (TTS writes  <id>_q.wav)
    -> STATE_RINGING         (AMI Originate returns)
    -> wait for A-side WAV   (file appears within recording timeout)
       -> if it appears:  STATE_TRANSCRIBING -> STATE_COMPLETED
       -> if it doesn't: STATE_ASYNC_FALLBACK -> Zulip topic, await typed reply

Zulip is used only for low-urgency requests or when a voice attempt fails;
spoken transcripts are never posted to Zulip.
"""
import logging

from .audio import AudioPipeline
from .asterisk_client import AMIClient
from .state import (
    AsyncCallLock,
    RequestRecord,
    StateStore,
    STATUS_ASYNC_FALLBACK,
    STATUS_COMPLETED,
    STATUS_DELIVERY_FAILED,
    STATUS_RINGING,
    STATUS_SYNTHESIZING,
    STATUS_TRANSCRIBING,
)
from .zulip_bot import ZulipBot

log = logging.getLogger("afk_mode_bridge.voice")


def _spoken_prompt(
    prompt_text: str,
    context_label: str,
    human_name: str,
) -> str:
    label = " ".join(context_label.split())[:80]
    name = human_name.strip()
    greeting = f"Hi {name}," if name else "Hi,"
    if label:
        intro = f"{greeting} this is your agent working on {label}. I had a question for you."
    else:
        intro = f"{greeting} your agent has a question for you."
    return f"{intro} {prompt_text.strip()}"


class VoicePath:
    """Drives one request through the voice path; the call lock ensures only
    one is active at any given time."""

    def __init__(
        self,
        *,
        state: StateStore,
        audio: AudioPipeline,
        ami: AMIClient,
        call_lock: AsyncCallLock,
        zulip: ZulipBot | None = None,
        recording_wait_timeout: float = 600.0,
    ):
        self.state = state
        self.audio = audio
        self.ami = ami
        self.call_lock = call_lock
        self.zulip = zulip
        self.recording_wait_timeout = recording_wait_timeout

    async def drive(self, request: RequestRecord) -> None:
        """Run the call lock handler. Caller (dispatch_loop) invokes this exactly
        once per request that reaches the head of the queue.

        Returns after the voice attempt and any fallback delivery have reached
        a completed, paused, or delivery-failed state. The MCP tool waits for a
        completion or typed Zulip reply, and surfaces delivery errors.
        """
        request_id = request.request_id
        log.info("drive start request_id=%s", request_id)

        if request.urgency == "low":
            await self._send_fallback(request, reason="low urgency")
            return

        # 1. TTS
        try:
            await self.state.update_status(request_id, STATUS_SYNTHESIZING)
            await self.audio.synthesize(
                request_id,
                _spoken_prompt(
                    request.prompt_text,
                    request.context_label,
                    self.audio.cfg.human_name,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("TTS failed: %s", exc)
            await self._mark_delivery_failed(request_id, "Could not synthesize the phone prompt.")
            return

        # 2. Originate the call; AMI waits for answer/no-answer up to the timeout.
        try:
            await self.state.update_status(request_id, STATUS_RINGING)
            await self.ami.originate_call(
                request_id=request_id,
                caller_id=(
                    f'"{self.audio.cfg.asterisk_caller_id_name}" '
                    f"<{self.audio.cfg.asterisk_caller_id_number}>"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("Originate failed: %s", exc)
            await self._send_fallback(request, reason="phone call failed")
            return

        # 3. Wait for the A-side recording to materialize on disk.
        # If the user picks up, TTS plays, beep, recording starts, user talks,
        # hangs up. Record() writes the wav at the hangup. If NOANSWER,
        # nothing appears and we timeout.
        rec = await self.audio.wait_for_recording(
            request_id, timeout=self.recording_wait_timeout
        )
        if rec is None:
            log.info(
                "no recording; turning to fallback request_id=%s topic=%s",
                request_id,
                request.topic,
            )
            await self._send_fallback(request, reason="phone call was unanswered")
            return

        # 4. Transcribe
        try:
            await self.state.update_status(request_id, STATUS_TRANSCRIBING)
            text = await self.audio.transcribe(rec)
        except Exception as exc:  # noqa: BLE001
            log.exception("STT failed: %s", exc)
            await self._mark_delivery_failed(
                request_id,
                "The phone reply was recorded but could not be transcribed.",
            )
            return

        # 5. Mark complete with the transcribed response text.
        await self.state.update_status(
            request_id, STATUS_COMPLETED, response_text=text
        )
        log.info(
            "drive end request_id=%s status=COMPLETED reply_len=%d",
            request_id, len(text),
        )

        # 6. Clean up audio unless debug flag.
        await self.audio.cleanup(request_id)

    async def _send_fallback(self, request: RequestRecord, *, reason: str) -> None:
        """Publish the unanswered request, then wait for a typed Zulip reply."""
        request_id = request.request_id
        topic = " ".join(request.topic.split()) or "general"
        await self.state.update_status(
            request_id,
            STATUS_ASYNC_FALLBACK,
            zulip_topic=topic,
        )
        if self.zulip is None:
            await self._mark_delivery_failed(request_id, "Zulip fallback is not configured.")
            return

        try:
            message_id, topic = await self.zulip.post_fallback(
                source_agent=request.source_agent,
                request_id=request_id,
                topic=topic,
                prompt_text=request.prompt_text,
                reason=reason,
            )
            # Do not rewrite status here: the user may have replied while the
            # send-message call was returning.
            await self.state.update_zulip_message(
                request_id,
                topic=topic,
                message_id=message_id,
            )
            log.info(
                "fallback delivered request_id=%s reason=%s topic=%s",
                request_id,
                reason,
                topic,
            )
        except Exception:  # noqa: BLE001
            log.exception("Zulip fallback failed request_id=%s", request_id)
            await self._mark_delivery_failed(request_id, "Could not deliver the Zulip fallback.")

    async def _mark_delivery_failed(self, request_id: str, message: str) -> None:
        await self.state.update_status(
            request_id,
            STATUS_DELIVERY_FAILED,
            response_text=message,
        )

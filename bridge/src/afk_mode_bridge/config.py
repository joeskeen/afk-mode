"""Configuration loaded from env vars via varlock (see bridge/.env.schema).

This module no longer parses .env manually — varlock validates, coerces, and
injects env vars via the generated `env.py` module (the `ENV` singleton).

We still wrap the varlock-provided dict in a typed Config dataclass so the
rest of the bridge sees `int` ports, `bool` flags, etc., instead of strings.
"""
from dataclasses import dataclass

from . import env as _varlock_env


@dataclass(frozen=True)
class Config:
    bind_host: str
    bind_port: int
    bearer_token: str | None

    asterisk_ami_host: str
    asterisk_ami_port: int
    asterisk_ami_user: str
    asterisk_ami_secret: str
    asterisk_dial_target: str
    asterisk_target_extension: str
    asterisk_context: str
    asterisk_caller_id_name: str
    asterisk_caller_id_number: str
    asterisk_ring_timeout_seconds: float
    human_name: str

    shared_audio_dir: str
    sqlite_path: str
    tts_voice_model: str
    stt_model: str
    debug_keep_audio: bool
    zulip_site: str
    zulip_bot_email: str
    zulip_bot_api_key: str
    zulip_stream: str

    @classmethod
    def from_env(cls) -> "Config":
        e = _varlock_env.ENV  # varlock-managed singleton

        # ASTERISK_DIAL_TARGET looks like 'sip:1001@<host>:5060' — extract the
        # extension so the bridge can pass it in AMI Originate calls.
        target_ext = e.ASTERISK_DIAL_TARGET.split(":", 1)[1].split("@", 1)[0]

        return cls(
            bind_host=e.BRIDGE_BIND_HOST,
            bind_port=int(e.BRIDGE_BIND_PORT),
            bearer_token=e.BRIDGE_TOKEN or None,
            asterisk_ami_host=e.ASTERISK_AMI_HOST,
            asterisk_ami_port=int(e.ASTERISK_AMI_PORT),
            asterisk_ami_user=e.ASTERISK_AMI_USER,
            asterisk_ami_secret=e.ASTERISK_AMI_SECRET,
            asterisk_dial_target=e.ASTERISK_DIAL_TARGET,
            asterisk_target_extension=target_ext,
            asterisk_context=e.ASTERISK_CONTEXT,
            asterisk_caller_id_name=e.ASTERISK_CALLER_ID_NAME,
            asterisk_caller_id_number=e.ASTERISK_CALLER_ID_NUMBER,
            asterisk_ring_timeout_seconds=float(e.ASTERISK_RING_TIMEOUT_SECONDS),
            human_name=e.HUMAN_NAME or "",
            shared_audio_dir=e.SHARED_AUDIO_DIR,
            sqlite_path=e.SQLITE_PATH,
            tts_voice_model=e.TTS_VOICE_MODEL,
            stt_model=e.STT_MODEL,
            debug_keep_audio=_coerce_bool(e.BRIDGE_DEBUG_KEEP_AUDIO),
            zulip_site=e.ZULIP_SITE or "",
            zulip_bot_email=e.ZULIP_BOT_EMAIL or "",
            zulip_bot_api_key=e.ZULIP_BOT_API_KEY or "",
            zulip_stream=e.ZULIP_STREAM or "agent",
        )


def _coerce_bool(s: bool | str) -> bool:
    """Accept Varlock booleans and legacy string-form values."""
    if isinstance(s, bool):
        return s
    s = s.strip().lower()
    if s in ("true", "1", "yes", "on"):
        return True
    if s in ("false", "0", "no", "off", ""):
        return False
    raise ValueError(f"cannot coerce {s!r} to bool")

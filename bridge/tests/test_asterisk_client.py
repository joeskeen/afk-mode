import pytest

from afk_mode_bridge.asterisk_client import AMIClient


async def test_originate_uses_pjsip_and_explicit_ring_timeout(monkeypatch):
    client = AMIClient(
        "127.0.0.1",
        5038,
        "bridge",
        "unused-in-test",
        ring_timeout_seconds=30,
    )
    captured = {}

    async def send_action(action, timeout=10.0):
        captured.update(action=action, timeout=timeout)
        return {"Response": "Success"}

    monkeypatch.setattr(client, "_send_action", send_action)
    await client.originate_call("request-123")

    assert captured["action"]["Channel"] == "PJSIP/1001"
    assert captured["action"]["Timeout"] == "30000"
    assert captured["action"]["Async"] == "no"
    assert captured["timeout"] == 40


async def test_originate_failure_raises(monkeypatch):
    client = AMIClient("127.0.0.1", 5038, "bridge", "unused-in-test")

    async def send_action(action, timeout=10.0):
        return {"Response": "Failure", "Message": "no registered endpoint"}

    monkeypatch.setattr(client, "_send_action", send_action)
    with pytest.raises(RuntimeError, match="no registered endpoint"):
        await client.originate_call("request-456")

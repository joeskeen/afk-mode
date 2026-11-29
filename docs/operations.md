# Operations

## Zulip bot configuration

Use a dedicated **Generic Bot**, not an Incoming Webhook. The bridge needs to
send fallback messages and receive replies. Add the bot to the `agent` stream
(or the stream configured by `ZULIP_STREAM`). For a private stream, invite the
bot explicitly.

Store the bot email and API key in the local Varlock-managed `.env` file. The
API key is sensitive: never put it in a tracked file, command-line argument,
or chat. Set `ZULIP_SITE` to the server's HTTPS URL; `ZULIP_STREAM` defaults to
`agent`.

The bot subscribes to the configured stream on startup if it has permission.
Look for `Zulip fallback ready stream=agent` in the bridge log. If credentials
are missing or invalid, voice calls continue to work, but fallback delivery
fails explicitly instead of leaving a request silently stuck.

Outgoing calls use `ASTERISK_CALLER_ID_NAME` and
`ASTERISK_CALLER_ID_NUMBER` for the SIP caller ID display (defaults: `AFK Mode`
and `1000`).

## Rebuild or restart the bridge

Run Compose through Varlock so the encrypted API key is injected. From the
project directory, only recreate the bridge after confirming no live call is in
progress; this disconnects MCP clients currently waiting on an open tool call,
while request state remains in SQLite.

```sh
cd /path/to/afk-mode
varlock run '--' docker compose up -d --build --no-deps --force-recreate bridge
```

For temporary audio retention during a test, set the process override before
the same command:

```sh
cd /path/to/afk-mode
BRIDGE_DEBUG_KEEP_AUDIO=true varlock run '--' \
  docker compose up -d --build --no-deps --force-recreate bridge
```

Avoid leaving debug retention enabled longer than needed.

## Host-specific address values

The schemas intentionally leave these required values empty. Set them in the
ignored root `.env` on **each** deployment host:

- `ASTERISK_BIND`: the IPv4 address Asterisk binds to.
- `BRIDGE_BIND_HOST`: an IPv4 address reachable by MCP clients.
- `ASTERISK_DIAL_TARGET`: `sip:1001@<ASTERISK_BIND>:5060`.

The phone and MCP clients must be able to route to the configured addresses.
How that connectivity is provided is deployment-specific. Do not copy one
host's bind settings into another host's `.env`.

## Client endpoint configuration

Configure MCP clients with the bridge's reachable host address:

```text
http://<BRIDGE_BIND_HOST>:8843/mcp
```

The bridge reads the bearer secret as `BRIDGE_TOKEN`; client-side environment
configuration may use `AFK_MODE_BRIDGE_TOKEN`. Keep the values identical.
Configure baresip to register to `sip:1001@<ASTERISK_BIND>:5060` and use
`<ASTERISK_BIND>:5060;transport=udp` for Domain/Out. Allow SIP, RTP, and MCP
traffic only from the trusted network path used by the phone and clients.

Keep the previous deployment available until the phone and MCP clients work
through the new host. If Zulip runs on the same host, keep its Compose project
separate from afk-mode.

## End-to-end queued-call smoke test

Run this after deploying the rebuilt bridge image so
`/app/scripts/smoke_queued_fallback.py` is present in the container.

Run from a terminal that can stay open for the duration of both interactions:

```sh
cd /path/to/afk-mode
varlock run '--' docker compose exec -T bridge \
  python /app/scripts/smoke_queued_fallback.py
```

The script submits both requests back-to-back, then waits for their answers:

1. Answer the first call, say “one,” and hang up.
2. Leave the second call unanswered. It should ring for up to 30 seconds, then
   post its prompt to the `agent` stream.
3. Reply “two” in that Zulip topic. The second ticket should complete.

The smoke script prints ticket IDs and response lengths, not response text. It
waits indefinitely by default. If the calling terminal or agent has a hard
timeout, submit first and resume the wait later:

```sh
# Submit without holding the caller open; note both printed request IDs.
cd /path/to/afk-mode
varlock run '--' docker compose exec -T bridge \
  python /app/scripts/smoke_queued_fallback.py --submit-only

# Reattach later; check_human_response returns immediately if already completed.
varlock run '--' docker compose exec -T bridge \
  python /app/scripts/smoke_queued_fallback.py --wait-for REQUEST_ID_1 REQUEST_ID_2
```

An MCP client timeout does not cancel the stored request. If a waiter disconnects,
rerun `check_human_response` with the same ticket ID. The bridge has no way to
push a response to an agent that is no longer connected; the ticket is the
recovery mechanism.

## Diagnostics

Show recent lifecycle events without displaying message or response content:

```sh
cd /path/to/afk-mode
varlock run '--' docker compose logs --since 10m bridge \
  | grep -E 'Zulip fallback ready|fallback delivered|Zulip reply resolved|Originate failed'
```

Check request status and fallback metadata without printing prompt or reply text:

```sh
cd /path/to/afk-mode
varlock run '--' docker compose exec -T bridge python -c '
import sqlite3
c = sqlite3.connect("/var/lib/bridge/state.sqlite")
for row in c.execute("SELECT substr(request_id,1,8), status, zulip_topic, zulip_message_id, length(response_text) FROM requests ORDER BY created_at DESC LIMIT 10"):
    print(row)
'
```

The bridge logs request IDs and reply lengths only; it does not log Zulip reply
text. Do not inspect WAV contents unless debugging audio was explicitly requested.

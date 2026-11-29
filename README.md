# afk-mode

When an AI assistant needs your decision but you're away from your desk, it can
send you one question and bring your answer back into the conversation. For a
question, afk-mode calls your phone by default and speaks the question; you
answer aloud, and the assistant receives a transcription. Requests explicitly
marked low urgency go straight to Zulip. If you don't answer a call, or the
call fails, afk-mode also falls back to Zulip.

The assistant can wait for your reply or check back later using a request
ticket. Spoken answers are transcribed for the assistant and are **not** copied
into Zulip. The assistant should use afk-mode only when you've asked it to get a
response while you're away—not for ordinary back-and-forth conversation.

## How it works

```mermaid
flowchart TD
    A[AI assistant has a question] --> B[afk-mode]
    B --> C{How was the request marked?}
    C -->|Default: phone first| D[Call your phone and speak the question]
    D --> E{Do you answer?}
    E -->|Yes| F[You speak your answer]
    F --> G[Answer is transcribed]
    E -->|No, or call fails| H[Question is sent to Zulip]
    C -->|Low urgency| H
    H --> I[You reply in Zulip]
    G --> J[Answer returns to the AI assistant]
    I --> J
    J -->|Conversation continues, if needed| A
```

**Status:** Both the phone call and Zulip reply paths are implemented and have
passed a live end-to-end test.

## Prerequisites

- **Project files:** Git and a checkout of this repository. Run the commands
  below from the repository root.
- **Service host:** A Linux machine with [Docker Engine and Compose v2](https://docs.docker.com/engine/install/).
  This Compose setup uses host networking for SIP/RTP; Python and Asterisk are
  included in the built containers and do not need to be installed separately
  on the host.
- **Varlock CLI:** Install Varlock on the service host before running the
  commands below. Varlock manages the project's settings and secrets: it checks
  the configuration and supplies protected local values to Compose at runtime,
  helping keep secrets out of plaintext on disk and out of tracked files or
  command-line arguments.
  Follow the [Varlock installation guide](https://varlock.dev/getting-started/installation/).
- **Phone:** A phone with a SIP client that can register with Asterisk and use
  one of its configured audio codecs (Opus, G.711, or GSM). It must be able to
  reach the Asterisk address configured for the service. The setup example below
  uses baresip on Android.
- **Network access:** The phone and AI client need a network route to the
  service host. This could be the same LAN, a VPN such as Tailscale or
  WireGuard, or another private network. afk-mode does not provide or configure
  this connectivity.
- **AI client:** An MCP client that supports Streamable HTTP and bearer-auth
  headers. It must be able to reach the bridge address configured for the
  service.
- **For Zulip fallback:** A reachable Zulip server and a Generic Bot account
  with access to the configured stream. Zulip is an open-source chat platform
  that can be self-hosted, similar to Slack. afk-mode uses it to deliver typed
  questions and receive replies when a request is low urgency or a phone call
  goes unanswered. Without it, phone calls can still work, but fallback
  messages cannot be delivered.
- **First build and use:** Internet access from the service host to download
  container images and packages. The first voice request also downloads the
  configured speech models if they are not already present.

## Quick start

Before loading Varlock for a new host, set its `ASTERISK_BIND`,
`BRIDGE_BIND_HOST`, and `ASTERISK_DIAL_TARGET` values in that host's ignored
root `.env`. These are intentionally required without schema defaults so a
clone cannot accidentally bind to another machine's address. Also set
`ZULIP_SITE` if enabling the Zulip fallback.

```bash
cd /path/to/afk-mode
varlock load --agent
varlock run '--' docker compose up -d --build
varlock run '--' docker compose logs -f
```

Sensitive values belong in git-ignored Varlock value files such as the root
`.env` or a local shared values file. Do not paste secret values into chat.
`HUMAN_NAME` is optional; set it in a local Varlock value file to personalize
the greeting, or leave it unset for a generic greeting.
To enter the SIP password in baresip+, reveal it locally with
`varlock reveal BARSIP_PASSWORD`.

Configure your MCP-capable client to use the Streamable HTTP endpoint and
provide the shared bearer credential:

```text
URL: http://<BRIDGE_HOST>:8843/mcp
Authorization: Bearer <AFK_MODE_BRIDGE_TOKEN>
```

The server reads `BRIDGE_TOKEN`; set the same value as
`AFK_MODE_BRIDGE_TOKEN` in each client’s local Varlock values. The process
running your coding harness must inherit `AFK_MODE_BRIDGE_TOKEN` so its MCP
server can use the credential. For example, launch the harness through Varlock
with the token in an encrypted or prompt-backed entry in a local shared values
file:

```sh
varlock run --path ~/.env.shared -- YOUR_HARNESS_COMMAND
```

This keeps the token out of plaintext config files and command-line arguments.
The MCP tools are `ask_human`, `submit_human_request`, and
`check_human_response`. Use them only after the user explicitly requests an
asynchronous human response, and keep each request to one concise question.

When requests may come from concurrent workstreams, pass a short,
non-sensitive `context_label` (for example, the workspace name). The bridge
includes it in a standard spoken introduction before the question. Calls queued
behind another request now wait five seconds after the previous request ends.
Unanswered originated calls use a 30-second timeout. Set `HUMAN_NAME` in a
local Varlock value file to personalize the greeting; it is optional and
defaults to a generic greeting. The outgoing SIP caller ID defaults to
`AFK Mode` (number `1000`); set `ASTERISK_CALLER_ID_NAME` and
`ASTERISK_CALLER_ID_NUMBER` in the local `.env` to customize it.

## SIP phone setup (baresip on Android example)

Other SIP clients should work with equivalent account settings. Configure the
following in baresip on Android:

| Field      | Value                                       |
|------------|---------------------------------------------|
| SIP URI    | `sip:<BARSIP_EXTENSION>@<ASTERISK_HOST>:5060` |
| Domain/Out | `<ASTERISK_HOST>:5060;transport=udp`          |
| Username   | `1001`                                      |
| Password   | (reveal locally with `varlock reveal BARSIP_PASSWORD`) |
| Reg. interval | 120–300 seconds                          |

On Android, set the app's battery use to **Unrestricted** so Doze doesn't stop
the SIP registration.

If the host firewall is active, permit SIP (UDP/5060), RTP (UDP/10000–10020),
and MCP (TCP/8843) only from the trusted network path used by the phone and
clients.

Register, then verify:
```
varlock run '--' docker compose exec asterisk asterisk -rx "pjsip show endpoint 1001"
varlock run '--' docker compose exec asterisk asterisk -rx "pjsip show contacts"
```
The endpoint should reference AOR `1001`, and `pjsip show contacts` should list
the phone's registered contact. `pjsip show registrations` reports Asterisk's
outbound registrations, not phones registering to Asterisk.

## First end-to-end test

```bash
varlock run '--' docker compose up -d --build

# in another shell
varlock run '--' docker compose exec bridge python -m piper.__main__ \
    --voice en_US-lessac-medium \
    --output /tmp/test.wav \
    "hello, this is a bridge test" && echo ok
# (downloads voice model the first time)

# from any MCP-capable client, call ask_human with one concise question
```

You should:
1. Phone rings.
2. Pick up, hear the prompt TTS'd.
3. Speak your reply.
4. Hang up.
5. The waiting MCP call receives the reply text.

## Zulip fallback setup

The bridge uses the Zulip Python API client. Create a Generic Bot in your Zulip
organization and add it to the `agent` stream (or configure another stream).
Put the bot email and API key into the Varlock-managed local values. Do not
paste the API key into chat or commit it.

Add these values to a local Varlock value file (for example, the ignored root
`.env`):

```dotenv
ZULIP_BOT_EMAIL=agent-bot@example.invalid
ZULIP_BOT_API_KEY=varlock(prompt)
```

Set `ZULIP_SITE` to your self-hosted Zulip URL. `ZULIP_STREAM` defaults to
`agent`. Run the usual Varlock validation, then rebuild/recreate the bridge:

```bash
varlock load --agent
varlock run '--' \
  docker compose up -d --build --force-recreate bridge
```

On startup, the bridge verifies the bot and subscribes it to the configured
stream if necessary. After an unanswered call, it posts the prompt in the
request's Zulip topic. A typed reply in that topic resolves the waiting MCP
request; phone transcripts are never mirrored into Zulip. If no bot credentials
are configured, voice calls continue to work, but fallback delivery reports an
error rather than leaving the MCP request silently stuck.

## Further reading

See `docs/adr/0001-zulip-fallback-only.md` for the voice/Zulip behavior
decision and `docs/operations.md` for configuration, smoke testing, and
recovering a response after an MCP client timeout.

## Remaining work

- Validate any additional MCP clients on their deployment network.

# afk-mode

A networked human-in-the-loop bridge: lets AI agents on multiple machines reach
the human user synchronously (phone call) or asynchronously (text fallback) over
a routable network. Exposed via MCP; the network transport is a deployment choice.

## Language

**Human Request**:
A single `ask_human` invocation end-to-end. Has a unique `request_id` and a
lifecycle from `STATE_REQUESTED` through either a voice answer, a typed Zulip
fallback reply, or indefinite pause.

**Client**:
A machine running an MCP-capable harness that can route to the bridge. The phone
must also be able to route to the Asterisk service. A **Client** is identified
by an opaque string (`source_identifier` in the request body).

**Agent**:
The AI on a **Client** that decides when to invoke `ask_human`. The human user
is explicitly *not* an Agent — Agents are LLM-driven; the user is the responder.

**Source Identifier**:
A free-form string in the request body, e.g. `client-a` or `client-b`.
Used only to tag the Zulip fallback post so the user knows which Client is
asking. Not used for routing or capability gating.

**Zulip Stream**:
The fixed chat stream `#agent` on the self-hosted Zulip server. Every fallback
message lands here.

**Zulip Topic**:
A thread within **Zulip Stream**. One topic per **Agent Conversation** (i.e.,
not per **Human Request**). The topic name is supplied by the Agent via
`topic` in `ask_human`.

**Agent Conversation**:
A philosophical concept, not a struct: the span of multiple `ask_human` calls
sharing a `topic`. Zulip shows these as a single thread; voice calls to the
phone are independent phone rings.

**Voice Path**:
The synchronous branch: TTS → SIP call → record-on-hangup → STT. Triggered
when `urgency != "low"` and the bridge acquires the **Asterisk Call Lock**
and the call is answered (or rather: not NOANSWER).

**Fallback Path**:
The asynchronous branch: bridge posts the prompt into the agent's **Zulip
Topic**, sets the **Human Request** to `PAUSED_WAITING_FOR_USER`, releases the
**Asterisk Call Lock** without redialing, and waits.

**Asterisk Call Lock**:
A single-slot gate on the bridge. While one **Human Request** is in the voice
path (ringing/in-call), any arriving **Human Request** queues FIFO against
this lock. After the active call hangs up, the lock frees and the next
queued request dials.

**Paused-State**:
A persistent state for **Human Request** (`PAUSED_WAITING_FOR_USER`) when the
bridge has handed off to the **Fallback Path**. There is no timeout — the
request holds indefinitely until a **Zulip Topic** reply resolves it.

**Delivery-Failed State**:
A **Human Request** state used when the bridge cannot deliver the voice prompt
or the fallback message. It is not a waiting state; the MCP call returns an
explicit error so the request does not remain silently pending.

**MCP Reply**:
The transcribed response text the bridge returns to the requesting **Agent**.
Whether the response came via the **Voice Path** or the **Fallback Path** is
invisible to the Agent; the bridge is an async messenger, not a channel-aware
RPC.

**Bridge Debug Flag**:
A runtime env var (`BRIDGE_DEBUG_KEEP_AUDIO`) that disables auto-deletion of
audio WAVs in `/shared_audio/`. Off by default; both WAVs are deleted as soon
as STT completes successfully.

_Avoid_: "session" (ambiguous with MCP/HTTP); "agent" for the human user;
"request" alone (use **Human Request** — SIP/HTTP also have "requests").

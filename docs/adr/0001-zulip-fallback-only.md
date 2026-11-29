# Zulip fallback is post-call only; phone replies are not mirrored

The bridge does **not** post a high-urgency prompt to Zulip before dialing
(no double-notification on voice answer). It posts to Zulip only after an
unanswered or failed call, or when a request is explicitly low urgency. It does
**not** mirror transcribed voice replies back into the Zulip thread.

A typed reply in the fallback topic resolves the waiting Human Request and
returns the text to the requesting MCP client.

## Why

The user is the phone-bearing side of every interaction. A Zulip push
notification for a prompt they already heard and answered on a live voice
call is noise that erodes trust in the channel. Voice conversations are
recordings on disk and `MCP Reply` text — they live in the bridge and the
agent harness, not in Zulip.

## Trade-off considered

The alternative (Zulip as a complete conversation log: prompts + voice
replies + typed replies all mirrored) would give a single searchable surface
for "what did I tell my AI yesterday?" — but at the cost of doubling the
notification surface on the user's phone and pushing Zulip into a role the
agent harness already plays.

## Consequences

- Zulip receives outbound prompts only after an unanswered/failed call or for
  explicitly low-urgency requests. Typed replies in the fallback topic are
  accepted as responses; phone transcripts are never posted to Zulip.
- "Replay my voice answer" lives on disk in `/shared_audio/<request_id>_a.wav`
  (subject to retention) — not in Zulip search.
- A future implementer who tries to "improve" by adding a reply mirror or a
  pre-dial post is undoing a deliberate decision, not improving the system.

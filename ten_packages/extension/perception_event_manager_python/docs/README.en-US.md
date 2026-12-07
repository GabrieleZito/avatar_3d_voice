# Perception Event Manager

This async TEN extension converts Unity perception messages, Deepgram ASR
outputs, and prosody feature outputs into a common `conversation_event` data
message. It buffers inputs briefly to associate correlated events, drops exact
retries for a bounded period, and reorders late events within a source.

Each event contains:

- `event_id`: generated UUID
- `event_type`: normalized event kind
- `timestamp_ms`: source timestamp, or monotonic receipt time when unavailable
- `source`: originating extension or Unity
- `sequence`: source sequence where available, otherwise a local sequence
- `data_json`: serialized event payload
- `correlation_id`: ID shared by events associated in the same short window
- `related_event_ids`: IDs of the other events in that correlation group

The default correlation buffer is 250 ms. Explicit `correlation_id`,
`utterance_id`, or `segment_id` fields take precedence. ASR, prosody, and audio
metadata can also be associated by overlapping audio-stream timestamps. Unity
timestamps are not assumed to share the audio clock; a Unity event can join an
audio group with a shared explicit ID or `audio_timestamp_ms` in its payload.

Identical input payloads are suppressed for 10 seconds by default. The buffer
reorders events by timestamp and sequence within each source clock, without
comparing unrelated clocks. Correlation is represented by linked event IDs; the
manager does not combine payloads. `data_json` remains the original source
payload so downstream modules can continue reading the existing event shapes.

This extension does not update dialogue state; it publishes normalized events
for `dialogue_manager_python` and `llm_interpreter_python` to consume.

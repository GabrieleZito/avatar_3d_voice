# Perception Event Manager

This async TEN extension converts Unity perception messages, Deepgram ASR
outputs, and prosody feature outputs into a common `conversation_event` data
message.

Each event contains:

- `event_id`: generated UUID
- `event_type`: normalized event kind
- `timestamp_ms`: source timestamp, or monotonic receipt time when unavailable
- `source`: originating extension or Unity
- `sequence`: source sequence where available, otherwise a local sequence
- `data_json`: serialized event payload

The extension currently normalizes and forwards events. Correlation, buffering,
deduplication, and dialogue-state updates belong to later pipeline stages.

# Dialogue Manager

This async TEN extension consumes normalized `conversation_event` messages.
It keeps the latest 100 events in memory and updates a deterministic dialogue
state with the latest event, recent transcripts, tracked participants, and
available turn information when provided by upstream modules.

Every input event produces a `dialogue_state` output containing a revision,
the serialized state, and the bounded history. The data is in memory only and
resets when the extension restarts. LLM interpretation, policy decisions, and
persistent storage are separate future components.

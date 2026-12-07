# Dialogue Manager

This async TEN extension consumes normalized `conversation_event` messages.
It keeps the latest 100 events in memory and updates a deterministic dialogue
state containing participant presence and perception signals, current and
previous speaker, recent transcript and interpretation, topic, likely addressee,
turn availability, and pending interactions.

Every input event produces a `dialogue_state` output containing a revision,
the serialized state, and the bounded history. The data is in memory only and
resets when the extension restarts. LLM interpretation and State Integration
are provided upstream by `llm_interpreter_python`; this extension does not make
the policy decision about whether the avatar should speak.

## Event fields

- Participant IDs are read from `participant_id`, `speaker_id`, `track_id`, or
  `person_id`. Presence events can use `participant_entered`,
  `participant_detected`, `participant_exited`, or `participant_lost`, or pass
  an explicit boolean `present` field.
- `head_pose`, `lrasd`, and `engagement` events are retained as timestamped,
  source-labelled signals. The manager does not invent a threshold for deciding
  whether someone is addressing the avatar.
- `speech_recognition` updates the last transcript and speaker. A
  `turn_availability` or `turn_detection` event can update `turn_available` (or
  `available`).
- An `llm_interpretation` with speech act `question` or `request` creates a
  pending interaction using its source event ID. `interaction_resolved` and
  `interaction_cancelled` events remove entries by `interaction_id` or
  `interaction_ids`.

The manager keeps the most recent 100 events and does not persist dialogue state
across restarts. It stores context for a future Dialogue Policy; it does not
itself decide to speak, wait, or stay silent.

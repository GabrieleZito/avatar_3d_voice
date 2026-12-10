#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
import json
import time
from collections import deque
from typing import Any

from ten_runtime import (
    AsyncExtension,
    AsyncTenEnv,
    Cmd,
    CmdResult,
    Data,
    LogLevel,
    StatusCode,
)


STATE_OUTPUT = "dialogue_state"
# Keep memory use predictable by retaining only the most recent events.
HISTORY_LIMIT = 100


class DialogueManagerExtension(AsyncExtension):
    """Maintain a bounded event history and deterministic dialogue state."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._history: deque[dict[str, Any]] = deque(maxlen=HISTORY_LIMIT)
        self._revision = 0
        self._state: dict[str, Any] = {}

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        self._reset_state()
        ten_env.log(LogLevel.INFO, "Dialogue manager initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        # A graph restart starts a fresh dialogue session; this manager is not the long-term memory.
        self._history.clear()
        self._revision = 0
        self._reset_state()
        ten_env.log(LogLevel.INFO, "Dialogue manager started")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Dialogue manager stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Dialogue manager deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        # This port is the boundary between event normalization and dialogue state.
        if data.get_name() != "conversation_event":
            ten_env.log(
                LogLevel.WARN,
                f"Ignoring unexpected input data '{data.get_name()}'",
            )
            return

        raw_event, error = data.get_property_to_json(None)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot read conversation_event: {error.error_message()}",
            )
            return

        try:
            event = json.loads(raw_event) if raw_event else {}
            self._validate_event(event)
            # The event manager wraps each original source payload as JSON text.
            event_data = json.loads(event["data_json"])
        except (TypeError, ValueError, json.JSONDecodeError, KeyError) as error:
            ten_env.log(LogLevel.ERROR, f"Invalid conversation_event: {error}")
            return

        self._revision += 1
        # deque drops the oldest entry automatically when the history is full.
        self._history.append(event)
        self._apply_event(event, event_data)
        self._state["updated_at_ms"] = time.monotonic_ns() // 1_000_000

        # Publish a snapshot so downstream nodes do not need to reconstruct state.
        # JSON strings keep the nested state compatible with TEN's flat property schema.
        state_payload = {
            "revision": self._revision,
            "updated_at_ms": self._state["updated_at_ms"],
            "state_json": json.dumps(
                self._state, allow_nan=False, separators=(",", ":")
            ),
            "history_json": json.dumps(
                list(self._history), allow_nan=False, separators=(",", ":")
            ),
        }

        print(
            "[dialogue_manager] "
            f"revision={self._revision} type={event['event_type']} "
            f"source={event['source']} history={len(self._history)}",
            flush=True,
        )

        output = Data.create(STATE_OUTPUT)
        error = output.set_property_from_json(
            None, json.dumps(state_payload, allow_nan=False, separators=(",", ":"))
        )
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot create dialogue_state: {error.error_message()}",
            )
            return

        error = await ten_env.send_data(output)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot send dialogue_state: {error.error_message()}",
            )

    def _reset_state(self) -> None:
        # Keep the state aligned with the architecture's dialogue context model.
        self._state = {
            "participants": {},
            "speaker_state": {
                "current_speaker": None,
                "previous_speaker": None,
                "changed_at_ms": None,
            },
            "conversational_context": {"topic": None, "subtopic": None},
            "interaction_state": {
                "addressed_to_avatar": None,
                "probable_addressee": None,
                "perceptual_signals": {},
                "ambiguities": [],
                "pending_interactions": [],
            },
            "turn_state": {
                "turn_available": None,
                "source": None,
                "timestamp_ms": None,
            },
            "last_transcript": None,
            "last_intent": None,
            "last_interpretation": None,
            "latest_events": {},
            "last_event": None,
            "updated_at_ms": 0,
        }

    def _apply_event(self, event: dict[str, Any], event_data: Any) -> None:
        # Keep the raw latest event as well as fields consumed by dialogue logic.
        # `latest_events` preserves signals that do not yet have dedicated state fields.
        event_type = event["event_type"]
        source = event["source"]
        timestamp_ms = event["timestamp_ms"]
        self._state["last_event"] = {
            "event_id": event["event_id"],
            "event_type": event_type,
            "timestamp_ms": timestamp_ms,
            "source": source,
            "sequence": event["sequence"],
        }
        self._state["latest_events"][event_type] = {
            "event_id": event["event_id"],
            "timestamp_ms": timestamp_ms,
            "source": source,
            "data": event_data,
        }

        if not isinstance(event_data, dict):
            return

        # Perception modules use different names for the same participant ID.
        participant_id = self._participant_id(event_data)
        participant = self._participant(participant_id) if participant_id else None
        if participant is not None:
            participant["last_seen_ms"] = timestamp_ms

        speaker_id = self._speaker_id(event_data)
        if speaker_id is not None:
            self._set_current_speaker(speaker_id, timestamp_ms)
            participant = self._participant(speaker_id)
            participant["is_speaking"] = True
            participant["last_seen_ms"] = timestamp_ms

        if event_type == "speech_recognition":
            # Retain the latest transcript and associate it with the diarized speaker.
            text = event_data.get("text")
            if isinstance(text, str) and text.strip():
                self._state["last_transcript"] = {
                    "text": text,
                    "final": event_data.get("final") is True,
                    "timestamp_ms": timestamp_ms,
                    "language": event_data.get("language", ""),
                    "speaker_id": speaker_id,
                    "event_id": event["event_id"],
                }

        elif event_type == "llm_interpretation":
            # Integrate semantic interpretation without deciding whether to speak.
            # The policy can later combine this with turn availability and perception evidence.
            self._state["last_interpretation"] = dict(event_data)
            interpreted_participant = self._participant_id(event_data)
            if interpreted_participant:
                self._state["last_interpretation"]["participant_id"] = (
                    interpreted_participant
                )
            intent = event_data.get("intent")
            if isinstance(intent, dict):
                self._state["last_intent"] = intent
            conversation = event_data.get("conversation")
            if isinstance(conversation, dict):
                for field in ("topic", "subtopic"):
                    value = conversation.get(field)
                    if isinstance(value, str) and value.strip():
                        self._state["conversational_context"][field] = value
            addressee = event_data.get("addressee")
            if isinstance(addressee, str) and addressee:
                self._state["interaction_state"]["probable_addressee"] = addressee
            ambiguities = event_data.get("ambiguities")
            if isinstance(ambiguities, list):
                self._state["interaction_state"]["ambiguities"] = ambiguities

            # Keep user questions and requests available to a future dialogue policy.
            speech_act = event_data.get("speech_act")
            speech_type = (
                speech_act.get("type") if isinstance(speech_act, dict) else None
            )
            if speech_type in {"question", "request"}:
                transcript = event_data.get("transcript")
                transcript_text = (
                    transcript.get("text") if isinstance(transcript, dict) else None
                )
                if not isinstance(transcript_text, str):
                    last_transcript = self._state.get("last_transcript") or {}
                    transcript_text = last_transcript.get("text")
                self._upsert_pending_interaction(
                    {
                        "interaction_id": event_data.get("source_event_id")
                        or event["event_id"],
                        "participant_id": interpreted_participant,
                        "type": speech_type,
                        "intent": intent,
                        "text": transcript_text,
                        "created_at_ms": timestamp_ms,
                        "status": "pending",
                    }
                )

            # Preserve explicit pending/resolved interaction updates from upstream.
            pending = event_data.get("pending_interaction")
            if isinstance(pending, dict):
                self._upsert_pending_interaction(pending)
            resolved_ids = event_data.get("resolved_interaction_ids", [])
            if isinstance(resolved_ids, list):
                self._resolve_pending_interactions(resolved_ids)

        elif event_type in ("interaction_resolved", "interaction_cancelled"):
            # Resolve only the IDs explicitly named by the upstream component.
            interaction_id = event_data.get("interaction_id")
            interaction_ids = event_data.get("interaction_ids", [])
            if not isinstance(interaction_ids, list):
                interaction_ids = []
            if isinstance(interaction_id, str):
                interaction_ids.append(interaction_id)
            self._resolve_pending_interactions(interaction_ids)

        elif event_type in ("interaction_pending", "interaction_started"):
            # Allow deterministic upstream modules to register an interaction too.
            interaction = event_data.get("interaction", event_data)
            if isinstance(interaction, dict):
                self._upsert_pending_interaction(interaction)

        elif event_type == "head_pose":
            # Unity commonly identifies tracked people by track_id.
            track_id = self._participant_id(event_data)
            if track_id:
                participant = self._participant(track_id)
                participant["last_head_pose"] = event_data
                participant["last_seen_ms"] = timestamp_ms

        elif event_type in ("participant_entered", "participant_detected"):
            if participant is not None:
                participant["present"] = True

        elif event_type in (
            "participant_exited",
            "participant_left",
            "participant_lost",
        ):
            if participant is not None:
                participant["present"] = False
                participant["is_speaking"] = False
                if self._state["speaker_state"]["current_speaker"] == participant_id:
                    self._set_current_speaker(None, timestamp_ms)

        elif event_type == "speaker_changed":
            new_speaker = self._speaker_id(event_data)
            self._set_current_speaker(new_speaker, timestamp_ms)

        elif event_type in ("speaker_stopped", "speech_ended"):
            if speaker_id is None or self._state["speaker_state"]["current_speaker"] == speaker_id:
                self._set_current_speaker(None, timestamp_ms)
            if participant is not None:
                participant["is_speaking"] = False

        # Store incoming social and visual signals as evidence, without inventing
        # thresholds for deciding whether someone is addressing the avatar.
        if event_type in {"lrasd", "engagement", "head_pose"}:
            signal = {
                "timestamp_ms": timestamp_ms,
                "source": source,
                "data": event_data,
            }
            self._state["interaction_state"]["perceptual_signals"][event_type] = signal
            if participant is not None:
                participant.setdefault("perceptual_signals", {})[event_type] = signal

        elif event_type in ("turn_availability", "turn_detection"):
            turn_available = event_data.get(
                "turn_available", event_data.get("available")
            )
            if isinstance(turn_available, bool):
                self._state["turn_state"]["turn_available"] = turn_available
                self._state["turn_state"]["source"] = source
                self._state["turn_state"]["timestamp_ms"] = timestamp_ms

        # Presence messages may also carry an explicit state rather than a fixed event name.
        present = event_data.get("present")
        if participant is not None and isinstance(present, bool):
            participant["present"] = present

        addressed = event_data.get(
            "addressed_to_avatar", event_data.get("is_addressed_to_avatar")
        )
        if isinstance(addressed, (bool, dict)):
            addressed_value = (
                addressed.get("value") if isinstance(addressed, dict) else addressed
            )
            confidence = (
                addressed.get("confidence", event_data.get("confidence"))
                if isinstance(addressed, dict)
                else event_data.get("confidence")
            )
            self._state["interaction_state"]["addressed_to_avatar"] = {
                "value": addressed_value,
                "confidence": confidence,
                "source": source,
                "timestamp_ms": timestamp_ms,
            }

    def _participant(self, participant_id: str) -> dict[str, Any]:
        # Lazily create participant state so perception events can arrive first.
        return self._state["participants"].setdefault(
            participant_id,
            {
                "participant_id": participant_id,
                "present": None,
                "is_speaking": False,
                "last_seen_ms": None,
                "perceptual_signals": {},
            },
        )

    def _set_current_speaker(self, speaker_id: str | None, timestamp_ms: int) -> None:
        # Record speaker transitions while keeping the current value easy to query.
        speaker_state = self._state["speaker_state"]
        previous = speaker_state["current_speaker"]
        if previous != speaker_id:
            speaker_state["previous_speaker"] = previous
            speaker_state["current_speaker"] = speaker_id
            speaker_state["changed_at_ms"] = timestamp_ms
            if previous is not None:
                old_participant = self._state["participants"].get(previous)
                if old_participant is not None:
                    old_participant["is_speaking"] = False

    def _upsert_pending_interaction(self, interaction: dict[str, Any]) -> None:
        # Keep interactions keyed by source event ID so retries update instead of duplicate them.
        interaction_id = interaction.get("interaction_id")
        if not isinstance(interaction_id, str) or not interaction_id:
            return
        pending = self._state["interaction_state"]["pending_interactions"]
        for index, current in enumerate(pending):
            if current.get("interaction_id") == interaction_id:
                pending[index] = interaction
                return
        pending.append(interaction)

    def _resolve_pending_interactions(self, interaction_ids: list[Any]) -> None:
        # Remove only explicitly resolved IDs; the policy layer decides resolution.
        resolved = {value for value in interaction_ids if isinstance(value, str)}
        pending = self._state["interaction_state"]["pending_interactions"]
        pending[:] = [
            item for item in pending if item.get("interaction_id") not in resolved
        ]

    @staticmethod
    def _participant_id(payload: dict[str, Any]) -> str | None:
        # Accept the identifiers used by Unity, diarization, and conversation events.
        for key in ("participant_id", "speaker_id", "track_id", "person_id"):
            value = payload.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                normalized = str(value).strip()
                if normalized:
                    return normalized
        return None

    @staticmethod
    def _speaker_id(payload: dict[str, Any]) -> str | None:
        # ASR vendors may put diarization data inside metadata.
        value = payload.get("speaker_id")
        metadata = payload.get("metadata")
        if value is None and isinstance(metadata, dict):
            value = metadata.get("speaker_id")
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            normalized = str(value).strip()
            return normalized or None
        return None

    @staticmethod
    def _validate_event(event: Any) -> None:
        # Reject malformed normalized events before they can corrupt the state.
        if not isinstance(event, dict):
            raise ValueError("event must be a JSON object")

        for field in ("event_id", "event_type", "source", "data_json"):
            value = event.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
        for field in ("timestamp_ms", "sequence"):
            value = event.get(field)
            if type(value) is not int or value < 0 or value > 2**63 - 1:
                raise ValueError(f"{field} must be a non-negative int64")

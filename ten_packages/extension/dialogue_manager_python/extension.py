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
        # These fields form the initial state consumed by the future dialogue policy.
        self._state = {
            "participants": {},
            "speaker_state": {"current_speaker": None},
            "conversational_context": {"topic": None, "subtopic": None},
            "interaction_state": {
                "addressed_to_avatar": None,
                "pending_interactions": [],
            },
            "turn_state": {"turn_available": None},
            "last_transcript": None,
            "last_intent": None,
            "last_interpretation": None,
            "latest_events": {},
            "last_event": None,
            "updated_at_ms": 0,
        }

    def _apply_event(self, event: dict[str, Any], event_data: Any) -> None:
        # Keep both the latest event of each type and fields used by dialogue logic.
        event_type = event["event_type"]
        source = event["source"]
        self._state["last_event"] = {
            "event_id": event["event_id"],
            "event_type": event_type,
            "timestamp_ms": event["timestamp_ms"],
            "source": source,
            "sequence": event["sequence"],
        }
        self._state["latest_events"][event_type] = {
            "timestamp_ms": event["timestamp_ms"],
            "source": source,
            "data": event_data,
        }

        if not isinstance(event_data, dict):
            return

        speaker_id = event_data.get("speaker_id")
        if isinstance(speaker_id, (str, int)):
            self._state["speaker_state"]["current_speaker"] = str(speaker_id)

        if event_type == "speech_recognition":
            # Retain the latest non-empty transcript for dialogue context.
            text = event_data.get("text")
            if isinstance(text, str) and text:
                self._state["last_transcript"] = {
                    "text": text,
                    "final": bool(event_data.get("final", False)),
                    "timestamp_ms": event["timestamp_ms"],
                    "language": event_data.get("language", ""),
                    "speaker_id": str(speaker_id) if speaker_id is not None else None,
                }

        elif event_type == "llm_interpretation":
            # Integrate semantic results into the dialogue state for downstream policy.
            self._state["last_interpretation"] = event_data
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

        elif event_type == "head_pose":
            # Use Unity's track ID to associate pose updates with a participant.
            track_id = event_data.get("track_id")
            if isinstance(track_id, (str, int)):
                participant_id = str(track_id)
                participant = self._state["participants"].setdefault(
                    participant_id, {"participant_id": participant_id}
                )
                participant["last_head_pose"] = event_data
                participant["last_seen_ms"] = event["timestamp_ms"]

        elif event_type == "turn_availability":
            turn_available = event_data.get("turn_available")
            if isinstance(turn_available, bool):
                self._state["turn_state"]["turn_available"] = turn_available

        if "addressed_to_avatar" in event_data:
            self._state["interaction_state"]["addressed_to_avatar"] = event_data[
                "addressed_to_avatar"
            ]

    @staticmethod
    def _validate_event(event: Any) -> None:
        # Reject malformed normalized events before they can corrupt the state.
        if not isinstance(event, dict):
            raise ValueError("event must be a JSON object")

        for field in ("event_id", "event_type", "source", "data_json"):
            if not isinstance(event.get(field), str):
                raise ValueError(f"{field} must be a string")
        for field in ("timestamp_ms", "sequence"):
            value = event.get(field)
            if type(value) is not int or value < 0 or value > 2**63 - 1:
                raise ValueError(f"{field} must be a non-negative int64")

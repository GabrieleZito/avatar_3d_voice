#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
import json
import time
import uuid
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


EVENT_OUTPUT = "conversation_event"


class PerceptionEventManagerExtension(AsyncExtension):
    """Normalize perception, ASR, and prosody data into conversation events."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._sequence = 0

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Perception event manager initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        self._sequence = 0
        ten_env.log(LogLevel.INFO, "Perception event manager started")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Perception event manager stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Perception event manager deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        input_name = data.get_name()
        raw_json, error = data.get_property_to_json(None)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot read '{input_name}' data: {error.error_message()}",
            )
            return

        try:
            payload = json.loads(raw_json) if raw_json else {}
            if not isinstance(payload, dict):
                raise ValueError("input data must be a JSON object")
            event = self._normalize_event(input_name, payload)
            event_json = json.dumps(event, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot normalize '{input_name}' data: {error}",
            )
            return

        print(
            "[perception_event_manager] "
            f"source={event['source']} type={event['event_type']} "
            f"sequence={event['sequence']} timestamp_ms={event['timestamp_ms']}",
            flush=True,
        )

        output = Data.create(EVENT_OUTPUT)
        error = output.set_property_from_json(None, event_json)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot create conversation_event: {error.error_message()}",
            )
            return

        error = await ten_env.send_data(output)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot send conversation_event: {error.error_message()}",
            )

    def _normalize_event(
        self, input_name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self._sequence += 1
        timestamp_ms = time.monotonic_ns() // 1_000_000
        sequence = self._sequence
        source = "unknown"
        event_type = input_name
        event_data: Any = payload

        if input_name == "unity_perception":
            source = "unity"
            event_type = self._required_string(payload, "message_type")
            timestamp_ms = self._optional_non_negative_int(
                payload.get("timestamp_ms"), timestamp_ms
            )
            sequence = self._optional_non_negative_int(
                payload.get("sequence"), sequence
            )
            payload_json = payload.get("payload_json", "{}")
            if not isinstance(payload_json, str):
                raise ValueError("payload_json must be a string")
            event_data = json.loads(payload_json)
        elif input_name == "pcm_frame":
            source = "websocket_server"
            event_type = "audio_metadata"
        elif input_name == "asr_result":
            source = "deepgram_asr"
            event_type = "speech_recognition"
            timestamp_ms = self._optional_non_negative_int(
                payload.get("start_ms"), timestamp_ms
            )
        elif input_name == "prosody_features":
            source = "prosody_analyzer_python"
            event_type = "prosody_features"
            timestamp_ms = self._optional_non_negative_int(
                payload.get("window_end_ms"), timestamp_ms
            )
        elif input_name in (
            "asr_finalize_end",
            "connected",
            "connection_status_changed",
            "disconnected",
            "error",
            "metrics",
            "provide_features",
        ):
            source = "deepgram_asr"
            event_type = {
                "asr_finalize_end": "asr_finalize_end",
                "connected": "asr_connected",
                "connection_status_changed": "asr_connection_status",
                "disconnected": "asr_disconnected",
                "error": "asr_error",
                "metrics": "asr_metrics",
                "provide_features": "asr_features",
            }[input_name]

        if not isinstance(event_data, (dict, list, str, int, float, bool)) and event_data is not None:
            raise ValueError("event payload is not JSON serializable")

        return {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "timestamp_ms": timestamp_ms,
            "source": source,
            "sequence": sequence,
            "data_json": json.dumps(
                event_data, allow_nan=False, separators=(",", ":")
            ),
        }

    @staticmethod
    def _required_string(payload: dict[str, Any], field: str) -> str:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        return value

    @staticmethod
    def _optional_non_negative_int(value: Any, fallback: int) -> int:
        if value is None:
            return fallback
        if type(value) is not int or value < 0 or value > 2**63 - 1:
            raise ValueError("timestamp/sequence must be a non-negative int64")
        return value

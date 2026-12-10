#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
import asyncio
import hashlib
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
MAX_DEDUP_ENTRIES = 8192


class PerceptionEventManagerExtension(AsyncExtension):
    """Normalize perception, ASR, and prosody data into conversation events."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._sequence = 0
        self._correlation_window_ms = 250
        self._dedup_ttl_ms = 10_000
        self._pending_events: list[dict[str, Any]] = []
        self._dedup_seen: dict[str, int] = {}
        self._buffer_lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Perception event manager initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        self._sequence = 0
        self._pending_events.clear()
        self._dedup_seen.clear()
        correlation_window, error = await ten_env.get_property_int(
            "correlation_window_ms"
        )
        if error is None and 0 <= correlation_window <= 2000:
            self._correlation_window_ms = correlation_window
        dedup_ttl, error = await ten_env.get_property_int("dedup_ttl_ms")
        if error is None and 1000 <= dedup_ttl <= 120_000:
            self._dedup_ttl_ms = dedup_ttl
        ten_env.log(LogLevel.INFO, "Perception event manager started")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        # Forward buffered events before TEN tears down downstream extensions.
        while self._flush_task is not None:
            flush_task = self._flush_task
            try:
                await flush_task
            except asyncio.CancelledError:
                pass
            if self._flush_task is flush_task:
                self._flush_task = None
        await self._flush_pending(ten_env)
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
            # Normalize before buffering so all downstream consumers share one envelope contract.
            event = self._normalize_event(input_name, payload)
            duplicate_key = self._dedup_key(input_name, payload)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot normalize '{input_name}' data: {error}",
            )
            return

        now_ms = time.monotonic_ns() // 1_000_000
        async with self._buffer_lock:
            self._prune_dedup_cache(now_ms)
            if duplicate_key in self._dedup_seen:
                ten_env.log(LogLevel.DEBUG, f"Dropping duplicate '{input_name}' event")
                return
            self._dedup_seen[duplicate_key] = now_ms
            if len(self._dedup_seen) > MAX_DEDUP_ENTRIES:
                oldest = sorted(self._dedup_seen.items(), key=lambda item: item[1])
                for key, _ in oldest[: len(self._dedup_seen) - MAX_DEDUP_ENTRIES]:
                    self._dedup_seen.pop(key, None)

            descriptor = self._correlation_descriptor(input_name, payload, event)
            self._enqueue_event(event, descriptor, now_ms)
            if self._flush_task is None or self._flush_task.done():
                self._flush_task = asyncio.create_task(
                    self._flush_after_delay(ten_env)
                )

    def _normalize_event(
        self, input_name: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        # Preserve source clocks when available; use receive time only as a fallback.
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
            metadata = payload.get("metadata", {})
            if isinstance(metadata, dict):
                timestamp_ms = self._optional_non_negative_int(
                    metadata.get("timestamp_ms"), timestamp_ms
                )
                sequence = self._optional_non_negative_int(
                    metadata.get("sequence"), sequence
                )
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

    def _dedup_key(self, input_name: str, payload: dict[str, Any]) -> str:
        # Identical payloads from retries are suppressed for a bounded time.
        normalized = json.dumps(
            [input_name, payload],
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def _prune_dedup_cache(self, now_ms: int) -> None:
        # Retain recent hashes only; this bounds memory in long-running sessions.
        expired = [
            key
            for key, seen_ms in self._dedup_seen.items()
            if now_ms - seen_ms > self._dedup_ttl_ms
        ]
        for key in expired:
            self._dedup_seen.pop(key, None)

    def _correlation_descriptor(
        self,
        input_name: str,
        payload: dict[str, Any],
        event: dict[str, Any],
    ) -> dict[str, Any]:
        # Use explicit shared IDs first; audio windows provide a safe fallback.
        body = payload
        if input_name == "unity_perception":
            payload_json = payload.get("payload_json", "{}")
            if isinstance(payload_json, str):
                parsed_body = json.loads(payload_json)
                if isinstance(parsed_body, dict):
                    body = parsed_body

        metadata = payload.get("metadata", {})
        metadata = metadata if isinstance(metadata, dict) else {}
        explicit_ids: set[str] = set()
        for source in (payload, body, metadata):
            for key in ("correlation_id", "utterance_id", "segment_id"):
                value = source.get(key)
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    explicit_ids.add(str(value))

        participant_id = None
        for source in (body, metadata):
            participant_id = next(
                (
                    str(source[key])
                    for key in ("participant_id", "speaker_id", "track_id", "person_id")
                    if isinstance(source.get(key), (str, int))
                    and not isinstance(source.get(key), bool)
                ),
                None,
            )
            if participant_id is not None:
                break
        session_id = metadata.get("session_id", body.get("session_id"))
        if not isinstance(session_id, str):
            session_id = None

        start_ms: int | None = None
        end_ms: int | None = None
        time_domain: str | None = None
        ordering_domain = "receipt"
        if input_name == "asr_result":
            ordering_domain = "audio"
            start_ms = payload.get("start_ms")
            duration_ms = payload.get("duration_ms", 0)
            if self._is_timestamp(start_ms) and self._is_timestamp(duration_ms):
                end_ms = start_ms + duration_ms
                time_domain = "audio"
        elif input_name == "prosody_features":
            ordering_domain = "audio"
            start_ms = payload.get("window_start_ms")
            end_ms = payload.get("window_end_ms")
            if self._is_timestamp(start_ms) and self._is_timestamp(end_ms):
                time_domain = "audio"
        elif input_name == "pcm_frame":
            ordering_domain = "audio"
            frame_time = metadata.get("timestamp_ms")
            if self._is_timestamp(frame_time):
                start_ms = end_ms = frame_time
                time_domain = "audio"
        elif input_name == "unity_perception":
            ordering_domain = "unity"
            # Unity timestamps are comparable only when explicitly tied to audio.
            audio_time = body.get("audio_timestamp_ms")
            if self._is_timestamp(audio_time):
                start_ms = end_ms = audio_time
                time_domain = "audio"

        return {
            "input_name": input_name,
            "explicit_ids": explicit_ids,
            "participant_id": participant_id,
            "session_id": session_id,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "time_domain": time_domain,
            "ordering_domain": ordering_domain,
        }

    def _enqueue_event(
        self,
        event: dict[str, Any],
        descriptor: dict[str, Any],
        received_ms: int,
    ) -> None:
        # Join recent matching events; otherwise start a new correlation group.
        matching = [
            pending
            for pending in self._pending_events
            if self._events_correlate(
                descriptor,
                pending["descriptor"],
                received_ms,
                pending["received_ms"],
            )
        ]
        correlation_id = (
            matching[0]["correlation_id"] if matching else str(uuid.uuid4())
        )
        matching_ids = {item["correlation_id"] for item in matching}
        matching_ids.add(correlation_id)
        if len(matching_ids) > 1:
            # Merge groups when one event bridges two previously separate signals.
            for pending in self._pending_events:
                if pending["correlation_id"] in matching_ids:
                    pending["correlation_id"] = correlation_id

        self._pending_events.append(
            {
                "event": event,
                "descriptor": descriptor,
                "received_ms": received_ms,
                "correlation_id": correlation_id,
            }
        )

    def _events_correlate(
        self,
        left: dict[str, Any],
        right: dict[str, Any],
        left_received_ms: int,
        right_received_ms: int,
    ) -> bool:
        # Restrict association to the short buffer and compatible participants.
        if abs(left_received_ms - right_received_ms) > self._correlation_window_ms:
            return False
        if left["session_id"] and right["session_id"]:
            if left["session_id"] != right["session_id"]:
                return False
        if left["participant_id"] and right["participant_id"]:
            if left["participant_id"] != right["participant_id"]:
                return False
        if left["explicit_ids"] & right["explicit_ids"]:
            return True
        # Without a shared ID, require overlapping windows on the same audio clock.
        if left["time_domain"] != "audio" or right["time_domain"] != "audio":
            return False
        if left["start_ms"] is None or right["start_ms"] is None:
            return False

        # ASR, prosody, and audio metadata share the audio stream time base.
        tolerance = self._correlation_window_ms
        left_start = left["start_ms"]
        left_end = left["end_ms"] if left["end_ms"] is not None else left_start
        right_start = right["start_ms"]
        right_end = right["end_ms"] if right["end_ms"] is not None else right_start
        return left_start <= right_end + tolerance and right_start <= left_end + tolerance

    async def _flush_after_delay(self, ten_env: AsyncTenEnv) -> None:
        # Allow nearby events to arrive before publishing their correlation links.
        await asyncio.sleep(self._correlation_window_ms / 1000)
        await self._flush_pending(ten_env)

    async def _flush_pending(self, ten_env: AsyncTenEnv) -> None:
        # Detach one batch under lock; downstream sends happen without holding it.
        async with self._buffer_lock:
            pending = self._pending_events
            self._pending_events = []
            if asyncio.current_task() is self._flush_task:
                self._flush_task = None

        groups: dict[str, list[dict[str, Any]]] = {}
        for item in pending:
            groups.setdefault(item["correlation_id"], []).append(item)

        # Attach cross-event IDs, then reorder the full batch within each source clock.
        # Even singleton groups are sent; lack of a match never drops an input event.
        for group in groups.values():
            event_ids = [item["event"]["event_id"] for item in group]
            correlation_id = group[0]["correlation_id"]
            for item in group:
                event = item["event"]
                event["correlation_id"] = correlation_id
                event["related_event_ids"] = [
                    event_id for event_id in event_ids if event_id != event["event_id"]
                ]
        for item in self._reorder_by_source(pending):
            await self._send_event(ten_env, item["event"])

        # Start another flush if messages arrived while the batch was being sent.
        async with self._buffer_lock:
            if self._pending_events and self._flush_task is None:
                self._flush_task = asyncio.create_task(
                    self._flush_after_delay(ten_env)
                )

    async def _send_event(
        self, ten_env: AsyncTenEnv, event: dict[str, Any]
    ) -> None:
        # Keep payloads unchanged and add only correlation metadata at the envelope.
        output = Data.create(EVENT_OUTPUT)
        event_json = json.dumps(event, allow_nan=False, separators=(",", ":"))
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
            return
        print(
            "[perception_event_manager] "
            f"source={event['source']} type={event['event_type']} "
            f"sequence={event['sequence']} timestamp_ms={event['timestamp_ms']} "
            f"correlated={len(event['related_event_ids'])}",
            flush=True,
        )

    @staticmethod
    def _is_timestamp(value: Any) -> bool:
        return type(value) is int and 0 <= value <= 2**63 - 1

    @staticmethod
    def _reorder_by_source(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Reorder late events within a source without comparing unrelated clocks.
        ordered = sorted(group, key=lambda item: item["received_ms"])
        positions: dict[tuple[str, str], list[int]] = {}
        for index, item in enumerate(ordered):
            stream = (
                item["event"]["source"],
                item.get("descriptor", {}).get("ordering_domain", "receipt"),
            )
            positions.setdefault(stream, []).append(index)
        for source_positions in positions.values():
            source_events = sorted(
                (ordered[index] for index in source_positions),
                key=lambda item: (
                    item["event"]["timestamp_ms"],
                    item["event"]["sequence"],
                ),
            )
            for index, item in zip(source_positions, source_events):
                ordered[index] = item
        return ordered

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

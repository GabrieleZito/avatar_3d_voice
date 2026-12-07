import asyncio
import json

from ten_runtime import Data
from perception_event_manager_python.extension import PerceptionEventManagerExtension


def _manager() -> PerceptionEventManagerExtension:
    # Create the extension without starting the TEN lifecycle for unit tests.
    return PerceptionEventManagerExtension("event_manager_test")


def _event(event_id: str, source: str = "unity", timestamp_ms: int = 100) -> dict:
    return {
        "event_id": event_id,
        "event_type": "head_pose",
        "timestamp_ms": timestamp_ms,
        "source": source,
        "sequence": timestamp_ms,
        "data_json": "{}",
    }


class _InputData:
    # Provide the small TEN Data surface used by on_data.
    def __init__(self, name: str, payload: dict) -> None:
        self._name = name
        self._payload = payload

    def get_name(self) -> str:
        return self._name

    def get_property_to_json(self, _path=None):
        return json.dumps(self._payload), None


class _TenEnv:
    # Capture emitted TEN data without starting a full application graph.
    def __init__(self) -> None:
        self.outputs: list[Data] = []

    def log(self, *_args) -> None:
        pass

    async def send_data(self, data: Data):
        self.outputs.append(data)
        return None


def test_identical_payload_is_deduplicated_until_ttl_expires() -> None:
    manager = _manager()
    payload = {"message_type": "head_pose", "sequence": 4}
    key = manager._dedup_key("unity_perception", payload)
    manager._dedup_seen[key] = 100

    assert manager._dedup_key("unity_perception", payload) == key
    manager._prune_dedup_cache(100 + manager._dedup_ttl_ms + 1)
    assert key not in manager._dedup_seen


def test_audio_asr_and_prosody_windows_correlate_on_overlap() -> None:
    manager = _manager()
    asr_payload = {
        "start_ms": 1000,
        "duration_ms": 1200,
        "metadata": {"session_id": "session-a"},
    }
    prosody_payload = {
        "window_start_ms": 1800,
        "window_end_ms": 3000,
        "sample_rate": 16000,
    }
    asr_event = manager._normalize_event("asr_result", asr_payload)
    prosody_event = manager._normalize_event("prosody_features", prosody_payload)
    asr = manager._correlation_descriptor("asr_result", asr_payload, asr_event)
    prosody = manager._correlation_descriptor(
        "prosody_features", prosody_payload, prosody_event
    )

    assert manager._events_correlate(asr, prosody, 500, 600)

    disjoint = dict(prosody, start_ms=5000, end_ms=6000)
    assert not manager._events_correlate(asr, disjoint, 500, 600)


def test_unity_wall_clock_is_not_assumed_to_match_audio_clock() -> None:
    manager = _manager()
    unity_payload = {
        "message_type": "engagement",
        "timestamp_ms": 1200,
        "payload_json": '{"track_id":7,"score":0.9}',
    }
    asr_payload = {"start_ms": 1000, "duration_ms": 1200}
    unity_event = manager._normalize_event("unity_perception", unity_payload)
    asr_event = manager._normalize_event("asr_result", asr_payload)
    unity = manager._correlation_descriptor(
        "unity_perception", unity_payload, unity_event
    )
    asr = manager._correlation_descriptor("asr_result", asr_payload, asr_event)

    assert not manager._events_correlate(unity, asr, 500, 500)


def test_explicit_ids_correlate_and_keep_incompatible_participants_separate() -> None:
    manager = _manager()
    left = {
        "explicit_ids": {"utterance-1"},
        "participant_id": "user-1",
        "session_id": "session-a",
        "start_ms": None,
        "end_ms": None,
        "time_domain": None,
    }
    right = dict(left)

    assert manager._events_correlate(left, right, 100, 200)
    assert not manager._events_correlate(
        left, dict(right, participant_id="user-2"), 100, 200
    )
    assert not manager._events_correlate(
        left, dict(right, session_id="session-b"), 100, 200
    )


def test_bounded_reorder_sorts_only_within_the_same_source() -> None:
    manager = _manager()
    group = [
        {"event": _event("late", "unity", 200), "received_ms": 1},
        {"event": _event("asr", "deepgram_asr", 100), "received_ms": 2},
        {"event": _event("early", "unity", 100), "received_ms": 3},
    ]

    ordered = manager._reorder_by_source(group)

    assert [item["event"]["event_id"] for item in ordered] == [
        "early",
        "asr",
        "late",
    ]


def test_buffer_flush_emits_correlated_ten_events_without_changing_payloads() -> None:
    async def run() -> None:
        manager = _manager()
        ten_env = _TenEnv()
        await manager.on_data(
            ten_env,
            _InputData(
                "asr_result",
                {
                    "id": "asr-1",
                    "text": "ciao",
                    "final": True,
                    "start_ms": 1000,
                    "duration_ms": 900,
                },
            ),
        )
        flush_task = manager._flush_task
        await manager.on_data(
            ten_env,
            _InputData(
                "prosody_features",
                {
                    "feature_set": "eGeMAPSv02",
                    "sample_rate": 16000,
                    "window_start_ms": 1500,
                    "window_end_ms": 2500,
                    "features_json": "{}",
                },
            ),
        )
        assert flush_task is not None
        await flush_task

        emitted = [json.loads(data.get_property_to_json(None)[0]) for data in ten_env.outputs]
        assert len(emitted) == 2
        assert emitted[0]["correlation_id"] == emitted[1]["correlation_id"]
        assert emitted[0]["event_id"] in emitted[1]["related_event_ids"]
        assert emitted[1]["event_id"] in emitted[0]["related_event_ids"]
        asr = next(event for event in emitted if event["event_type"] == "speech_recognition")
        assert json.loads(asr["data_json"])["text"] == "ciao"

    asyncio.run(run())


def test_exact_duplicate_input_is_emitted_once() -> None:
    async def run() -> None:
        manager = _manager()
        ten_env = _TenEnv()
        message = _InputData(
            "unity_perception",
            {
                "message_type": "head_pose",
                "timestamp_ms": 1234,
                "sequence": 7,
                "payload_json": '{"track_id":3,"yaw":-4.5}',
            },
        )
        await manager.on_data(ten_env, message)
        flush_task = manager._flush_task
        await manager.on_data(ten_env, message)
        assert flush_task is not None
        await flush_task
        assert len(ten_env.outputs) == 1

    asyncio.run(run())

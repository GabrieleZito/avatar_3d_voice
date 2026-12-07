from dialogue_manager_python.extension import DialogueManagerExtension


def _manager() -> DialogueManagerExtension:
    # Initialize the state without starting the TEN lifecycle for focused tests.
    manager = DialogueManagerExtension("dialogue_manager_test")
    manager._reset_state()
    return manager


def _event(event_type: str, event_id: str = "event-1") -> dict:
    return {
        "event_id": event_id,
        "event_type": event_type,
        "timestamp_ms": 1234,
        "source": "test_source",
        "sequence": 1,
    }


def test_participant_presence_and_perception_signals_update_state() -> None:
    manager = _manager()
    manager._apply_event(
        _event("participant_entered"), {"participant_id": "user-1"}
    )
    manager._apply_event(
        _event("head_pose", "event-2"),
        {"track_id": 7, "pitch": 1.2, "yaw": -4.5, "roll": 0.3},
    )
    manager._apply_event(
        _event("lrasd", "event-3"),
        {"track_id": 7, "score": 0.91},
    )
    manager._apply_event(
        _event("engagement", "event-4"),
        {"participant_id": "user-1", "score": 0.75},
    )

    participants = manager._state["participants"]
    assert participants["user-1"]["present"] is True
    assert participants["user-1"]["perceptual_signals"]["engagement"]["data"]["score"] == 0.75
    assert participants["7"]["last_head_pose"]["yaw"] == -4.5
    assert participants["7"]["perceptual_signals"]["lrasd"]["data"]["score"] == 0.91


def test_transcript_speaker_and_turn_availability_update_state() -> None:
    manager = _manager()
    manager._apply_event(
        _event("speech_recognition"),
        {
            "text": "Ciao",
            "final": True,
            "language": "it",
            "metadata": {"speaker_id": "speaker-2"},
        },
    )
    manager._apply_event(
        _event("turn_detection", "event-2"), {"available": True}
    )

    assert manager._state["last_transcript"] == {
        "text": "Ciao",
        "final": True,
        "timestamp_ms": 1234,
        "language": "it",
        "speaker_id": "speaker-2",
        "event_id": "event-1",
    }
    assert manager._state["speaker_state"]["current_speaker"] == "speaker-2"
    assert manager._state["participants"]["speaker-2"]["is_speaking"] is True
    assert manager._state["turn_state"]["turn_available"] is True


def test_interpretation_updates_context_and_pending_interactions() -> None:
    manager = _manager()
    manager._apply_event(
        _event("llm_interpretation"),
        {
            "source_event_id": "question-1",
            "participant_id": "user-1",
            "transcript": {"text": "Che tempo fa?"},
            "speech_act": {"type": "question"},
            "intent": {"type": "weather_query", "description": "Ask weather"},
            "conversation": {"topic": "weather", "subtopic": "forecast"},
            "addressee": "avatar",
            "ambiguities": [],
        },
    )

    state = manager._state
    assert state["conversational_context"] == {
        "topic": "weather",
        "subtopic": "forecast",
    }
    assert state["last_intent"]["type"] == "weather_query"
    pending = state["interaction_state"]["pending_interactions"]
    assert len(pending) == 1
    assert pending[0]["interaction_id"] == "question-1"
    assert pending[0]["text"] == "Che tempo fa?"

    manager._apply_event(
        _event("interaction_resolved", "event-2"),
        {"interaction_id": "question-1"},
    )
    assert state["interaction_state"]["pending_interactions"] == []


def test_addressed_to_avatar_keeps_confidence_and_provenance() -> None:
    manager = _manager()
    manager._apply_event(
        _event("engagement"),
        {
            "participant_id": "user-1",
            "addressed_to_avatar": {"value": True, "confidence": 0.87},
        },
    )

    assert manager._state["interaction_state"]["addressed_to_avatar"] == {
        "value": True,
        "confidence": 0.87,
        "source": "test_source",
        "timestamp_ms": 1234,
    }

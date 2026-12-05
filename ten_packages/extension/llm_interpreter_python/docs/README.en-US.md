# LLM Interpreter and State Integration

This TEN extension adapts MIRA's Ollama-based conversation and goal-tree analysis to the project's event graph. It accepts normalized `conversation_event` messages, waits for a final speech segment, and queries the Goal Manager and Memory Manager before interpreting the turn. It then validates the structured result, sends MIRA-compatible tree patches and observations, sends memory candidates, and emits an `llm_interpretation` conversation event for the Dialogue Manager.

The Ollama request uses `POST {ollama_base_url}/api/chat`, non-streaming output, and `format: "json"`. The [Ollama Chat API](https://docs.ollama.com/api/chat) documents this request shape.

## Configuration

- `ollama_base_url`: defaults to `http://127.0.0.1:11434`.
- `ollama_model`: defaults to `llama3.1`; this model must already be installed in Ollama.
- `request_timeout_seconds`: Ollama request timeout; default 45 seconds.
- `turn_flush_delay_seconds`: debounce for final ASR segments; default 0.8 seconds.
- `context_timeout_seconds`: maximum wait for goal and memory context; default 10 seconds.
- `default_participant_id`: fallback participant scope until diarization supplies an ID; default `default`.

The graph reads the base URL and model from `OLLAMA_BASE_URL` and `OLLAMA_MODEL`. Start Ollama separately and install the model configured in the graph.

## Data flow

1. `conversation_event` with `event_type: "speech_recognition"` is buffered until `speech_final`, `EndOfTurn`, or the debounce timer.
2. The extension sends `goal_query` and `memory_query` with the same participant ID and waits for their correlated results.
3. Ollama returns one JSON object with speech act, intent, entities, conversation topic, `goal_tree_patch`, `goal_observations`, and `memory_candidates`.
4. State Integration validates identifiers and field types, then sends `goal_tree_update` (`merge`), `goal_observation`, and `memory_candidate` data to their managers.
5. A normalized `llm_interpretation` event is sent to the Dialogue Manager, which stores it in `last_interpretation` and updates the topic and intent fields in `dialogue_state`.

## MIRA-compatible output example

For a complex request, the model can propose a patch in MIRA's tree shape:

```json
{
  "goals": [
    {
      "goal_id": "goal_abc123_trip",
      "goal_type": "FinalGoal",
      "goal_name": "Organize the Rome trip",
      "description": "Prepare a five-day trip to Rome in December",
      "status": "uncompleted",
      "information": "",
      "score": "",
      "children": [
        {
          "goal_id": "goal_abc123_dates",
          "goal_type": "EpistemicGoal",
          "goal_link": "AND",
          "goal_name": "Clarify travel dates",
          "description": "Find out which dates in December work",
          "status": "uncompleted",
          "information": "",
          "score": "high"
        }
      ]
    }
  ]
}
```

When a user later says they prefer the first week of December, the model should report an observation for the existing `goal_id`. Goal Manager persists it and recalculates parent statuses. The Interpreter uses a short-lived participant ID of `default` unless the input event carries a diarized participant ID.

## Limits

The extension does not send audio to Ollama; it only processes text already produced by ASR. LLM reasoning runs locally through Ollama. On Ollama errors, the failure is logged and no semantic state changes are emitted for that turn.

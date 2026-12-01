# Memory Manager

This TEN extension follows the project's architecture: it accepts memory candidates from the LLM Interpreter, evaluates their confidence and future utility, stores evidence, and answers participant-scoped memory queries.

SQLite stores structured facts, evidence, provenance, confidence, decisions, and conflicts. Hindsight provides per-participant retain, recall, and reflect. Failed writes and forget requests are retried; the relational record remains available when Hindsight is offline.

## Configuration

- `database_path`: SQLite file path; defaults in the graph to `data/memory.sqlite3`.
- `hindsight_url`: Hindsight API URL; empty by default, which disables semantic indexing.
- `hindsight_api_key`: optional API bearer token.
- `minimum_confidence`: candidate confidence threshold, from 0 to 1.
- `minimum_utility`: future-usefulness threshold, from 0 to 1.

Set `HINDSIGHT_BASE_URL` and `HINDSIGHT_API_KEY` in the app environment when using a protected server. Configure the Hindsight service itself with an LLM provider as described in its deployment documentation.

## Inputs

`memory_candidate` fields: `candidate_id`, `participant_id`, `subject`, `predicate`, `value_json`, `content`, `category`, `confidence`, `utility_score`, `source_event_id`, and `observed_at_ms`. `value_json` is a JSON-encoded scalar or object. Use `replace_memory_id` when the interpreter has identified a correction; contradictory facts without an explicit replacement are retained as conflicts. `is_ephemeral` can mark turn-level data that should not enter long-term memory.

Example candidate:

```json
{
  "candidate_id": "candidate-001",
  "participant_id": "user-01",
  "subject": "user-01",
  "predicate": "preferred_transport",
  "value_json": "\"train\"",
  "content": "The user prefers travelling by train.",
  "category": "preference",
  "confidence": 0.94,
  "utility_score": 0.88,
  "source_event_id": "event-123",
  "observed_at_ms": 1780000000000
}
```

`memory_query` fields: `query_id`, `participant_id`, `query`, optional `limit`, and optional `mode` (`recall` or `reflect`). Results and provenance are serialized in `matches_json`; `reflect` also returns `answer`.

`memory_delete` fields: `participant_id` and `memory_id`. It removes the SQLite record and its evidence, then deletes the associated Hindsight source document. If Hindsight is unavailable, an opaque tombstone is retried later and semantic recall for that participant is temporarily suppressed.

The extension thresholds default to `minimum_confidence=0.6` and `minimum_utility=0.5`. Candidate decisions are stored without retaining rejected candidate content, so retries with the same `candidate_id` are idempotent.

The participant ID is required on both inputs so facts and retrieval remain scoped to the correct person.

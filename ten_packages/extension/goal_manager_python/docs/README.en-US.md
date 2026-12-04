# Goal Manager

This TEN extension adapts the goal-tree data model and status handling from [ls-cnr/MIRA](https://github.com/ls-cnr/MIRA) to the project's graph. Each participant has a persistent MIRA-shaped `{"goals": [...]}` tree. Nodes use MIRA fields such as `goal_id`, `goal_type`, `goal_name`, `description`, `status`, `information`, `score`, `goal_link`, and `children`.

SQLite stores each participant's current tree, revision, update IDs, and observation provenance. `merge` dynamically adds or revises nodes by `goal_id`, preserving existing status and gathered information. `replace` installs a new complete tree. `delete_goal` removes a node and its subtree. Optional `expected_revision` prevents applying an update to a stale tree.

The extension implements MIRA-style goal-tree analysis and next-goal selection, but receives analysis results through TEN instead of invoking Ollama itself. The LLM Interpreter / Goal Tree Analyzer supplies `goal_observation`; this extension persists the status, information, and score and recalculates composite goals.

## Configuration

- `database_path`: SQLite file; the graph uses `data/goals.sqlite3`.

## Dynamic tree update

Send a complete MIRA-shaped partial tree with `operation: "merge"`. Existing nodes are matched by stable `goal_id`; new children are appended to their parent.

```json
{
  "participant_id": "user-01",
  "update_id": "tree-update-001",
  "operation": "merge",
  "source_event_id": "event-123",
  "tree_json": "{\"goals\":[{\"goal_id\":\"root\",\"goal_type\":\"FinalGoal\",\"goal_name\":\"Plan a Rome trip\",\"description\":\"Plan the requested trip\",\"status\":\"uncompleted\",\"information\":\"\",\"score\":\"\",\"children\":[{\"goal_id\":\"trip_dates\",\"goal_type\":\"EpistemicGoal\",\"goal_link\":\"AND\",\"goal_name\":\"Choose dates\",\"description\":\"Find out when the trip should happen\",\"status\":\"uncompleted\",\"information\":\"\",\"score\":\"\"}]}]}"
}
```

Send the same root ID with an additional child to add a subgoal later. `goal_link` is `AND` or `OR`; the synthetic root's direct children follow MIRA's AND rule. A merge never overwrites existing progress fields; send a `goal_observation` to change them.

## Goal observation

The upstream analyzer reports MIRA's `completed` / `uncompleted` status and may update the gathered information and relevance score.

```json
{
  "participant_id": "user-01",
  "observation_id": "observation-001",
  "goal_id": "trip_dates",
  "status": "completed",
  "information": "The user wants to travel in December.",
  "score": "high",
  "source_event_id": "event-124",
  "observed_at_ms": 1780000000000
}
```

Composite statuses are recalculated from children. `goal_query` returns the MIRA tree, unresolved frontier goals, and `next_goal_json` (highest score first, with tree order as the tie-breaker). Queries always require `participant_id`.

## Operations and outputs

- `goal_tree_update`: `merge`, `replace`, or `delete_goal`; emits `goal_status` with the updated revision and tree.
- `goal_observation`: applies analyzer output and emits the recalculated tree.
- `goal_query`: emits `goal_result` with tree, unresolved goals, and the next goal.
- Repeating an `update_id` or `observation_id` for the same participant is idempotent.

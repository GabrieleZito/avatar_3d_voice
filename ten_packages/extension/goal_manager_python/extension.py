# This file is part of the avatar_3d_voice project.
import copy
import json
import sqlite3
import time
from pathlib import Path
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

TREE_UPDATE_INPUT = "goal_tree_update"
OBSERVATION_INPUT = "goal_observation"
QUERY_INPUT = "goal_query"
STATUS_OUTPUT = "goal_status"
RESULT_OUTPUT = "goal_result"
GOAL_STATES = {"uncompleted", "completed"}
GOAL_SCORES = {"", "high", "medium", "low"}
GOAL_LINKS = {"AND", "OR"}

class GoalManagerExtension(AsyncExtension):
    """Adapt MIRA's goal-tree state model to persistent TEN data ports."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._db_path = "data/goals.sqlite3"
        self._db: sqlite3.Connection | None = None

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        # Keep the persistent store configurable from the TEN graph.
        value, error = await ten_env.get_property_string("database_path")
        if error is None and value:
            self._db_path = value
        ten_env.log(LogLevel.INFO, "Goal Manager initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        # Create the configured directory before opening the participant store.
        db_file = Path(self._db_path).expanduser()
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(db_file), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._create_schema()
        ten_env.log(LogLevel.INFO, f"Goal Manager started; SQLite database: {db_file}")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
        ten_env.log(LogLevel.INFO, "Goal Manager stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Goal Manager deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        # Each input operation has a distinct output port, but all tree edits share the same store.
        raw_json, error = data.get_property_to_json(None)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR,
                f"Cannot read '{data.get_name()}' data: {error.error_message()}",
            )
            return

        try:
            payload = json.loads(raw_json) if raw_json else {}
            if not isinstance(payload, dict):
                raise ValueError("input data must be a JSON object")

            if data.get_name() == TREE_UPDATE_INPUT:
                result = self._update_tree(payload)
                output_name = STATUS_OUTPUT
            elif data.get_name() == OBSERVATION_INPUT:
                result = self._apply_observation(payload)
                output_name = STATUS_OUTPUT
            elif data.get_name() == QUERY_INPUT:
                result = self._query(payload)
                output_name = RESULT_OUTPUT
            else:
                ten_env.log(
                    LogLevel.WARN, f"Ignoring unexpected input '{data.get_name()}'"
                )
                return
            await self._send_json(ten_env, output_name, result)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            ten_env.log(LogLevel.ERROR, f"Invalid goal request: {error}")
        except sqlite3.Error as error:
            ten_env.log(LogLevel.ERROR, f"Goal database request failed: {error}")

    def _create_schema(self) -> None:
        assert self._db is not None
        # Store MIRA-compatible trees as documents and retain idempotency/provenance.
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS mira_goal_trees (
                participant_id TEXT PRIMARY KEY,
                revision INTEGER NOT NULL,
                tree_json TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mira_goal_tree_updates (
                participant_id TEXT NOT NULL,
                update_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                source_event_id TEXT,
                revision INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                PRIMARY KEY (participant_id, update_id)
            );
            CREATE TABLE IF NOT EXISTS mira_goal_observations (
                participant_id TEXT NOT NULL,
                observation_id TEXT NOT NULL,
                goal_id TEXT NOT NULL,
                status TEXT NOT NULL,
                information TEXT,
                score TEXT,
                source_event_id TEXT,
                observed_at_ms INTEGER NOT NULL,
                PRIMARY KEY (participant_id, observation_id)
            );
            """
        )
        self._db.commit()

    def _update_tree(self, request: dict[str, Any]) -> dict[str, Any]:
        # A merge adds/revises branches while preserving existing progress by goal_id.
        participant_id = self._required_string(request, "participant_id")
        update_id = self._required_string(request, "update_id")
        operation = request.get("operation", "merge")
        if operation not in {"merge", "replace", "delete_goal"}:
            raise ValueError("operation must be 'merge', 'replace', or 'delete_goal'")
        source_event_id = self._optional_string(request, "source_event_id")
        expected_revision = request.get("expected_revision")
        if expected_revision is not None:
            expected_revision = self._integer(expected_revision, "expected_revision")

        incoming_tree = None
        delete_goal_id = None
        if operation in {"merge", "replace"}:
            incoming_tree = self._parse_tree(request.get("tree_json"))
        else:
            delete_goal_id = self._required_string(request, "goal_id")

        assert self._db is not None
        now_ms = self._now_ms()
        try:
            # Serialize the idempotency check and mutation so retries cannot apply twice.
            self._db.execute("BEGIN IMMEDIATE")
            existing_update = self._db.execute(
                "SELECT revision FROM mira_goal_tree_updates "
                "WHERE participant_id = ? AND update_id = ?",
                (participant_id, update_id),
            ).fetchone()
            current = self._load_tree(participant_id)
            if existing_update is not None:
                # Return the current tree for a retry instead of replaying the old mutation.
                self._db.commit()
                return self._tree_status(
                    participant_id,
                    current["revision"],
                    current["tree"],
                    update_id=update_id,
                    reason="update_already_processed",
                )

            if expected_revision is not None and expected_revision != current["revision"]:
                # Reject stale LLM patches rather than silently overwriting newer progress.
                raise ValueError(
                    f"stale tree revision: expected {expected_revision}, current {current['revision']}"
                )

            if operation == "replace":
                updated_tree = incoming_tree
            elif operation == "merge":
                updated_tree = self._merge_trees(current["tree"], incoming_tree)
            else:
                updated_tree, removed = self._delete_goal(
                    current["tree"], delete_goal_id
                )
                if not removed:
                    raise ValueError("goal_id was not found in this participant's tree")

            self._refresh_goal_statuses(updated_tree)
            revision = current["revision"] + 1
            self._save_tree(participant_id, revision, updated_tree, now_ms)
            self._db.execute(
                "INSERT INTO mira_goal_tree_updates VALUES (?, ?, ?, ?, ?, ?)",
                (
                    participant_id,
                    update_id,
                    operation,
                    source_event_id,
                    revision,
                    now_ms,
                ),
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._tree_status(
            participant_id,
            revision,
            updated_tree,
            update_id=update_id,
            reason=operation,
        )

    def _apply_observation(self, observation: dict[str, Any]) -> dict[str, Any]:
        # Apply the analyzer's MIRA status/information/score output to one live node.
        participant_id = self._required_string(observation, "participant_id")
        observation_id = self._required_string(observation, "observation_id")
        goal_id = self._required_string(observation, "goal_id")
        status = observation.get("status")
        if status not in GOAL_STATES:
            raise ValueError(f"status must be one of {sorted(GOAL_STATES)}")
        information = observation.get("information")
        score = observation.get("score")
        source_event_id = self._optional_string(observation, "source_event_id")
        observed_at_ms = self._integer(
            observation.get("observed_at_ms", self._now_ms()), "observed_at_ms"
        )
        if information is not None and not isinstance(information, str):
            raise ValueError("information must be a string or null")
        if score is not None:
            if not isinstance(score, str) or score.lower() not in GOAL_SCORES:
                raise ValueError("score must be 'high', 'medium', 'low', or empty")
            score = score.lower()

        assert self._db is not None
        try:
            # Observation deduplication and status recalculation must commit together.
            self._db.execute("BEGIN IMMEDIATE")
            prior = self._db.execute(
                "SELECT goal_id FROM mira_goal_observations "
                "WHERE participant_id = ? AND observation_id = ?",
                (participant_id, observation_id),
            ).fetchone()
            current = self._load_tree(participant_id)
            if prior is not None:
                # Repeated observation IDs are idempotent and do not increment revision.
                self._db.commit()
                if prior["goal_id"] != goal_id:
                    raise ValueError("observation_id was already used for another goal")
                return self._tree_status(
                    participant_id,
                    current["revision"],
                    current["tree"],
                    observation_id=observation_id,
                    reason="observation_already_processed",
                )

            goal = self._find_goal(current["tree"], goal_id)
            if goal is None:
                raise ValueError("goal_id does not exist in this participant's tree")
            goal["status"] = status
            if information is not None:
                goal["information"] = information
            if score is not None:
                goal["score"] = score
            self._refresh_goal_statuses(current["tree"])
            revision = current["revision"] + 1
            self._save_tree(participant_id, revision, current["tree"], observed_at_ms)
            self._db.execute(
                "INSERT INTO mira_goal_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    participant_id,
                    observation_id,
                    goal_id,
                    status,
                    information,
                    score,
                    source_event_id,
                    observed_at_ms,
                ),
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._tree_status(
            participant_id,
            revision,
            current["tree"],
            observation_id=observation_id,
            reason="observation_applied",
        )

    def _query(self, request: dict[str, Any]) -> dict[str, Any]:
        # Return the original MIRA tree shape plus actionable unsatisfied leaf goals.
        participant_id = self._required_string(request, "participant_id")
        query_id = self._optional_string(request, "query_id") or ""
        goal_id = self._optional_string(request, "goal_id")
        limit = self._integer(request.get("limit", 100), "limit")
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")

        current = self._load_tree(participant_id)
        tree = copy.deepcopy(current["tree"])
        if goal_id is not None:
            target = self._find_goal(tree, goal_id)
            if target is None:
                raise ValueError("goal_id does not exist in this participant's tree")
            tree = {"goals": [target]}
        self._refresh_goal_statuses(tree)
        pending = self._actionable_goals(tree)[:limit]
        next_goal = self._choose_next_goal(pending)
        return {
            "query_id": query_id,
            "participant_id": participant_id,
            "revision": current["revision"],
            "goal_tree_json": self._dump(tree),
            "unsatisfied_goals_json": self._dump(pending),
            "next_goal_json": self._dump(next_goal),
        }

    def _load_tree(self, participant_id: str) -> dict[str, Any]:
        assert self._db is not None
        row = self._db.execute(
            "SELECT revision, tree_json FROM mira_goal_trees WHERE participant_id = ?",
            (participant_id,),
        ).fetchone()
        if row is None:
            return {"revision": 0, "tree": {"goals": []}}
        return {"revision": row["revision"], "tree": json.loads(row["tree_json"])}

    def _save_tree(
        self, participant_id: str, revision: int, tree: dict[str, Any], updated_at_ms: int
    ) -> None:
        assert self._db is not None
        self._db.execute(
            """INSERT INTO mira_goal_trees VALUES (?, ?, ?, ?)
            ON CONFLICT(participant_id) DO UPDATE SET
                revision = excluded.revision,
                tree_json = excluded.tree_json,
                updated_at_ms = excluded.updated_at_ms""",
            (participant_id, revision, self._dump(tree), updated_at_ms),
        )

    def _parse_tree(self, raw_tree: Any) -> dict[str, Any]:
        # Parse into the MIRA public shape, then validate every node before persistence.
        if not isinstance(raw_tree, str):
            raise ValueError("tree_json must be a JSON-encoded MIRA goal tree")
        try:
            tree = json.loads(raw_tree)
        except json.JSONDecodeError as error:
            raise ValueError("tree_json must contain valid JSON") from error
        if not isinstance(tree, dict) or not isinstance(tree.get("goals"), list):
            raise ValueError("tree_json must have the MIRA shape {'goals': [...]}")
        seen: set[str] = set()
        tree["goals"] = [self._normalize_goal(goal, seen, is_root=True) for goal in tree["goals"]]
        return tree

    def _normalize_goal(
        self, goal: Any, seen: set[str], *, is_root: bool = False
    ) -> dict[str, Any]:
        if not isinstance(goal, dict):
            raise ValueError("each goal must be a JSON object")
        goal_id = self._required_string(goal, "goal_id")
        if goal_id in seen:
            raise ValueError(f"goal_id '{goal_id}' appears more than once in the tree")
        seen.add(goal_id)
        goal_type = self._required_string(goal, "goal_type")
        goal_name = self._required_string(goal, "goal_name")
        description = goal.get("description", "")
        information = goal.get("information", "")
        status = goal.get("status", "uncompleted")
        score = goal.get("score", "")
        goal_link = str(goal.get("goal_link", "AND")).upper()
        children = goal.get("children", [])
        if not isinstance(description, str) or not isinstance(information, str):
            raise ValueError("description and information must be strings")
        if status not in GOAL_STATES:
            raise ValueError(f"status must be one of {sorted(GOAL_STATES)}")
        if not isinstance(score, str) or score.lower() not in GOAL_SCORES:
            raise ValueError("score must be 'high', 'medium', 'low', or empty")
        if goal_link not in GOAL_LINKS:
            raise ValueError("goal_link must be 'AND' or 'OR'")
        if not isinstance(children, list):
            raise ValueError("children must be a list")
        # Whitelist MIRA fields so arbitrary model output cannot enter the stored tree.
        normalized = {
            "goal_id": goal_id,
            "goal_type": goal_type,
            "goal_name": goal_name,
            "description": description,
            "status": status,
            "information": information,
            "score": score.lower(),
        }
        if not is_root or "goal_link" in goal:
            normalized["goal_link"] = goal_link
        if children:
            normalized["children"] = [
                self._normalize_goal(child, seen) for child in children
            ]
        return normalized

    def _merge_trees(
        self, existing_tree: dict[str, Any], incoming_tree: dict[str, Any]
    ) -> dict[str, Any]:
        # Stable goal IDs let new branches merge without resetting gathered information or status.
        merged = copy.deepcopy(existing_tree)

        def merge_list(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> None:
            by_id = {goal["goal_id"]: goal for goal in existing}
            for new_goal in incoming:
                prior = by_id.get(new_goal["goal_id"])
                if prior is None:
                    existing.append(copy.deepcopy(new_goal))
                    by_id[new_goal["goal_id"]] = existing[-1]
                    continue
                for field in ("goal_type", "goal_name", "description", "goal_link"):
                    if field in new_goal:
                        prior[field] = new_goal[field]
                prior_children = prior.setdefault("children", [])
                merge_list(prior_children, new_goal.get("children", []))
                if not prior_children:
                    prior.pop("children", None)

        merge_list(merged["goals"], incoming_tree["goals"])
        # Validate IDs across the merged result after combining existing and new branches.
        seen: set[str] = set()
        merged["goals"] = [
            self._normalize_goal(goal, seen, is_root=True) for goal in merged["goals"]
        ]
        return merged

    def _delete_goal(
        self, tree: dict[str, Any], goal_id: str
    ) -> tuple[dict[str, Any], bool]:
        # Deleting a composite node also removes its descendants from the live tree.
        updated = copy.deepcopy(tree)

        def filter_goals(goals: list[dict[str, Any]]) -> bool:
            removed = False
            retained = []
            for goal in goals:
                if goal["goal_id"] == goal_id:
                    removed = True
                    continue
                children = goal.get("children", [])
                if filter_goals(children):
                    removed = True
                if children:
                    goal["children"] = children
                else:
                    goal.pop("children", None)
                retained.append(goal)
            goals[:] = retained
            return removed

        return updated, filter_goals(updated["goals"])

    def _apply_goal_status(self, goal: dict[str, Any], *, is_root: bool = False) -> str:
        # Preserve MIRA's completed/uncompleted leaf state and derive composite states.
        # AND children must all finish; OR children need one completed alternative.
        children = goal.get("children", [])
        if not children:
            return goal["status"]
        child_statuses = [self._apply_goal_status(child) for child in children]
        if is_root:
            complete = all(status == "completed" for status in child_statuses)
        else:
            and_children = [
                child
                for child in children
                if child.get("goal_link", "AND") == "AND"
            ]
            or_children = [
                child
                for child in children
                if child.get("goal_link", "AND") == "OR"
            ]
            complete = all(child["status"] == "completed" for child in and_children)
            if or_children:
                complete = complete and any(
                    child["status"] == "completed" for child in or_children
                )
        goal["status"] = "completed" if complete else "uncompleted"
        return goal["status"]

    def _refresh_goal_statuses(self, tree: dict[str, Any]) -> None:
        # MIRA's root goal is satisfied only when every top-level goal is satisfied.
        for root in tree.get("goals", []):
            self._apply_goal_status(root, is_root=True)

    def _actionable_goals(self, tree: dict[str, Any]) -> list[dict[str, Any]]:
        # Return unresolved frontier goals, following MIRA's Goal Tree Analyzer pattern.
        # A composite goal is expanded until the first unresolved leaves that need information.
        actionable: list[dict[str, Any]] = []

        def visit(goal: dict[str, Any]) -> None:
            if goal["status"] == "completed":
                return
            open_children = [
                child
                for child in goal.get("children", [])
                if child["status"] == "uncompleted"
            ]
            if open_children:
                for child in open_children:
                    visit(child)
                return
            actionable.append({key: value for key, value in goal.items() if key != "children"})

        for root in tree.get("goals", []):
            visit(root)
        return actionable

    @staticmethod
    def _choose_next_goal(goals: list[dict[str, Any]]) -> dict[str, Any] | None:
        # MIRA scores unresolved goals as high/medium/low; keep their original order on ties.
        rank = {"high": 0, "medium": 1, "low": 2, "": 3}
        ranked = sorted(enumerate(goals), key=lambda item: (rank[item[1].get("score", "")], item[0]))
        return ranked[0][1] if ranked else None

    def _tree_status(
        self,
        participant_id: str,
        revision: int,
        tree: dict[str, Any],
        *,
        reason: str,
        update_id: str = "",
        observation_id: str = "",
    ) -> dict[str, Any]:
        return {
            "participant_id": participant_id,
            "revision": revision,
            "update_id": update_id,
            "observation_id": observation_id,
            "reason": reason,
            "goal_tree_json": self._dump(tree),
        }

    @classmethod
    def _find_goal(cls, tree: dict[str, Any], goal_id: str) -> dict[str, Any] | None:
        for goal in tree.get("goals", []):
            if goal["goal_id"] == goal_id:
                return goal
            found = cls._find_goal({"goals": goal.get("children", [])}, goal_id)
            if found is not None:
                return found
        return None

    @staticmethod
    def _required_string(payload: dict[str, Any], key: str) -> str:
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} is required and must be a non-empty string")
        return value.strip()

    @staticmethod
    def _optional_string(payload: dict[str, Any], key: str) -> str | None:
        value = payload.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{key} must be a string or null")
        return value.strip() if value else None

    @staticmethod
    def _integer(value: Any, key: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{key} must be an integer")
        return value

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    @staticmethod
    def _now_ms() -> int:
        return time.time_ns() // 1_000_000

    async def _send_json(
        self, ten_env: AsyncTenEnv, output_name: str, payload: dict[str, Any]
    ) -> None:
        output = Data.create(output_name)
        error = output.set_property_from_json(None, self._dump(payload))
        if error is not None:
            ten_env.log(
                LogLevel.ERROR, f"Cannot create {output_name}: {error.error_message()}"
            )
            return
        error = await ten_env.send_data(output)
        if error is not None:
            ten_env.log(
                LogLevel.ERROR, f"Cannot send {output_name}: {error.error_message()}"
            )

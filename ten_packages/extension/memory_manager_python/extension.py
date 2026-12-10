# This file is part of the avatar_3d_voice project.
import asyncio
import contextlib
import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from hindsight_client import Hindsight
from ten_runtime import (
    AsyncExtension,
    AsyncTenEnv,
    Cmd,
    CmdResult,
    Data,
    LogLevel,
    StatusCode,
)


CANDIDATE_INPUT = "memory_candidate"
QUERY_INPUT = "memory_query"
DELETE_INPUT = "memory_delete"
RESULT_OUTPUT = "memory_result"
STATUS_OUTPUT = "memory_status"


class MemoryManagerExtension(AsyncExtension):
    """Manage durable, attributable user memories with SQL and Hindsight."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._db_path = "data/memory.sqlite3"
        self._hindsight_url = ""
        self._hindsight_api_key = ""
        self._minimum_confidence = 0.6
        self._minimum_utility = 0.5
        self._db: sqlite3.Connection | None = None
        self._hindsight: Hindsight | None = None
        self._known_banks: set[str] = set()
        self._lock = asyncio.Lock()
        self._retry_task: asyncio.Task[None] | None = None
        self._ten_env: AsyncTenEnv | None = None

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        # TEN graph properties keep database paths and credentials out of code.
        self._db_path = await self._read_string_property(
            ten_env, "database_path", self._db_path
        )
        self._hindsight_url = await self._read_string_property(
            ten_env, "hindsight_url", self._hindsight_url
        )
        self._hindsight_api_key = await self._read_string_property(
            ten_env, "hindsight_api_key", self._hindsight_api_key
        )
        self._minimum_confidence = await self._read_float_property(
            ten_env, "minimum_confidence", self._minimum_confidence
        )
        self._minimum_utility = await self._read_float_property(
            ten_env, "minimum_utility", self._minimum_utility
        )
        ten_env.log(LogLevel.INFO, "Memory Manager initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        self._ten_env = ten_env
        db_file = Path(self._db_path).expanduser()
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(db_file), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._create_schema()

        # SQLite remains the source of truth when the semantic service is offline.
        if self._hindsight_url:
            self._hindsight = Hindsight(
                base_url=self._hindsight_url,
                timeout=5.0,
                api_key=self._hindsight_api_key or None,
            )
            # Index facts that were recorded while Hindsight was not configured.
            assert self._db is not None
            self._db.execute(
                "UPDATE memories SET hindsight_sync_state = 'pending' "
                "WHERE hindsight_sync_state = 'disabled' "
                "AND status IN ('active', 'conflicted')"
            )
            self._db.commit()
            self._retry_task = asyncio.create_task(self._retry_hindsight_sync())

        ten_env.log(
            LogLevel.INFO,
            f"Memory Manager started; SQLite database: {db_file}",
        )

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        if self._retry_task is not None:
            self._retry_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._retry_task
            self._retry_task = None
        if self._hindsight is not None:
            await self._hindsight.aclose()
            self._hindsight = None
        if self._db is not None:
            self._db.close()
            self._db = None
        ten_env.log(LogLevel.INFO, "Memory Manager stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Memory Manager deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        # One lock protects the shared SQLite connection and keeps each request's SQL sequence atomic.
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

            async with self._lock:
                if data.get_name() == CANDIDATE_INPUT:
                    result = await self._retain_candidate(payload)
                    output_name = STATUS_OUTPUT
                elif data.get_name() == QUERY_INPUT:
                    result = await self._recall(payload)
                    output_name = RESULT_OUTPUT
                elif data.get_name() == DELETE_INPUT:
                    result = await self._forget_memory(payload)
                    output_name = STATUS_OUTPUT
                else:
                    ten_env.log(
                        LogLevel.WARN,
                        f"Ignoring unexpected input '{data.get_name()}'",
                    )
                    return
            await self._send_json(ten_env, output_name, result)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            ten_env.log(LogLevel.ERROR, f"Invalid memory request: {error}")
        except Exception as error:
            ten_env.log(LogLevel.ERROR, f"Memory request failed: {error}")

    def _create_schema(self) -> None:
        assert self._db is not None
        # Facts, provenance, decisions, and forget requests are kept separately.
        self._db.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS memories (
                memory_id TEXT PRIMARY KEY,
                participant_id TEXT NOT NULL,
                subject TEXT NOT NULL,
                predicate TEXT NOT NULL,
                value_json TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0.5,
                utility_score REAL NOT NULL DEFAULT 0.5,
                source_event_id TEXT,
                observed_at_ms INTEGER NOT NULL,
                subject_key TEXT NOT NULL DEFAULT '',
                predicate_key TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                superseded_by TEXT,
                hindsight_document_id TEXT,
                hindsight_synced INTEGER NOT NULL DEFAULT 0,
                hindsight_sync_state TEXT NOT NULL DEFAULT 'pending',
                hindsight_error TEXT,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS memory_evidence (
                evidence_id TEXT PRIMARY KEY,
                candidate_id TEXT,
                memory_id TEXT NOT NULL REFERENCES memories(memory_id),
                source_event_id TEXT,
                content TEXT NOT NULL,
                confidence REAL NOT NULL,
                utility_score REAL NOT NULL DEFAULT 0.5,
                observed_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_decisions (
                candidate_id TEXT PRIMARY KEY,
                participant_id TEXT NOT NULL,
                memory_id TEXT,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                decided_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_tombstones (
                tombstone_id TEXT PRIMARY KEY,
                participant_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                sync_state TEXT NOT NULL,
                last_error TEXT,
                created_at_ms INTEGER NOT NULL,
                synced_at_ms INTEGER
            );
            CREATE INDEX IF NOT EXISTS memories_by_participant
                ON memories(participant_id, status, observed_at_ms);
            CREATE INDEX IF NOT EXISTS tombstones_by_sync
                ON memory_tombstones(sync_state, participant_id);
            """
        )

        # Add columns introduced after the first local prototype was created.
        self._ensure_column("memories", "utility_score", "REAL NOT NULL DEFAULT 0.5")
        self._ensure_column("memories", "subject_key", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("memories", "predicate_key", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("memories", "superseded_by", "TEXT")
        self._ensure_column("memories", "hindsight_document_id", "TEXT")
        self._ensure_column(
            "memories", "hindsight_sync_state", "TEXT NOT NULL DEFAULT 'pending'"
        )
        self._ensure_column("memories", "hindsight_error", "TEXT")
        self._ensure_column("memories", "updated_at_ms", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("memory_evidence", "candidate_id", "TEXT")
        self._ensure_column(
            "memory_evidence", "utility_score", "REAL NOT NULL DEFAULT 0.5"
        )
        # Add indexes only after the upgrade columns exist on older local databases.
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS memories_by_fact_key "
            "ON memories(participant_id, subject_key, predicate_key, status)"
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS memories_by_hindsight_sync "
            "ON memories(hindsight_sync_state, status)"
        )
        self._db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS evidence_by_candidate "
            "ON memory_evidence(candidate_id) WHERE candidate_id IS NOT NULL"
        )
        self._db.execute(
            "UPDATE memories SET subject_key = lower(trim(subject)) "
            "WHERE subject_key = ''"
        )
        self._db.execute(
            "UPDATE memories SET predicate_key = lower(trim(predicate)) "
            "WHERE predicate_key = ''"
        )
        # Preserve the old sync flag while moving upgraded databases to named states.
        self._db.execute(
            "UPDATE memories SET hindsight_sync_state = "
            "CASE WHEN hindsight_synced = 1 THEN 'synced' ELSE 'pending' END "
            "WHERE hindsight_sync_state = 'pending' AND hindsight_synced = 1"
        )
        legacy_rows = self._db.execute(
            "SELECT memory_id, hindsight_synced FROM memories "
            "WHERE hindsight_document_id IS NULL"
        ).fetchall()
        for row in legacy_rows:
            self._db.execute(
                "UPDATE memories SET hindsight_document_id = ?, "
                "hindsight_sync_state = ? WHERE memory_id = ?",
                (
                    self._hindsight_document_id(row["memory_id"]),
                    "synced" if row["hindsight_synced"] else "pending",
                    row["memory_id"],
                ),
            )
        self._db.commit()

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        assert self._db is not None
        columns = {
            row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")
        }
        if column not in columns:
            self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    async def _retain_candidate(self, candidate: dict[str, Any]) -> dict[str, Any]:
        # Interpreter confidence and utility scores make retention policy explicit.
        candidate_id = self._required_string(candidate, "candidate_id")
        participant_id = self._required_string(candidate, "participant_id")
        subject = self._required_string(candidate, "subject")
        predicate = self._required_string(candidate, "predicate")
        content = self._required_string(candidate, "content")
        category = self._required_string(candidate, "category")
        try:
            value = json.loads(candidate["value_json"])
        except (KeyError, json.JSONDecodeError, TypeError) as error:
            raise ValueError("value_json must contain a valid JSON value") from error
        value_json = json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True
        )
        confidence = self._score(candidate, "confidence", default=0.5)
        utility = self._score(candidate, "utility_score", default=0.5)
        observed_at_ms = self._timestamp(candidate.get("observed_at_ms"))
        source_event_id = candidate.get("source_event_id")
        if source_event_id is not None and not isinstance(source_event_id, str):
            raise ValueError("source_event_id must be a string or null")

        # Reject low-confidence or low-utility items before either store sees them.
        rejection_reason = None
        if confidence < self._minimum_confidence:
            rejection_reason = "confidence_below_threshold"
        elif utility < self._minimum_utility:
            rejection_reason = "utility_below_threshold"
        elif candidate.get("is_ephemeral") is True:
            rejection_reason = "ephemeral_information"
        if rejection_reason is not None:
            return self._record_rejection(
                candidate_id, participant_id, rejection_reason
            )

        assert self._db is not None
        now_ms = self._now_ms()
        subject_key = self._normalize_key(subject)
        predicate_key = self._normalize_key(predicate)
        replace_memory_id = candidate.get("replace_memory_id")
        if replace_memory_id is not None and not isinstance(replace_memory_id, str):
            raise ValueError("replace_memory_id must be a string or null")

        try:
            self._db.execute("BEGIN IMMEDIATE")
            prior_decision = self._db.execute(
                "SELECT status, reason, memory_id FROM memory_decisions "
                "WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
            if prior_decision is not None:
                self._db.commit()
                return self._decision_result(candidate_id, prior_decision)

            prior_evidence = self._db.execute(
                "SELECT memory_id FROM memory_evidence WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
            if prior_evidence is not None:
                self._db.commit()
                return {
                    "action": "retain",
                    "candidate_id": candidate_id,
                    "memory_id": prior_evidence["memory_id"],
                    "status": "duplicate_candidate",
                    "reason": "candidate_id_already_seen",
                    "hindsight_sync_state": self._sync_state_for(
                        prior_evidence["memory_id"]
                    ),
                }

            conflicts = self._db.execute(
                """
                SELECT memory_id, value_json, hindsight_document_id
                FROM memories
                WHERE participant_id = ? AND subject_key = ? AND predicate_key = ?
                  AND status IN ('active', 'conflicted')
                ORDER BY observed_at_ms DESC
                """,
                (participant_id, subject_key, predicate_key),
            ).fetchall()
            same_fact = next(
                (row for row in conflicts if row["value_json"] == value_json), None
            )

            if same_fact is not None:
                # Repeated evidence strengthens an existing fact instead of creating another row.
                memory_id = same_fact["memory_id"]
                self._add_evidence(
                    candidate_id,
                    memory_id,
                    source_event_id,
                    content,
                    confidence,
                    utility,
                    observed_at_ms,
                )
                self._db.execute(
                    """
                    UPDATE memories
                    SET confidence = MAX(confidence, ?),
                        utility_score = MAX(utility_score, ?),
                        observed_at_ms = MAX(observed_at_ms, ?),
                        updated_at_ms = ?
                    WHERE memory_id = ?
                    """,
                    (confidence, utility, observed_at_ms, now_ms, memory_id),
                )
                self._record_decision_in_transaction(
                    candidate_id,
                    participant_id,
                    memory_id,
                    "duplicate_fact",
                    "same_participant_subject_predicate_and_value",
                    now_ms,
                )
                self._db.commit()
                return {
                    "action": "retain",
                    "candidate_id": candidate_id,
                    "memory_id": memory_id,
                    "status": "duplicate_fact",
                    "reason": "evidence_added_to_existing_fact",
                    "hindsight_sync_state": self._sync_state_for(memory_id),
                }

            replace_row = None
            if replace_memory_id:
                replace_row = self._db.execute(
                    """
                    SELECT memory_id, hindsight_document_id FROM memories
                    WHERE memory_id = ? AND participant_id = ?
                      AND subject_key = ? AND predicate_key = ?
                      AND status IN ('active', 'conflicted')
                    """,
                    (replace_memory_id, participant_id, subject_key, predicate_key),
                ).fetchone()
                if replace_row is None:
                    raise ValueError(
                        "replace_memory_id must identify a current fact for this participant and key"
                    )

            memory_id = candidate_id
            document_id = (
                replace_row["hindsight_document_id"]
                if replace_row and replace_row["hindsight_document_id"]
                else self._hindsight_document_id(memory_id)
            )
            remaining_conflicts = [
                row
                for row in conflicts
                if replace_row is None or row["memory_id"] != replace_row["memory_id"]
            ]
            status = "conflicted" if remaining_conflicts else "active"

            # Keep contradictory values side by side so later retrieval can expose uncertainty.
            self._db.execute(
                """
                INSERT INTO memories (
                    memory_id, participant_id, subject, predicate, value_json,
                    content, category, confidence, utility_score, source_event_id,
                    observed_at_ms, subject_key, predicate_key, status,
                    hindsight_document_id, hindsight_synced,
                    hindsight_sync_state, created_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    memory_id,
                    participant_id,
                    subject,
                    predicate,
                    value_json,
                    content,
                    category,
                    confidence,
                    utility,
                    source_event_id,
                    observed_at_ms,
                    subject_key,
                    predicate_key,
                    status,
                    document_id,
                    "pending" if self._hindsight is not None else "disabled",
                    now_ms,
                    now_ms,
                ),
            )
            self._add_evidence(
                candidate_id,
                memory_id,
                source_event_id,
                content,
                confidence,
                utility,
                observed_at_ms,
            )

            if replace_row is not None:
                # Explicit corrections supersede the old fact and reuse its Hindsight document key.
                self._db.execute(
                    """
                    UPDATE memories
                    SET status = 'superseded', superseded_by = ?,
                        hindsight_document_id = NULL,
                        hindsight_sync_state = 'replaced', updated_at_ms = ?
                    WHERE memory_id = ?
                    """,
                    (memory_id, now_ms, replace_row["memory_id"]),
                )
                self._db.execute(
                    "UPDATE memory_decisions SET status = 'superseded', "
                    "reason = ? WHERE memory_id = ?",
                    (f"superseded_by:{memory_id}", replace_row["memory_id"]),
                )
            if status == "conflicted":
                self._db.executemany(
                    "UPDATE memories SET status = 'conflicted', updated_at_ms = ? "
                    "WHERE memory_id = ?",
                    [(now_ms, row["memory_id"]) for row in remaining_conflicts],
                )

            decision_status = "updated" if replace_row is not None else status
            decision_reason = (
                f"superseded:{replace_row['memory_id']}"
                if replace_row is not None
                else "new_fact" if status == "active" else "contradicts_existing_fact"
            )
            self._record_decision_in_transaction(
                candidate_id,
                participant_id,
                memory_id,
                decision_status,
                decision_reason,
                now_ms,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        # Commit the relational fact first; network failure must not undo local memory.
        sync_state = await self._sync_memory(memory_id)
        return {
            "action": "retain",
            "candidate_id": candidate_id,
            "memory_id": memory_id,
            "status": decision_status,
            "reason": decision_reason,
            "hindsight_sync_state": sync_state,
        }

    def _record_rejection(
        self, candidate_id: str, participant_id: str, reason: str
    ) -> dict[str, Any]:
        assert self._db is not None
        now_ms = self._now_ms()
        self._db.execute("BEGIN IMMEDIATE")
        prior = self._db.execute(
            "SELECT status, reason, memory_id FROM memory_decisions WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if prior is not None:
            self._db.commit()
            return self._decision_result(candidate_id, prior)
        prior_memory = self._db.execute(
            "SELECT memory_id FROM memory_evidence WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if prior_memory is not None:
            self._db.commit()
            return {
                "action": "retain",
                "candidate_id": candidate_id,
                "memory_id": prior_memory["memory_id"],
                "status": "duplicate_candidate",
                "reason": "candidate_id_already_seen",
                "hindsight_sync_state": self._sync_state_for(
                    prior_memory["memory_id"]
                ),
            }
        self._record_decision_in_transaction(
            candidate_id, participant_id, None, "rejected", reason, now_ms
        )
        self._db.commit()
        return {
            "action": "retain",
            "candidate_id": candidate_id,
            "status": "rejected",
            "reason": reason,
            "hindsight_sync_state": "not_sent",
        }

    def _add_evidence(
        self,
        candidate_id: str,
        memory_id: str,
        source_event_id: str | None,
        content: str,
        confidence: float,
        utility: float,
        observed_at_ms: int,
    ) -> None:
        assert self._db is not None
        self._db.execute(
            """
            INSERT INTO memory_evidence (
                evidence_id, candidate_id, memory_id, source_event_id,
                content, confidence, utility_score, observed_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate_id,
                candidate_id,
                memory_id,
                source_event_id,
                content,
                confidence,
                utility,
                observed_at_ms,
            ),
        )

    def _record_decision_in_transaction(
        self,
        candidate_id: str,
        participant_id: str,
        memory_id: str | None,
        status: str,
        reason: str,
        decided_at_ms: int,
    ) -> None:
        assert self._db is not None
        self._db.execute(
            """
            INSERT INTO memory_decisions (
                candidate_id, participant_id, memory_id, status, reason, decided_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (candidate_id, participant_id, memory_id, status, reason, decided_at_ms),
        )

    async def _sync_memory(self, memory_id: str) -> str:
        # Hindsight is a semantic index of SQLite facts, not the authoritative store.
        assert self._db is not None
        row = self._db.execute(
            "SELECT * FROM memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()
        if row is None:
            return "missing"
        if self._hindsight is None:
            self._set_memory_sync_state(memory_id, "disabled", None)
            return "disabled"

        participant_id = row["participant_id"]
        bank_id = self._bank_id(participant_id)
        try:
            await self._ensure_bank(bank_id)
            # A stable document ID makes retries idempotent and replacements atomic.
            result = await self._hindsight.aretain(
                bank_id=bank_id,
                content=row["content"],
                context=(
                    f"Long-term user memory; category={row['category']}; "
                    f"subject={row['subject']}; predicate={row['predicate']}"
                ),
                timestamp=datetime.fromtimestamp(
                    row["observed_at_ms"] / 1000, tz=timezone.utc
                ),
                document_id=row["hindsight_document_id"],
                update_mode="replace",
                metadata={
                    "participant_hash": bank_id.removeprefix("user_"),
                    "memory_id": row["memory_id"],
                    "source_event_id": row["source_event_id"] or "",
                    "category": row["category"],
                },
                tags=[f"category:{self._normalize_key(row['category'])}"],
            )
            if not result.success:
                raise RuntimeError("Hindsight retain returned success=false")
            self._set_memory_sync_state(memory_id, "synced", None)
            return "synced"
        except Exception as error:
            # Keep the SQL fact and retry the semantic index in the background.
            self._set_memory_sync_state(memory_id, "pending", str(error)[:500])
            if self._ten_env is not None:
                self._ten_env.log(
                    LogLevel.WARN,
                    f"Hindsight retain pending for memory {memory_id}: {error}",
                )
            return "pending"

    async def _ensure_bank(self, bank_id: str) -> None:
        if self._hindsight is None or bank_id in self._known_banks:
            return
        # Each participant gets an isolated Hindsight bank, configured for memory.
        await self._hindsight.acreate_bank(
            bank_id=bank_id,
            retain_mission=(
                "Retain durable preferences, interests, habits, personal facts, "
                "and recurring projects. Ignore transient turn details."
            ),
            reflect_mission=(
                "Answer using only memories in this participant's bank. "
                "Preserve uncertainty and distinguish facts from experiences."
            ),
        )
        self._known_banks.add(bank_id)

    def _set_memory_sync_state(
        self, memory_id: str, state: str, error: str | None
    ) -> None:
        # Keep a readable sync state plus the legacy boolean used by older databases.
        assert self._db is not None
        self._db.execute(
            """
            UPDATE memories
            SET hindsight_sync_state = ?, hindsight_synced = ?,
                hindsight_error = ?, updated_at_ms = ?
            WHERE memory_id = ?
            """,
            (state, 1 if state == "synced" else 0, error, self._now_ms(), memory_id),
        )
        self._db.commit()

    async def _forget_memory(self, request: dict[str, Any]) -> dict[str, Any]:
        # Scope deletion by participant so a guessed memory ID cannot cross user boundaries.
        participant_id = self._required_string(request, "participant_id")
        memory_id = self._required_string(request, "memory_id")
        assert self._db is not None
        row = self._db.execute(
            "SELECT hindsight_document_id FROM memories "
            "WHERE memory_id = ? AND participant_id = ?",
            (memory_id, participant_id),
        ).fetchone()
        if row is None:
            return {
                "action": "forget",
                "memory_id": memory_id,
                "status": "not_found",
                "reason": "no_memory_for_participant",
                "hindsight_sync_state": "not_applicable",
            }

        document_id = row["hindsight_document_id"]
        sync_state = "pending" if document_id else "not_applicable"
        tombstone_id = f"forget_{self._safe_id(participant_id + ':' + memory_id)}"
        now_ms = self._now_ms()
        self._db.execute("BEGIN IMMEDIATE")
        # Remove private content locally first; retain only the opaque remote document pointer.
        self._db.execute(
            "DELETE FROM memory_evidence WHERE memory_id = ?", (memory_id,)
        )
        self._db.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
        self._db.execute(
            "UPDATE memory_decisions SET status = 'forgotten', reason = 'user_forget' "
            "WHERE memory_id = ?",
            (memory_id,),
        )
        if document_id:
            # Keep only an opaque tombstone so remote deletion can be retried.
            self._db.execute(
                """
                INSERT INTO memory_tombstones (
                    tombstone_id, participant_id, document_id, sync_state, created_at_ms
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tombstone_id) DO UPDATE SET sync_state = excluded.sync_state
                """,
                (
                    tombstone_id,
                    participant_id,
                    document_id,
                    "pending" if self._hindsight is not None else "pending",
                    now_ms,
                ),
            )
        self._db.commit()

        if document_id and self._hindsight is not None:
            sync_state = await self._sync_tombstone(tombstone_id)
        elif document_id:
            sync_state = "pending"
        else:
            sync_state = "not_applicable"
        return {
            "action": "forget",
            "memory_id": memory_id,
            "status": "forgotten",
            "reason": "local_record_removed",
            "hindsight_sync_state": sync_state,
        }

    async def _sync_tombstone(self, tombstone_id: str) -> str:
        assert self._db is not None
        if self._hindsight is None:
            return "pending"
        tombstone = self._db.execute(
            "SELECT * FROM memory_tombstones WHERE tombstone_id = ?",
            (tombstone_id,),
        ).fetchone()
        if tombstone is None:
            return "missing"
        bank_id = self._bank_id(tombstone["participant_id"])
        try:
            await self._ensure_bank(bank_id)
            # Hindsight document deletion also removes facts derived from that source.
            response = await asyncio.to_thread(
                self._hindsight.documents.delete_document,
                bank_id,
                tombstone["document_id"],
                _request_timeout=5.0,
            )
            if not getattr(response, "success", True):
                raise RuntimeError("Hindsight delete returned success=false")
            self._db.execute(
                "UPDATE memory_tombstones SET sync_state = 'synced', last_error = NULL, "
                "synced_at_ms = ? WHERE tombstone_id = ?",
                (self._now_ms(), tombstone_id),
            )
            self._db.commit()
            return "synced"
        except Exception as error:
            # A missing Hindsight document already satisfies the forget request.
            if getattr(error, "status", None) == 404 or getattr(
                error, "status_code", None
            ) == 404:
                self._db.execute(
                    "UPDATE memory_tombstones SET sync_state = 'synced', "
                    "last_error = NULL, synced_at_ms = ? WHERE tombstone_id = ?",
                    (self._now_ms(), tombstone_id),
                )
                self._db.commit()
                return "synced"
            self._db.execute(
                "UPDATE memory_tombstones SET sync_state = 'pending', last_error = ? "
                "WHERE tombstone_id = ?",
                (str(error)[:500], tombstone_id),
            )
            self._db.commit()
            if self._ten_env is not None:
                self._ten_env.log(
                    LogLevel.WARN,
                    f"Hindsight forget pending for memory {tombstone_id}: {error}",
                )
            return "pending"

    async def _recall(self, request: dict[str, Any]) -> dict[str, Any]:
        # Participant scoping is required for every local and semantic lookup.
        query_id = self._required_string(request, "query_id")
        participant_id = self._required_string(request, "participant_id")
        query = self._required_string(request, "query")
        mode = request.get("mode", "recall")
        if mode not in ("recall", "reflect"):
            raise ValueError("mode must be 'recall' or 'reflect'")
        limit = request.get("limit", 10)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50")

        assert self._db is not None
        pattern = f"%{query.strip()}%"
        rows = self._db.execute(
            """
            SELECT memory_id, subject, predicate, value_json, content, category,
                   confidence, utility_score, source_event_id, observed_at_ms, status
            FROM memories
            WHERE participant_id = ? AND status IN ('active', 'conflicted')
              AND (content LIKE ? OR subject LIKE ? OR predicate LIKE ? OR value_json LIKE ?)
            ORDER BY utility_score DESC, confidence DESC, observed_at_ms DESC
            LIMIT ?
            """,
            (participant_id, pattern, pattern, pattern, pattern, limit),
        ).fetchall()
        relational_matches = [
            {
                "memory_id": row["memory_id"],
                "subject": row["subject"],
                "predicate": row["predicate"],
                "value": json.loads(row["value_json"]),
                "content": row["content"],
                "category": row["category"],
                "confidence": row["confidence"],
                "utility_score": row["utility_score"],
                "source_event_id": row["source_event_id"],
                "observed_at_ms": row["observed_at_ms"],
                "status": row["status"],
                "retrieval_source": "relational",
            }
            for row in rows
        ]

        hindsight_matches: list[dict[str, Any]] = []
        answer = ""
        hindsight_status = "disabled" if self._hindsight is None else "available"
        if (
            self._hindsight is not None
            and not self._has_pending_deletions(participant_id)
            and not self._has_pending_hindsight_sync(participant_id)
        ):
            # Combine lexical relational hits with semantic retrieval only when both indexes are current.
            try:
                bank_id = self._bank_id(participant_id)
                await self._ensure_bank(bank_id)
                if mode == "reflect":
                    reflection = await self._hindsight.areflect(
                        bank_id=bank_id,
                        query=query,
                        budget="low",
                        max_tokens=1024,
                        include_facts=True,
                    )
                    answer = getattr(reflection, "text", "") or ""
                else:
                    semantic_results = await self._hindsight.arecall(
                        bank_id=bank_id,
                        query=query,
                        max_tokens=2048,
                        budget="low",
                        include_source_facts=True,
                    )
                    known = {item["content"] for item in relational_matches}
                    for item in semantic_results.results:
                        text = getattr(item, "text", "")
                        if text and text not in known:
                            hindsight_matches.append(
                                {
                                    "content": text,
                                    "category": getattr(item, "type", "unknown"),
                                    "retrieval_source": "hindsight",
                                }
                            )
                            known.add(text)
            except Exception as error:
                hindsight_status = "unavailable"
                if self._ten_env is not None:
                    self._ten_env.log(
                        LogLevel.WARN, f"Hindsight query failed: {error}"
                    )
        elif self._hindsight is not None:
            # Do not expose stale Hindsight hits while a forget request is pending.
            if self._has_pending_deletions(participant_id):
                hindsight_status = "skipped_pending_deletion"
            else:
                hindsight_status = "skipped_pending_sync"

        if hindsight_matches:
            # Reserve slots for both retrieval paths; relational provenance remains the baseline.
            relational_slots = (limit + 1) // 2
            semantic_slots = limit - relational_slots
            matches = relational_matches[:relational_slots]
            matches.extend(hindsight_matches[:semantic_slots])
            matches.extend(
                relational_matches[
                    relational_slots : relational_slots + limit - len(matches)
                ]
            )
        else:
            matches = relational_matches[:limit]

        return {
            "query_id": query_id,
            "participant_id": participant_id,
            "mode": mode,
            "matches_json": json.dumps(
                matches, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ),
            "answer": answer,
            "hindsight_status": hindsight_status,
        }

    async def _retry_hindsight_sync(self) -> None:
        # Retry failed semantic writes and forget requests without blocking startup.
        while True:
            await asyncio.sleep(30)
            if self._db is None or self._hindsight is None:
                continue
            try:
                async with self._lock:
                    # Process small batches so retries do not monopolize new user requests.
                    tombstones = self._db.execute(
                        "SELECT tombstone_id FROM memory_tombstones "
                        "WHERE sync_state = 'pending' ORDER BY created_at_ms LIMIT 3"
                    ).fetchall()
                    for tombstone in tombstones:
                        await self._sync_tombstone(tombstone["tombstone_id"])

                    pending_memories = self._db.execute(
                        "SELECT memory_id FROM memories "
                        "WHERE hindsight_sync_state = 'pending' "
                        "AND status IN ('active', 'conflicted') "
                        "ORDER BY created_at_ms LIMIT 3"
                    ).fetchall()
                    for row in pending_memories:
                        await self._sync_memory(row["memory_id"])
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._ten_env is not None:
                    self._ten_env.log(
                        LogLevel.WARN, f"Hindsight retry loop failed: {error}"
                    )

    def _has_pending_deletions(self, participant_id: str) -> bool:
        assert self._db is not None
        row = self._db.execute(
            "SELECT 1 FROM memory_tombstones "
            "WHERE participant_id = ? AND sync_state = 'pending' LIMIT 1",
            (participant_id,),
        ).fetchone()
        return row is not None

    def _has_pending_hindsight_sync(self, participant_id: str) -> bool:
        assert self._db is not None
        row = self._db.execute(
            "SELECT 1 FROM memories WHERE participant_id = ? "
            "AND status IN ('active', 'conflicted') "
            "AND hindsight_sync_state = 'pending' LIMIT 1",
            (participant_id,),
        ).fetchone()
        return row is not None

    def _sync_state_for(self, memory_id: str) -> str:
        assert self._db is not None
        row = self._db.execute(
            "SELECT hindsight_sync_state FROM memories WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
        return row["hindsight_sync_state"] if row is not None else "missing"

    def _decision_result(self, candidate_id: str, row: sqlite3.Row) -> dict[str, Any]:
        memory_id = row["memory_id"] or ""
        return {
            "action": "retain",
            "candidate_id": candidate_id,
            "memory_id": memory_id,
            "status": row["status"],
            "reason": row["reason"],
            "hindsight_sync_state": self._sync_state_for(memory_id)
            if memory_id
            else "not_sent",
        }

    @staticmethod
    async def _send_json(
        ten_env: AsyncTenEnv, name: str, payload: dict[str, Any]
    ) -> None:
        output = Data.create(name)
        error = output.set_property_from_json(
            None,
            json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ),
        )
        if error is not None:
            ten_env.log(LogLevel.ERROR, f"Cannot create {name}: {error.error_message()}")
            return
        error = await ten_env.send_data(output)
        if error is not None:
            ten_env.log(LogLevel.ERROR, f"Cannot send {name}: {error.error_message()}")

    @staticmethod
    def _required_string(payload: dict[str, Any], field: str) -> str:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        return value.strip()

    @staticmethod
    def _score(payload: dict[str, Any], field: str, default: float) -> float:
        value = payload.get(field, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{field} must be a number between 0 and 1")
        if not 0 <= value <= 1:
            raise ValueError(f"{field} must be between 0 and 1")
        return float(value)

    @staticmethod
    def _timestamp(value: Any) -> int:
        if value is None:
            return time.time_ns() // 1_000_000
        if type(value) is not int or value < 0 or value > 2**63 - 1:
            raise ValueError("observed_at_ms must be a non-negative int64")
        return value

    @staticmethod
    async def _read_string_property(
        ten_env: AsyncTenEnv, name: str, default: str
    ) -> str:
        # TEN returns a value and an error for each graph property lookup.
        value, error = await ten_env.get_property_string(name)
        return value if error is None else default

    @staticmethod
    async def _read_float_property(
        ten_env: AsyncTenEnv, name: str, default: float
    ) -> float:
        value, error = await ten_env.get_property_float(name)
        if error is None and 0 <= value <= 1:
            return value
        return default

    @staticmethod
    def _normalize_key(value: str) -> str:
        return " ".join(value.casefold().split())

    @staticmethod
    def _bank_id(participant_id: str) -> str:
        # Hindsight sees a stable pseudonymous key, never the raw participant ID.
        return "user_" + hashlib.sha256(participant_id.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _hindsight_document_id(memory_id: str) -> str:
        return "memory_" + hashlib.sha256(memory_id.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _safe_id(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _now_ms() -> int:
        return time.time_ns() // 1_000_000

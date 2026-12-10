# This file is part of the avatar_3d_voice project.
import json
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


STATE_INPUT = "dialogue_state"
DECISION_OUTPUT = "dialogue_decision"
TARGET_ALIASES = {"avatar", "assistant", "agent", "the avatar", "the assistant"}
DECISION_CACHE_LIMIT = 4096


class DialoguePolicyExtension(AsyncExtension):
    """Choose whether the avatar should respond to a pending user interaction."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        # A decision is emitted once per interaction/action, even if state snapshots repeat.
        self._emitted_ids: set[str] = set()
        self._emitted_order: deque[str] = deque()

    async def on_init(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Dialogue Policy initialized")

    async def on_start(self, ten_env: AsyncTenEnv) -> None:
        # TEN graph restarts start a new in-memory decision-deduplication session.
        self._emitted_ids.clear()
        self._emitted_order.clear()
        ten_env.log(LogLevel.INFO, "Dialogue Policy started")

    async def on_stop(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.INFO, "Dialogue Policy stopped")

    async def on_deinit(self, ten_env: AsyncTenEnv) -> None:
        ten_env.log(LogLevel.DEBUG, "Dialogue Policy deinitialized")

    async def on_cmd(self, ten_env: AsyncTenEnv, cmd: Cmd) -> None:
        await ten_env.return_result(CmdResult.create(StatusCode.OK, cmd))

    async def on_data(self, ten_env: AsyncTenEnv, data: Data) -> None:
        # Consume complete state snapshots so the policy does not rebuild conversation state.
        if data.get_name() != STATE_INPUT:
            ten_env.log(LogLevel.WARN, f"Ignoring unexpected input '{data.get_name()}'")
            return

        raw_json, error = data.get_property_to_json(None)
        if error is not None:
            ten_env.log(LogLevel.ERROR, f"Cannot read dialogue_state: {error.error_message()}")
            return

        try:
            payload = json.loads(raw_json) if raw_json else {}
            if not isinstance(payload, dict):
                raise ValueError("dialogue_state must be a JSON object")
            state_json = payload.get("state_json", "{}")
            if not isinstance(state_json, str):
                raise ValueError("dialogue_state.state_json must be a string")
            state = json.loads(state_json)
            if not isinstance(state, dict):
                raise ValueError("dialogue_state.state_json must contain an object")
            decision = self._decide(state, payload)
            if decision is not None:
                await self._publish_decision(ten_env, decision)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            ten_env.log(LogLevel.ERROR, f"Invalid dialogue_state: {error}")

    def _decide(
        self, state: dict[str, Any], envelope: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Apply conservative rules to the newest interpreted question or request."""
        interaction_state = state.get("interaction_state", {})
        turn_state = state.get("turn_state", {})
        last_interpretation = state.get("last_interpretation")
        if not isinstance(interaction_state, dict) or not isinstance(turn_state, dict):
            return None
        if not isinstance(last_interpretation, dict):
            return None

        # Only act on a question/request that the Dialogue Manager still tracks as pending.
        source_event_id = last_interpretation.get("source_event_id")
        pending = interaction_state.get("pending_interactions", [])
        if not isinstance(source_event_id, str) or not isinstance(pending, list):
            return None
        interaction = next(
            (
                item
                for item in reversed(pending)
                if isinstance(item, dict)
                and item.get("interaction_id") == source_event_id
                and item.get("status", "pending") == "pending"
            ),
            None,
        )
        if interaction is None:
            return None

        interaction_id = interaction["interaction_id"]
        participant_id = interaction.get("participant_id") or ""
        speech_type = interaction.get("type")

        # Do not infer direct address from mere presence or an unrelated sensor event.
        addressee = last_interpretation.get("addressee")
        is_directed_to_avatar = (
            isinstance(addressee, str) and addressee.strip().lower() in TARGET_ALIASES
        )
        ambiguities = last_interpretation.get("ambiguities", [])
        has_ambiguity = isinstance(ambiguities, list) and bool(ambiguities)

        # Turn availability is an explicit gate: unknown is treated as not ready.
        if turn_state.get("turn_available") is not True:
            action = "wait"
            reason = (
                "turn_unavailable"
                if turn_state.get("turn_available") is False
                else "turn_availability_unknown"
            )
        elif not is_directed_to_avatar:
            action = "listen"
            reason = "not_explicitly_addressed_to_avatar"
        elif has_ambiguity:
            action = "ask_clarification"
            reason = "direct_request_contains_ambiguity"
        elif speech_type == "question":
            action = "answer_question"
            reason = "direct_question_and_turn_available"
        elif speech_type == "request":
            action = "handle_request"
            reason = "direct_request_and_turn_available"
        else:
            return None

        # A deterministic ID makes downstream retries and logs easy to correlate.
        decision_id = f"{interaction_id}:{action}:{reason}"
        return {
            "decision_id": decision_id,
            "state_revision": self._integer(envelope.get("revision"), 0),
            "action": action,
            "should_speak": action in {"ask_clarification", "answer_question", "handle_request"},
            "reason": reason,
            "interaction_id": interaction_id,
            "participant_id": participant_id if isinstance(participant_id, str) else "",
            "source_event_id": source_event_id,
            "transcript": interaction.get("text", ""),
            "intent_json": self._dump(last_interpretation.get("intent", {})),
        }

    async def _publish_decision(
        self, ten_env: AsyncTenEnv, decision: dict[str, Any]
    ) -> None:
        decision_id = decision["decision_id"]
        if decision_id in self._emitted_ids:
            return

        # Flat fields are convenient to inspect in TEN; the JSON copy leaves room for extension.
        output = Data.create(DECISION_OUTPUT)
        error = output.set_property_from_json(None, self._dump(decision))
        if error is not None:
            ten_env.log(LogLevel.ERROR, f"Cannot create dialogue_decision: {error.error_message()}")
            return
        error = await ten_env.send_data(output)
        if error is not None:
            ten_env.log(LogLevel.ERROR, f"Cannot send dialogue_decision: {error.error_message()}")
            return

        self._emitted_ids.add(decision_id)
        self._emitted_order.append(decision_id)
        while len(self._emitted_order) > DECISION_CACHE_LIMIT:
            self._emitted_ids.discard(self._emitted_order.popleft())
        print(
            f"[dialogue_policy] action={decision['action']} "
            f"interaction_id={decision['interaction_id']} reason={decision['reason']}",
            flush=True,
        )

    @staticmethod
    def _integer(value: Any, fallback: int) -> int:
        # TEN revisions are integers; malformed or omitted values remain observable as zero.
        return value if type(value) is int and value >= 0 else fallback

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, allow_nan=False, separators=(",", ":"))

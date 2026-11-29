"""Dora runner for the unified multi-effector Action/Query Tool endpoint."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable, Iterable
from typing import Any

import pyarrow as pa
from forge_msgs import (
    GripperCommandFeedback,
    GripperCommandGoal,
    GripperCommandResult,
    JointState,
    ToolMessage,
)
from forge_tool import ToolEndpointHandler, ToolEnvelope
from forge_tool.dora import (
    DoraToolEndpointBinding,
    tool_envelope_to_message,
    tool_message_to_envelope,
)

from .config import EffectorPolicyConfig
from .endpoint import (
    DESCRIBE_OPERATION,
    SET_JOINTS_OPERATION,
    SET_OPENING_OPERATION,
    SET_POSTURE_OPERATION,
    EffectorActionEndpoint,
    EffectorDescribeQuery,
    MeasuredOpeningCache,
    ReservedDexterousOperation,
    build_descriptor,
)
from .endpoint_lease import EndpointLease

logger = logging.getLogger(__name__)

JOINT_STATE_INPUT = "joint_state"
TOOL_INPUT = "tool_in"
TOOL_OUTPUT = "tool_out"
TICK_INPUT = "tick"
FEEDBACK_CHANNEL = "gripper_feedback"
RESULT_CHANNEL = "gripper_result"
GOAL_CHANNEL = "gripper_goal"
CANCEL_CHANNEL = "gripper_cancel"


def _parameters(event: dict[str, Any]) -> dict[str, Any]:
    metadata = event.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    parameters = metadata.get("parameters")
    return parameters if isinstance(parameters, dict) else metadata


class EffectorActionPolicyRunner:
    """Route Dora inputs to the ``effector.controller`` endpoint and back out again.

    Every effector owns its own Dora goal/cancel/feedback/result ports. A configuration
    with ``route_key: right`` therefore writes ``gripper_goal/right`` while an empty
    ``route_key`` keeps the un-suffixed 2.0.0 port names for single-effector deployments.
    """

    def __init__(
        self,
        node: Any,
        config: EffectorPolicyConfig,
        *,
        endpoint: EffectorActionEndpoint | None = None,
        endpoint_instance_id: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.node = node
        self.config = config
        self.endpoint_instance_id = endpoint_instance_id or str(uuid.uuid4())
        self.clock = clock
        self._async = asyncio.Runner()
        self._closed = False
        self.measured = MeasuredOpeningCache()
        self.descriptor = build_descriptor(config)
        self.endpoint = endpoint or EffectorActionEndpoint(
            config, self._send_goal, self._send_cancel
        )
        self.describe = EffectorDescribeQuery(
            config, self.measured, is_active=self.endpoint.is_active
        )
        operations: dict[str, Any] = {
            DESCRIBE_OPERATION: self.describe,
        }
        if config.parallel_jaw_effectors:
            operations[SET_OPENING_OPERATION] = self.endpoint
        if config.has_dexterous_hand:
            for name in (SET_POSTURE_OPERATION, SET_JOINTS_OPERATION):
                operations[name] = ReservedDexterousOperation(name, config)
        self.handler = ToolEndpointHandler(
            self.descriptor,
            endpoint_instance_id=self.endpoint_instance_id,
            operations=operations,
        )
        self.binding = DoraToolEndpointBinding(self.handler, event_sink=self._send_batch)
        self.lease = EndpointLease(self.descriptor, self.endpoint_instance_id)
        self._goal_ports = {
            spec.effector_id: spec.port(GOAL_CHANNEL)
            for spec in config.effectors.values()
        }
        self._cancel_ports = {
            spec.effector_id: spec.port(CANCEL_CHANNEL)
            for spec in config.effectors.values()
        }
        self._feedback_ports = {
            spec.port(FEEDBACK_CHANNEL): spec.effector_id
            for spec in config.effectors.values()
        }
        self._result_ports = {
            spec.port(RESULT_CHANNEL): spec.effector_id
            for spec in config.effectors.values()
        }

    async def _send_batch(self, batch: pa.RecordBatch) -> None:
        self.node.send_output(TOOL_OUTPUT, batch)

    def _send_envelope(self, envelope: ToolEnvelope) -> None:
        self.node.send_output(TOOL_OUTPUT, tool_envelope_to_message(envelope).to_arrow())

    def _send_goal(
        self, effector_id: str, goal_id: str, goal: GripperCommandGoal
    ) -> None:
        self.node.send_output(
            self._goal_ports[effector_id],
            goal.to_arrow(),
            metadata={"goal_id": goal_id},
        )

    def _send_cancel(self, effector_id: str, goal_id: str) -> None:
        self.node.send_output(
            self._cancel_ports[effector_id],
            pa.array([True], type=pa.bool_()),
            metadata={"goal_id": goal_id},
        )

    def _drive_lease(self) -> None:
        request = self.lease.poll(self.clock())
        if request is not None:
            self._send_envelope(request)

    def _handle_tool(self, value: object) -> None:
        message = ToolMessage.from_arrow(value)
        envelope = tool_message_to_envelope(message)
        if envelope.message_type == "endpoint.registry.response":
            self.lease.acknowledge(envelope, self.clock())
            return
        for batch in self._async.run(self.binding.dispatch_input(value)):
            self.node.send_output(TOOL_OUTPUT, batch)

    def _handle_feedback(self, effector_id: str, event: dict[str, Any]) -> None:
        raw_goal_id = _parameters(event).get("goal_id")
        goal_id = str(raw_goal_id) if raw_goal_id is not None else ""
        if not goal_id:
            logger.warning("ignored %s feedback without goal_id", effector_id)
            return
        owner = self.endpoint.effector_for_goal(goal_id)
        if owner is not None and owner != effector_id:
            logger.warning(
                "ignored feedback for effector %r received on the %r route",
                owner,
                effector_id,
            )
            return
        feedback = GripperCommandFeedback.from_arrow(event["value"])
        self._async.run(self.endpoint.handle_feedback(goal_id, feedback))

    def _handle_result(self, effector_id: str, event: dict[str, Any]) -> None:
        parameters = _parameters(event)
        raw_goal_id = parameters.get("goal_id")
        goal_id = str(raw_goal_id) if raw_goal_id is not None else ""
        if not goal_id:
            logger.warning("ignored %s result without goal_id", effector_id)
            return
        owner = self.endpoint.effector_for_goal(goal_id)
        if owner is not None and owner != effector_id:
            logger.warning(
                "ignored result for effector %r received on the %r route",
                owner,
                effector_id,
            )
            return
        raw_status = parameters.get("goal_status")
        goal_status = str(raw_status) if raw_status is not None else ""
        result = GripperCommandResult.from_arrow(event["value"])
        self._async.run(self.endpoint.handle_result(goal_id, result, goal_status))

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        outcome = self.endpoint.begin_shutdown()
        if outcome.ambiguous:
            logger.warning(
                "effector endpoint shutdown is ambiguous for goals=%s: "
                "cancellation admission is not terminal confirmation",
                list(outcome.active_goal_ids),
            )
        unregister = self.lease.stop()
        if unregister is not None:
            with contextlib.suppress(Exception):
                self._send_envelope(unregister)
        self._async.close()

    def run(self, events: Iterable[dict[str, Any]]) -> int:
        try:
            self._drive_lease()
            for event in events:
                result = self.process_event(event)
                if result is not None:
                    return result
            return 0
        finally:
            self._shutdown()

    def process_event(self, event: dict[str, Any]) -> int | None:
        event_type = event.get("type")
        if event_type == "STOP":
            self._shutdown()
            return 0
        if event_type == "ERROR":
            logger.error("Dora node error: %s", event.get("error", "unknown"))
            self._shutdown()
            return 1
        if event_type != "INPUT":
            return None

        self._drive_lease()
        input_id = event.get("id")
        try:
            if input_id == TOOL_INPUT:
                self._handle_tool(event["value"])
            elif input_id == JOINT_STATE_INPUT:
                self.measured.update(JointState.from_arrow(event["value"]))
            elif input_id == TICK_INPUT:
                pass
            elif isinstance(input_id, str) and input_id in self._feedback_ports:
                self._handle_feedback(self._feedback_ports[input_id], event)
            elif isinstance(input_id, str) and input_id in self._result_ports:
                self._handle_result(self._result_ports[input_id], event)
            elif isinstance(input_id, str) and input_id.split("/", 1)[0] in (
                FEEDBACK_CHANNEL,
                RESULT_CHANNEL,
            ):
                logger.warning("ignored undeclared effector route %r", input_id)
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("ignored invalid effector policy input: %s", exc)
        self._drive_lease()
        return None


def run_effector_action_policy(config: EffectorPolicyConfig) -> int:
    from dora import Node

    node = Node()
    return EffectorActionPolicyRunner(node, config).run(node)


__all__ = ["EffectorActionPolicyRunner", "run_effector_action_policy"]

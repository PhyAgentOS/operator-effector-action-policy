from __future__ import annotations

import importlib.util
import sys
import types
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from forge_msgs import (
    GripperCommandFeedback,
    GripperCommandGoal,
    GripperCommandResult,
    JointState,
    ToolMessage,
)
from forge_tool import (
    ToolAccepted,
    ToolContext,
    ToolError,
    ToolExecutionKey,
    ToolRequest,
    ToolResult,
    control_response_from_payload,
    invoke_response_from_payload,
    make_control_request_envelope,
    make_invoke_request_envelope,
    make_result_request_envelope,
    result_response_from_payload,
)
from forge_tool.dora import tool_envelope_to_message, tool_message_to_envelope

from effector_action_policy_node.config import EffectorPolicyConfig
from effector_action_policy_node.runner import EffectorActionPolicyRunner


class Node:
    def __init__(self) -> None:
        self.sent: list[tuple[str, object, dict[str, Any]]] = []

    def send_output(self, output_id: str, value: object, **kwargs: Any) -> None:
        self.sent.append((output_id, value, kwargs))


def envelope(value: object) -> Any:
    return tool_message_to_envelope(ToolMessage.from_arrow(value))


def envelopes(node: Node) -> list[Any]:
    return [envelope(value) for output_id, value, _ in node.sent if output_id == "tool_out"]


def events(node: Node) -> list[Any]:
    return [item for item in envelopes(node) if item.message_type == "tool.event"]


def response_for(node: Node, request_id: str) -> ToolAccepted | ToolResult | ToolError:
    for item in envelopes(node):
        if item.message_type == "tool.invoke.response" and item.request_id == request_id:
            return invoke_response_from_payload(item.payload)
    raise AssertionError(f"no invoke response for {request_id!r}")


def context_for(
    runner: EffectorActionPolicyRunner, operation: str, invocation_id: str
) -> ToolContext:
    return ToolContext(
        execution_key=ToolExecutionKey(invocation_id, "attempt"),
        tool_id=f"effector.{operation}",
        implementation_id="effector",
        endpoint_id=runner.descriptor.endpoint_id,
        operation=operation,
    )


def dispatch(runner: EffectorActionPolicyRunner, request: Any) -> None:
    runner.process_event(
        {
            "type": "INPUT",
            "id": "tool_in",
            "value": tool_envelope_to_message(request).to_arrow(),
        }
    )


def invoke(
    runner: EffectorActionPolicyRunner,
    operation: str,
    arguments: Mapping[str, Any],
    *,
    invocation_id: str,
) -> None:
    request = make_invoke_request_envelope(
        ToolRequest(dict(arguments)),
        context_for(runner, operation, invocation_id),
        request_id=f"invoke-{invocation_id}",
        endpoint_instance_id=runner.endpoint_instance_id,
    )
    dispatch(runner, request)


def envelope_for(node: Node, request_id: str, message_type: str) -> Any:
    for item in envelopes(node):
        if item.message_type == message_type and item.request_id == request_id:
            return item
    raise AssertionError(f"no {message_type} for {request_id!r}")


def goal_output(node: Node, port: str) -> tuple[GripperCommandGoal, str]:
    call = next(item for item in node.sent if item[0] == port)
    return GripperCommandGoal.from_arrow(call[1]), call[2]["metadata"]["goal_id"]


def send_feedback(
    runner: EffectorActionPolicyRunner, port: str, goal_id: str, position: float
) -> None:
    feedback = GripperCommandFeedback(
        elapsed_ns=10,
        position=position,
        velocity=None,
        effort=None,
        stalled=False,
        reached_goal=False,
    )
    runner.process_event(
        {
            "type": "INPUT",
            "id": port,
            "value": feedback.to_arrow(),
            "metadata": {"parameters": {"goal_id": goal_id}},
        }
    )


def send_result(
    runner: EffectorActionPolicyRunner,
    port: str,
    goal_id: str,
    *,
    position: float,
    goal_status: str = "succeeded",
) -> None:
    result = GripperCommandResult(
        error_code="SUCCESS",
        message="done",
        elapsed_ns=20,
        position=position,
        velocity=0.0,
        effort=1.0,
        stalled=False,
        reached_goal=True,
    )
    runner.process_event(
        {
            "type": "INPUT",
            "id": port,
            "value": result.to_arrow(),
            # The controller emits flat action metadata; feedback above uses the nested
            # ``parameters`` shape so both accepted layouts stay covered.
            "metadata": {"goal_id": goal_id, "goal_status": goal_status},
        }
    )


def make_runner(
    config: EffectorPolicyConfig, node: Node | None = None
) -> tuple[EffectorActionPolicyRunner, Node]:
    target = node or Node()
    return (
        EffectorActionPolicyRunner(
            target,
            config,
            endpoint_instance_id="instance-1",
            clock=lambda: 10.0,
        ),
        target,
    )


def test_runner_registers_the_lease_and_routes_right_goal(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)

    runner.process_event({"type": "INPUT", "id": "tick", "value": None})
    assert node.sent[0][0] == "tool_out"
    assert envelope(node.sent[0][1]).message_type == "endpoint.register"

    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.05},
        invocation_id="right",
    )
    goal, goal_id = goal_output(node, "gripper_goal/right")
    assert goal.position == 0.05
    assert goal.max_velocity is None and goal.max_effort is None
    accepted = response_for(node, "invoke-right")
    assert isinstance(accepted, ToolAccepted)
    assert accepted.details == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "idempotent": False,
    }
    assert [call[0] for call in node.sent if call[0].startswith("gripper_")] == [
        "gripper_goal/right"
    ]

    send_feedback(runner, "gripper_feedback/right", goal_id, 0.03)
    progress = events(node)
    assert [item.payload["type"] for item in progress] == ["progress"]
    assert progress[0].payload["data"] == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "elapsed_ns": 10,
        "position": 0.03,
        "velocity": None,
        "effort": None,
        "stalled": False,
        "reached_goal": False,
    }

    send_result(runner, "gripper_result/right", goal_id, position=0.05)
    assert [item.payload["type"] for item in events(node)] == [
        "progress",
        "executor_completed",
    ]


def test_runner_runs_both_effectors_concurrently(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)

    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    invoke(
        runner,
        "set_opening",
        {"effector_id": "left_gripper", "opening_m": 0.06},
        invocation_id="left",
    )

    right_goal, right_goal_id = goal_output(node, "gripper_goal/right")
    left_goal, left_goal_id = goal_output(node, "gripper_goal/left")
    assert (right_goal.position, left_goal.position) == (0.04, 0.06)
    assert right_goal_id != left_goal_id
    assert isinstance(response_for(node, "invoke-right"), ToolAccepted)
    assert isinstance(response_for(node, "invoke-left"), ToolAccepted)

    send_result(runner, "gripper_result/right", right_goal_id, position=0.04)
    send_result(runner, "gripper_result/left", left_goal_id, position=0.06)

    completed = [
        item.payload["data"]["effector_id"]
        for item in events(node)
        if item.payload["type"] == "executor_completed"
    ]
    assert completed == ["right_gripper", "left_gripper"]
    assert runner.endpoint.active_effector_ids == ()


def test_runner_rejects_a_second_goal_for_the_same_effector(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)

    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="one",
    )
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.02},
        invocation_id="two",
    )

    busy = response_for(node, "invoke-two")
    assert isinstance(busy, ToolError)
    assert busy.code == "RESOURCE_BUSY"
    assert busy.retryable is True
    goal_calls = [call for call in node.sent if call[0].startswith("gripper_goal")]
    assert len(goal_calls) == 1


def test_runner_feeds_describe_from_joint_state(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)

    runner.process_event(
        {
            "type": "INPUT",
            "id": "joint_state",
            "value": JointState(
                name=["right_gripper", "left_gripper"],
                position=[0.032, 0.041],
            ).to_arrow(),
        }
    )
    invoke(runner, "describe", {}, invocation_id="describe")

    described = response_for(node, "invoke-describe")
    assert isinstance(described, ToolResult)
    assert described.status == "succeeded"
    effectors = described.outputs["effectors"]
    assert effectors["right_gripper"]["measured_opening_m"] == 0.032
    assert effectors["left_gripper"]["measured_opening_m"] == 0.041
    assert effectors["right_gripper"]["max_opening_m"] == 0.105


def test_runner_drops_cross_effector_feedback(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    _, goal_id = goal_output(node, "gripper_goal/right")
    assert events(node) == []

    send_feedback(runner, "gripper_feedback/left", goal_id, 0.03)
    assert events(node) == []

    send_feedback(runner, "gripper_feedback/right", goal_id, 0.03)
    assert [item.payload["type"] for item in events(node)] == ["progress"]


def test_runner_ignores_undeclared_and_invalid_inputs(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, _ = make_runner(piper_dual_config)

    assert (
        runner.process_event(
            {"type": "INPUT", "id": "gripper_feedback/ghost", "value": None}
        )
        is None
    )
    assert (
        runner.process_event(
            {
                "type": "INPUT",
                "id": "joint_state",
                "value": pa.RecordBatch.from_pydict({"wrong": pa.array([1])}),
            }
        )
        is None
    )
    assert runner.process_event({"type": "UNKNOWN"}) is None


def test_runner_stop_cancels_every_active_goal_before_unregister(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    invoke(
        runner,
        "set_opening",
        {"effector_id": "left_gripper", "opening_m": 0.05},
        invocation_id="left",
    )

    assert runner.process_event({"type": "STOP"}) == 0

    output_ids = [call[0] for call in node.sent]
    assert "gripper_cancel/right" in output_ids
    assert "gripper_cancel/left" in output_ids
    assert envelope(node.sent[-1][1]).message_type == "endpoint.unregister"
    assert (
        max(output_ids.index("gripper_cancel/right"), output_ids.index("gripper_cancel/left"))
        < len(output_ids) - 1
    )


def test_runner_routes_gateway_cancel_and_result_lookup(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    _, goal_id = goal_output(node, "gripper_goal/right")

    dispatch(
        runner,
        make_control_request_envelope(
            "cancel",
            context_for(runner, "set_opening", "right"),
            request_id="control-right",
            endpoint_instance_id=runner.endpoint_instance_id,
            reason="operator",
        ),
    )
    cancel_call = next(call for call in node.sent if call[0] == "gripper_cancel/right")
    assert cancel_call[2]["metadata"] == {"goal_id": goal_id}
    control = control_response_from_payload(
        envelope_for(node, "control-right", "tool.control.response").payload
    )
    assert control.command == "cancel"
    assert control.status == "accepted"

    send_result(
        runner, "gripper_result/right", goal_id, position=0.01, goal_status="canceled"
    )

    dispatch(
        runner,
        make_result_request_envelope(
            context_for(runner, "set_opening", "right"),
            request_id="result-right",
            endpoint_instance_id=runner.endpoint_instance_id,
        ),
    )
    lookup = result_response_from_payload(
        envelope_for(node, "result-right", "tool.result.response").payload
    )
    assert lookup.status == "available"
    assert lookup.result is not None
    assert lookup.result.status == "cancelled"
    assert lookup.result.outputs["effector_id"] == "right_gripper"
    assert runner.endpoint.active_effector_ids == ()


def test_runner_error_stops_the_node(piper_dual_config: EffectorPolicyConfig) -> None:
    runner, node = make_runner(piper_dual_config)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    _, goal_id = goal_output(node, "gripper_goal/right")

    assert runner.process_event({"type": "ERROR", "error": "boom"}) == 1

    cancel_calls = [call for call in node.sent if call[0] == "gripper_cancel/right"]
    assert len(cancel_calls) == 1
    assert cancel_calls[0][2]["metadata"] == {"goal_id": goal_id}
    assert envelope(node.sent[-1][1]).message_type == "endpoint.unregister"
    with pytest.raises(RuntimeError, match="Runner is closed"):
        runner._async.get_loop()


def test_runner_eof_runs_shutdown_and_closes_async(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)
    request = make_invoke_request_envelope(
        ToolRequest({"effector_id": "right_gripper", "opening_m": 0.04}),
        context_for(runner, "set_opening", "eof-right"),
        request_id="invoke-eof-right",
        endpoint_instance_id=runner.endpoint_instance_id,
    )

    exit_code = runner.run(
        [
            {
                "type": "INPUT",
                "id": "tool_in",
                "value": tool_envelope_to_message(request).to_arrow(),
            }
        ]
    )

    assert exit_code == 0
    _, goal_id = goal_output(node, "gripper_goal/right")
    cancel_calls = [call for call in node.sent if call[0] == "gripper_cancel/right"]
    assert len(cancel_calls) == 1
    assert cancel_calls[0][2]["metadata"] == {"goal_id": goal_id}
    assert envelope(node.sent[-1][1]).message_type == "endpoint.unregister"
    with pytest.raises(RuntimeError, match="Runner is closed"):
        runner._async.get_loop()


def test_runner_shutdown_suppresses_unregister_error_and_closes_async(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    class FailingUnregisterNode(Node):
        def send_output(self, output_id: str, value: object, **kwargs: Any) -> None:
            if output_id == "tool_out" and envelope(value).message_type == "endpoint.unregister":
                raise OSError("dora output closed during unregister")
            super().send_output(output_id, value, **kwargs)

    node = FailingUnregisterNode()
    runner, _ = make_runner(piper_dual_config, node=node)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )

    assert runner.process_event({"type": "STOP"}) == 0
    assert any(call[0] == "gripper_cancel/right" for call in node.sent)
    with pytest.raises(RuntimeError, match="Runner is closed"):
        runner._async.get_loop()


def test_runner_handles_none_goal_id_and_goal_status_metadata(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(piper_dual_config)
    invoke(
        runner,
        "set_opening",
        {"effector_id": "right_gripper", "opening_m": 0.04},
        invocation_id="right",
    )
    _, goal_id = goal_output(node, "gripper_goal/right")

    feedback = GripperCommandFeedback(
        elapsed_ns=10,
        position=0.02,
        velocity=None,
        effort=None,
        stalled=False,
        reached_goal=False,
    )
    runner.process_event(
        {
            "type": "INPUT",
            "id": "gripper_feedback/right",
            "value": feedback.to_arrow(),
            "metadata": {"parameters": {"goal_id": None}},
        }
    )
    result = GripperCommandResult(
        error_code="SUCCESS",
        message="done",
        elapsed_ns=20,
        position=0.04,
        velocity=0.0,
        effort=1.0,
        stalled=False,
        reached_goal=True,
    )
    runner.process_event(
        {
            "type": "INPUT",
            "id": "gripper_result/right",
            "value": result.to_arrow(),
            "metadata": {"goal_id": None, "goal_status": "succeeded"},
        }
    )
    assert events(node) == []
    assert runner.endpoint.is_active("right_gripper") is True

    runner.process_event(
        {
            "type": "INPUT",
            "id": "gripper_result/right",
            "value": result.to_arrow(),
            "metadata": {"goal_id": goal_id, "goal_status": None},
        }
    )
    assert runner.endpoint.is_active("right_gripper") is False
    dispatch(
        runner,
        make_result_request_envelope(
            context_for(runner, "set_opening", "right"),
            request_id="result-none-status",
            endpoint_instance_id=runner.endpoint_instance_id,
        ),
    )
    lookup = result_response_from_payload(
        envelope_for(node, "result-none-status", "tool.result.response").payload
    )
    assert lookup.status == "available"
    assert lookup.result is not None
    assert lookup.result.outputs["terminal_status"] == ""
    assert lookup.result.status == "failed"


def test_inline_endpoint_lease_fallback_when_manager_absent(
    monkeypatch: pytest.MonkeyPatch,
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    import forge_tool as real_forge_tool

    from effector_action_policy_node.endpoint import build_descriptor

    shim = types.ModuleType("forge_tool")
    for attr in (
        "ToolEndpointDescriptor",
        "ToolEnvelope",
        "make_registration_envelope",
        "make_unregister_envelope",
    ):
        setattr(shim, attr, getattr(real_forge_tool, attr))
    monkeypatch.setitem(sys.modules, "forge_tool", shim)

    module_path = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "effector_action_policy_node"
        / "endpoint_lease.py"
    )
    spec = importlib.util.spec_from_file_location(
        "_fallback_endpoint_lease_test", module_path
    )
    assert spec is not None and spec.loader is not None
    fallback_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fallback_mod)

    FallbackLease = fallback_mod.EndpointLeaseManager
    assert FallbackLease.__module__ == "_fallback_endpoint_lease_test"

    descriptor = build_descriptor(piper_dual_config)
    ready = {"ok": False}
    lease = FallbackLease(
        descriptor,
        "fallback-instance",
        readiness_probes=[lambda: ready["ok"]],
        response_timeout_s=1.0,
    )
    assert lease.poll(0.0) is None
    assert lease.is_ready is False

    ready["ok"] = True
    reg = lease.poll(1.0)
    assert reg is not None
    assert reg.message_type == "endpoint.register"
    assert lease.is_ready is True
    assert lease.poll(1.5) is None

    accepted = real_forge_tool.ToolEnvelope(
        protocol=reg.protocol,
        message_type="endpoint.registry.response",
        request_id=reg.request_id,
        endpoint_id=reg.endpoint_id,
        endpoint_instance_id=reg.endpoint_instance_id,
        payload={"status": "accepted", "lease_ttl_ms": 3000},
    )
    assert lease.acknowledge(accepted, 1.5) is True
    assert lease.is_registered is True
    assert lease.poll(2.0) is None

    # Lease expiration must clear is_registered immediately even while probes are unready.
    ready["ok"] = False
    assert lease.poll(5.0) is None
    assert lease.is_ready is False
    assert lease.is_registered is False

    # Missing/invalid lease_ttl_ms on an accepted ack must back off rather than busy-loop.
    ready["ok"] = True
    retry_reg = lease.poll(5.0)
    assert retry_reg is not None
    bad_ack = real_forge_tool.ToolEnvelope(
        protocol=retry_reg.protocol,
        message_type="endpoint.registry.response",
        request_id=retry_reg.request_id,
        endpoint_id=retry_reg.endpoint_id,
        endpoint_instance_id=retry_reg.endpoint_instance_id,
        payload={"status": "accepted", "lease_ttl_ms": 0},
    )
    assert lease.acknowledge(bad_ack, 5.1) is False
    assert lease.is_registered is False
    assert lease.poll(5.2) is None
    renew = lease.poll(5.35)
    assert renew is not None
    assert renew.message_type == "endpoint.register"

    unregister = lease.stop()
    assert unregister is not None
    assert unregister.message_type == "endpoint.unregister"
    assert lease.is_registered is False
    assert lease.stop() is None
    assert lease.poll(10.0) is None


def test_runner_keeps_legacy_unsuffixed_ports(
    single_effector_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(single_effector_config)

    invoke(runner, "set_opening", {"opening_m": 0.04}, invocation_id="legacy")
    goal, goal_id = goal_output(node, "gripper_goal")
    assert goal.position == 0.04
    accepted = response_for(node, "invoke-legacy")
    assert isinstance(accepted, ToolAccepted)
    assert accepted.details["effector_id"] == "gripper"

    send_feedback(runner, "gripper_feedback", goal_id, 0.02)
    send_result(runner, "gripper_result", goal_id, position=0.04)

    assert [item.payload["type"] for item in events(node)] == [
        "progress",
        "executor_completed",
    ]
    assert [call[0] for call in node.sent if call[0].startswith("gripper_")] == [
        "gripper_goal"
    ]
    assert not any("/" in call[0] for call in node.sent)


def test_runner_declares_and_rejects_reserved_hand_operations(
    dexterous_config: EffectorPolicyConfig,
) -> None:
    runner, node = make_runner(dexterous_config)

    assert [operation.name for operation in runner.descriptor.operations] == [
        "describe",
        "set_opening",
        "set_posture",
        "set_joints",
    ]

    invoke(
        runner,
        "set_posture",
        {"effector_id": "right_hand", "posture_name": "pinch", "force_scale": 1.0},
        invocation_id="posture",
    )
    posture = response_for(node, "invoke-posture")
    assert isinstance(posture, ToolError)
    assert posture.code == "EFFECTOR_UNSUPPORTED_OPERATION"
    assert posture.details == {"operation": "set_posture"}

    invoke(
        runner,
        "set_joints",
        {"effector_id": "right_hand", "positions": [0.0, 0.5]},
        invocation_id="joints",
    )
    joints = response_for(node, "invoke-joints")
    assert isinstance(joints, ToolError)
    assert joints.code == "EFFECTOR_UNSUPPORTED_OPERATION"

    invoke(
        runner,
        "set_posture",
        {"effector_id": "piper_gripper", "posture_name": "pinch"},
        invocation_id="wrong-kind",
    )
    wrong_kind = response_for(node, "invoke-wrong-kind")
    assert isinstance(wrong_kind, ToolError)
    assert wrong_kind.code == "EFFECTOR_UNSUPPORTED_OPERATION"
    assert wrong_kind.details == {"effector_id": "piper_gripper", "kind": "parallel_jaw"}


def test_pure_dexterous_hand_inventory_omits_set_opening() -> None:
    from effector_action_policy_node.config import config_from_mapping

    hand_only = config_from_mapping(
        {
            "effectors": {
                "right_hand": {
                    "kind": "dexterous_hand",
                    "route_key": "hand",
                }
            }
        }
    )
    runner, node = make_runner(hand_only)

    assert [operation.name for operation in runner.descriptor.operations] == [
        "describe",
        "set_posture",
        "set_joints",
    ]
    invoke(runner, "describe", {}, invocation_id="hand-desc")
    described = response_for(node, "invoke-hand-desc")
    assert isinstance(described, ToolResult)
    assert described.status == "succeeded"
    assert described.outputs["effectors"]["right_hand"]["supported_operations"] == [
        "describe",
        "set_posture",
        "set_joints",
    ]

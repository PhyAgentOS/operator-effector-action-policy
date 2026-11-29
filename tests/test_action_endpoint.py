from __future__ import annotations

import asyncio
from typing import Any

import pytest
from forge_msgs import (
    GripperCommandFeedback,
    GripperCommandGoal,
    GripperCommandResult,
)
from forge_tool import (
    ToolContext,
    ToolEndpointError,
    ToolEndpointHandler,
    ToolError,
    ToolExecutionKey,
    ToolRequest,
    ToolResult,
    invoke_response_from_payload,
    make_invoke_request_envelope,
)

from effector_action_policy_node.config import EffectorPolicyConfig
from effector_action_policy_node.endpoint import (
    SET_OPENING_OPERATION,
    EffectorActionEndpoint,
    EffectorDescribeQuery,
    build_descriptor,
    goal_id_for_key,
)


class Events:
    def __init__(self) -> None:
        self.items: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.items.append(event)


def context(
    key: ToolExecutionKey,
    *,
    deadline_ms: int | None = None,
    operation: str = SET_OPENING_OPERATION,
) -> ToolContext:
    return ToolContext(
        execution_key=key,
        tool_id="effector.set_opening",
        implementation_id="effector",
        endpoint_id="effector.controller",
        operation=operation,
        deadline_ms=deadline_ms,
    )


def result(
    *,
    position: float | None = 0.04,
    effort: float | None = 2.0,
    stalled: bool = False,
    reached_goal: bool = True,
    code: str = "SUCCESS",
    message: str = "done",
    velocity: float | None = 0.0,
) -> GripperCommandResult:
    return GripperCommandResult(
        error_code=code,  # type: ignore[arg-type]
        message=message,
        elapsed_ns=123,
        position=position,
        velocity=velocity,
        effort=effort,
        stalled=stalled,
        reached_goal=reached_goal,
    )


class Harness:
    """Collect goals/cancels and drive the endpoint exactly as the runner does."""

    def __init__(
        self,
        config: EffectorPolicyConfig,
        *,
        epoch_ms: Any = None,
        send_goal: Any = None,
        send_cancel: Any = None,
    ) -> None:
        self.config = config
        self.goals: list[tuple[str, str, GripperCommandGoal]] = []
        self.cancels: list[tuple[str, str]] = []
        self.events = Events()
        self.endpoint = EffectorActionEndpoint(
            config,
            send_goal or self._send_goal,
            send_cancel or self._send_cancel,
            epoch_ms=epoch_ms or (lambda: 1_000),
        )

    def _send_goal(
        self, effector_id: str, goal_id: str, goal: GripperCommandGoal
    ) -> None:
        self.goals.append((effector_id, goal_id, goal))

    def _send_cancel(self, effector_id: str, goal_id: str) -> None:
        self.cancels.append((effector_id, goal_id))

    def start(
        self,
        arguments: dict[str, Any],
        *,
        invocation_id: str = "invocation",
        attempt_id: str = "attempt",
        deadline_ms: int | None = None,
    ) -> Any:
        return asyncio.run(
            self.endpoint.start(
                ToolRequest(arguments),
                context(
                    ToolExecutionKey(invocation_id, attempt_id),
                    deadline_ms=deadline_ms,
                ),
                self.events,
            )
        )

    def status(self, invocation_id: str) -> str:
        return asyncio.run(
            self.endpoint.status(ToolExecutionKey(invocation_id, "attempt"))
        ).phase

    def result(self, invocation_id: str) -> ToolResult:
        response = asyncio.run(
            self.endpoint.result(ToolExecutionKey(invocation_id, "attempt"))
        )
        assert response.status == "available"
        assert response.result is not None
        return response.result


def test_set_opening_routes_one_goal_to_the_requested_effector(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)

    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.04})

    goal_id = goal_id_for_key(ToolExecutionKey("invocation", "attempt"))
    assert accepted.details == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "idempotent": False,
    }
    assert len(goal_id) <= 128
    assert harness.goals == [("right_gripper", goal_id, GripperCommandGoal(position=0.04))]
    assert harness.endpoint.is_active("right_gripper") is True
    assert harness.endpoint.is_active("left_gripper") is False
    assert harness.endpoint.effector_for_goal(goal_id) == "right_gripper"

    status = asyncio.run(
        harness.endpoint.status(ToolExecutionKey("invocation", "attempt"))
    )
    assert status.phase == "running"
    assert status.details == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "operation": SET_OPENING_OPERATION,
    }


def test_two_effectors_execute_concurrently(piper_dual_config: EffectorPolicyConfig) -> None:
    harness = Harness(piper_dual_config)

    harness.start(
        {"effector_id": "right_gripper", "opening_m": 0.04}, invocation_id="right"
    )
    harness.start(
        {"effector_id": "left_gripper", "opening_m": 0.05}, invocation_id="left"
    )

    assert [goal[0] for goal in harness.goals] == ["right_gripper", "left_gripper"]
    assert set(harness.endpoint.active_effector_ids) == {"left_gripper", "right_gripper"}

    right_goal = harness.goals[0][1]
    left_goal = harness.goals[1][1]
    asyncio.run(harness.endpoint.handle_result(right_goal, result(position=0.04), "succeeded"))

    assert harness.status("right") == "completed"
    assert harness.status("left") == "running"

    asyncio.run(harness.endpoint.handle_result(left_goal, result(position=0.05), "succeeded"))
    assert harness.status("left") == "completed"
    assert harness.endpoint.active_effector_ids == ()


def test_same_effector_concurrency_is_rejected_with_resource_busy(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    first = harness.start({"effector_id": "right_gripper", "opening_m": 0.04})

    with pytest.raises(ToolEndpointError) as busy:
        harness.start(
            {"effector_id": "right_gripper", "opening_m": 0.02}, invocation_id="second"
        )
    assert busy.value.error.code == "RESOURCE_BUSY"
    assert busy.value.error.retryable is True
    assert busy.value.error.details["effector_id"] == "right_gripper"
    assert busy.value.error.details["goal_id"] == first.details["goal_id"]
    assert len(harness.goals) == 1

    asyncio.run(
        harness.endpoint.handle_result(
            first.details["goal_id"], result(position=0.04), "succeeded"
        )
    )
    retried = harness.start(
        {"effector_id": "right_gripper", "opening_m": 0.02}, invocation_id="third"
    )
    assert retried.details["idempotent"] is False
    assert len(harness.goals) == 2


def test_sole_parallel_jaw_defaults_the_effector_id(
    single_effector_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(single_effector_config)

    accepted = harness.start({"opening_m": 0.03})

    assert accepted.details["effector_id"] == "gripper"
    assert harness.goals[0][0] == "gripper"
    assert harness.goals[0][2].position == 0.03

    asyncio.run(
        harness.endpoint.handle_result(
            accepted.details["goal_id"], result(position=0.03), "succeeded"
        )
    )
    accepted_none = harness.start(
        {"effector_id": None, "opening_m": 0.04}, invocation_id="explicit-none"
    )
    assert accepted_none.details["effector_id"] == "gripper"
    assert harness.goals[1][2].position == 0.04


def test_idempotent_retry_and_conflicting_reuse(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    arguments = {"effector_id": "right_gripper", "opening_m": 0.04}

    first = harness.start(arguments)
    duplicate = harness.start(dict(arguments))

    assert duplicate.details == {
        "goal_id": first.details["goal_id"],
        "effector_id": "right_gripper",
        "idempotent": True,
    }
    assert len(harness.goals) == 1

    with pytest.raises(ToolEndpointError) as conflict:
        harness.start({"effector_id": "right_gripper", "opening_m": 0.05})
    assert conflict.value.error.code == "FORGE_EXECUTION_CONFLICT"


@pytest.mark.parametrize(
    ("arguments", "code", "retryable"),
    [
        ({"effector_id": "ghost", "opening_m": 0.04}, "EFFECTOR_UNKNOWN_ID", False),
        ({"opening_m": 0.04}, "EFFECTOR_INVALID_GOAL", False),
        ({"effector_id": None, "opening_m": 0.04}, "EFFECTOR_INVALID_GOAL", False),
        ({"effector_id": "right_gripper"}, "EFFECTOR_INVALID_GOAL", False),
        (
            {"effector_id": "right_gripper", "opening_m": 0.04, "unexpected": 1},
            "EFFECTOR_INVALID_GOAL",
            False,
        ),
        ({"effector_id": "right_gripper", "opening_m": "0.04"}, "EFFECTOR_INVALID_GOAL", False),
        ({"effector_id": "right_gripper", "opening_m": True}, "EFFECTOR_INVALID_GOAL", False),
        ({"effector_id": "right_gripper", "opening_m": 0.12}, "EFFECTOR_OUT_OF_RANGE", False),
        ({"effector_id": "right_gripper", "opening_m": -0.001}, "EFFECTOR_OUT_OF_RANGE", False),
        (
            {"effector_id": "right_gripper", "opening_m": 0.04, "max_effort_n": 20.5},
            "EFFECTOR_OUT_OF_RANGE",
            False,
        ),
        (
            {"effector_id": "right_gripper", "opening_m": 0.04, "max_effort_n": 0.0},
            "EFFECTOR_INVALID_GOAL",
            False,
        ),
        (
            {"effector_id": "right_gripper", "opening_m": 0.04, "max_velocity_mps": -1.0},
            "EFFECTOR_INVALID_GOAL",
            False,
        ),
    ],
)
def test_argument_validation_rejects_without_sending(
    piper_dual_config: EffectorPolicyConfig,
    arguments: dict[str, Any],
    code: str,
    retryable: bool,
) -> None:
    harness = Harness(piper_dual_config)

    with pytest.raises(ToolEndpointError) as captured:
        harness.start(arguments)

    assert captured.value.error.code == code
    assert captured.value.error.retryable is retryable
    assert harness.goals == []
    assert harness.endpoint.active_effector_ids == ()


def test_non_finite_opening_is_rejected_at_the_endpoint(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    malformed = ToolRequest({"effector_id": "right_gripper", "opening_m": 0.04})
    object.__setattr__(
        malformed,
        "arguments",
        {"effector_id": "right_gripper", "opening_m": float("inf")},
    )

    with pytest.raises(ToolEndpointError) as captured:
        asyncio.run(
            harness.endpoint.start(
                malformed, context(ToolExecutionKey("nan", "attempt")), Events()
            )
        )

    assert captured.value.error.code == "EFFECTOR_INVALID_GOAL"
    assert harness.goals == []


def test_set_opening_rejects_a_dexterous_hand(
    dexterous_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(dexterous_config)

    with pytest.raises(ToolEndpointError) as unsupported:
        harness.start({"effector_id": "right_hand", "opening_m": 0.04})

    assert unsupported.value.error.code == "EFFECTOR_UNSUPPORTED_OPERATION"
    assert unsupported.value.error.details == {
        "effector_id": "right_hand",
        "kind": "dexterous_hand",
    }
    assert harness.goals == []


def test_bounds_epsilon_is_clamped_and_limits_are_forwarded(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)

    harness.start(
        {
            "effector_id": "right_gripper",
            "opening_m": 0.105 + 5e-7,
            "max_effort_n": 20.0 + 5e-7,
            "max_velocity_mps": 0.5,
        },
        invocation_id="high",
    )
    harness.start(
        {"effector_id": "left_gripper", "opening_m": -5e-7}, invocation_id="low"
    )

    high = harness.goals[0][2]
    assert high.position == 0.105
    assert high.max_effort == 20.0
    assert high.max_velocity == 0.5
    assert harness.goals[1][2].position == 0.0
    assert harness.goals[1][2].max_effort is None
    assert harness.goals[1][2].max_velocity is None


def test_object_contact_stall_is_a_success(piper_dual_config: EffectorPolicyConfig) -> None:
    harness = Harness(piper_dual_config)
    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.0})
    goal_id = accepted.details["goal_id"]

    stalled = result(
        position=0.021,
        effort=9.5,
        stalled=True,
        reached_goal=False,
        message="gripper stalled and stalling is allowed",
    )
    asyncio.run(harness.endpoint.handle_result(goal_id, stalled, "succeeded"))

    terminal = harness.result("invocation")
    assert terminal.status == "succeeded"
    assert terminal.error is None
    assert terminal.outputs == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "measured_opening_m": 0.021,
        "stalled": True,
        "reached_goal": False,
        "effort": 9.5,
        "terminal_status": "succeeded",
        "gripper_result": {
            "error_code": "SUCCESS",
            "message": "gripper stalled and stalling is allowed",
            "elapsed_ns": 123,
            "position": 0.021,
            "velocity": 0.0,
            "effort": 9.5,
            "stalled": True,
            "reached_goal": False,
        },
    }
    assert harness.status("invocation") == "completed"
    assert [event.type for event in harness.events.items] == ["executor_completed"]
    assert harness.events.items[0].data == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "error_code": "SUCCESS",
    }


def test_terminal_goal_status_is_matched_case_insensitively(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.0})

    asyncio.run(
        harness.endpoint.handle_result(
            accepted.details["goal_id"],
            result(position=0.021, stalled=True, reached_goal=False),
            "SUCCEEDED",
        )
    )

    terminal = harness.result("invocation")
    assert terminal.status == "succeeded"
    assert terminal.outputs["terminal_status"] == "succeeded"
    assert terminal.outputs["stalled"] is True


def test_feedback_is_advisory_and_keeps_the_execution_running(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.05})

    feedback = GripperCommandFeedback(
        elapsed_ns=50,
        position=0.02,
        velocity=0.1,
        effort=1.5,
        stalled=False,
        reached_goal=False,
    )
    asyncio.run(harness.endpoint.handle_feedback(accepted.details["goal_id"], feedback))

    assert [event.type for event in harness.events.items] == ["progress"]
    assert harness.events.items[0].data["position"] == 0.02
    assert harness.events.items[0].data["effector_id"] == "right_gripper"
    assert harness.status("invocation") == "running"


def test_cancel_and_failure_terminal_mapping(piper_dual_config: EffectorPolicyConfig) -> None:
    harness = Harness(piper_dual_config)
    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.05})
    goal_id = accepted.details["goal_id"]
    key = ToolExecutionKey("invocation", "attempt")

    cancel = asyncio.run(harness.endpoint.cancel(key, "operator"))
    duplicate = asyncio.run(harness.endpoint.cancel(key, "operator"))
    assert cancel.status == "accepted"
    assert cancel.details == {
        "goal_id": goal_id,
        "effector_id": "right_gripper",
        "reason": "operator",
    }
    assert duplicate.status == "accepted"
    assert harness.cancels == [("right_gripper", goal_id)]
    assert harness.status("invocation") == "stopping"
    assert asyncio.run(harness.endpoint.result(key)).status == "pending"

    asyncio.run(
        harness.endpoint.handle_result(
            goal_id, result(code="CANCELED", message="canceled"), "canceled"
        )
    )
    cancelled = harness.result("invocation")
    assert cancelled.status == "cancelled"
    assert cancelled.error is None
    assert harness.events.items[-1].type == "cancelled"

    assert asyncio.run(harness.endpoint.cancel(key, "late")).status == "terminal"

    failed_harness = Harness(piper_dual_config)
    failed = failed_harness.start({"effector_id": "left_gripper", "opening_m": 0.05})
    asyncio.run(
        failed_harness.endpoint.handle_result(
            failed.details["goal_id"],
            result(code="HARDWARE_FAULT", message="", reached_goal=False),
            "aborted",
        )
    )
    terminal = failed_harness.result("invocation")
    assert terminal.status == "failed"
    assert terminal.error is not None
    assert terminal.error.code == "HARDWARE_FAULT"
    assert terminal.error.retryable is False
    assert terminal.error.message == "gripper controller reported HARDWARE_FAULT"
    assert failed_harness.status("invocation") == "failed"
    assert failed_harness.endpoint.active_effector_ids == ()


def test_cancel_of_an_unknown_key_is_rejected(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)

    response = asyncio.run(
        harness.endpoint.cancel(ToolExecutionKey("ghost", "attempt"), None)
    )

    assert response.status == "rejected"
    assert response.error is not None
    assert response.error.code == "FORGE_EXECUTION_NOT_FOUND"
    assert asyncio.run(
        harness.endpoint.result(ToolExecutionKey("ghost", "attempt"))
    ).status == "not_found"


def test_shutdown_is_ambiguous_and_never_fabricates_completion(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    harness = Harness(piper_dual_config)
    harness.start({"effector_id": "right_gripper", "opening_m": 0.04}, invocation_id="right")
    harness.start({"effector_id": "left_gripper", "opening_m": 0.05}, invocation_id="left")

    outcome = harness.endpoint.begin_shutdown()

    assert [entry.effector_id for entry in outcome.entries] == ["left_gripper", "right_gripper"]
    assert all(entry.phase == "CANCEL_REQUESTED" for entry in outcome.entries)
    assert all(entry.cancel_requested for entry in outcome.entries)
    assert outcome.ambiguous is True
    assert sorted(outcome.active_goal_ids) == sorted(
        [entry.goal_id for entry in outcome.entries]
    )
    assert len(harness.cancels) == 2
    assert harness.status("right") == "stopping"
    assert harness.status("left") == "stopping"
    assert asyncio.run(
        harness.endpoint.result(ToolExecutionKey("right", "attempt"))
    ).status == "pending"

    repeated = harness.endpoint.begin_shutdown()
    assert len(harness.cancels) == 2
    assert repeated.ambiguous is True

    with pytest.raises(ToolEndpointError) as stopping:
        harness.start({"effector_id": "right_gripper", "opening_m": 0.01})
    assert stopping.value.error.code == "FORGE_ENDPOINT_STOPPING"
    assert stopping.value.error.retryable is True


def test_shutdown_reports_unknown_when_cancel_cannot_be_sent(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    def refuse_cancel(effector_id: str, goal_id: str) -> None:
        raise OSError("dora output closed")

    harness = Harness(piper_dual_config, send_cancel=refuse_cancel)
    accepted = harness.start({"effector_id": "right_gripper", "opening_m": 0.04})

    outcome = harness.endpoint.begin_shutdown()

    assert outcome.ambiguous is True
    assert [entry.phase for entry in outcome.entries] == ["OUTCOME_UNKNOWN"]
    assert outcome.entries[0].cancel_requested is False
    assert outcome.active_goal_ids == (accepted.details["goal_id"],)
    assert asyncio.run(
        harness.endpoint.result(ToolExecutionKey("invocation", "attempt"))
    ).status == "pending"


def test_dispatch_failure_rolls_back_the_effector_slot(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    def refuse_goal(effector_id: str, goal_id: str, goal: GripperCommandGoal) -> None:
        raise OSError("dora output closed")

    harness = Harness(piper_dual_config, send_goal=refuse_goal)

    with pytest.raises(OSError):
        harness.start({"effector_id": "right_gripper", "opening_m": 0.04})

    assert harness.endpoint.active_effector_ids == ()
    assert harness.endpoint.is_active("right_gripper") is False
    assert asyncio.run(
        harness.endpoint.result(ToolExecutionKey("invocation", "attempt"))
    ).status == "not_found"


def test_handler_reports_unknown_outcome_when_dispatch_raises(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    def refuse_goal(effector_id: str, goal_id: str, goal: GripperCommandGoal) -> None:
        raise OSError("dora output closed")

    harness = Harness(piper_dual_config, send_goal=refuse_goal)
    handler = ToolEndpointHandler(
        build_descriptor(piper_dual_config),
        endpoint_instance_id="instance-1",
        operations={
            "describe": EffectorDescribeQuery(piper_dual_config),
            SET_OPENING_OPERATION: harness.endpoint,
        },
    )
    key = ToolExecutionKey("invocation", "attempt")
    request = make_invoke_request_envelope(
        ToolRequest({"effector_id": "right_gripper", "opening_m": 0.04}),
        context(key),
        request_id="invoke-1",
        endpoint_instance_id="instance-1",
    )

    messages = asyncio.run(handler.dispatch(request))

    assert len(messages) == 1
    response = invoke_response_from_payload(messages[0].payload)
    assert isinstance(response, ToolResult)
    assert response.status == "unknown"
    assert isinstance(response.error, ToolError)
    assert response.error.code == "FORGE_ENDPOINT_OUTCOME_UNKNOWN"
    assert harness.endpoint.active_effector_ids == ()

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from forge_msgs import GripperCommandGoal, GripperCommandResult, JointState
from forge_tool import (
    ToolContext,
    ToolEndpointError,
    ToolExecutionKey,
    ToolRequest,
    ToolResult,
)

from effector_action_policy_node.config import EffectorPolicyConfig
from effector_action_policy_node.endpoint import (
    DESCRIBE_OPERATION,
    SET_JOINTS_OPERATION,
    SET_OPENING_OPERATION,
    SET_POSTURE_OPERATION,
    EffectorActionEndpoint,
    EffectorDescribeQuery,
    MeasuredOpeningCache,
    build_descriptor,
)


class Events:
    def __init__(self) -> None:
        self.items: list[Any] = []

    async def emit(self, event: Any) -> None:
        self.items.append(event)


def describe_context(*, deadline_ms: int | None = None) -> ToolContext:
    return ToolContext(
        execution_key=ToolExecutionKey("describe-invocation", "attempt"),
        tool_id="effector.describe",
        implementation_id="effector",
        endpoint_id="effector.controller",
        operation=DESCRIBE_OPERATION,
        deadline_ms=deadline_ms,
    )


def describe(
    query: EffectorDescribeQuery,
    arguments: dict[str, Any] | None = None,
    *,
    context: ToolContext | None = None,
) -> ToolResult:
    return asyncio.run(
        query.query(
            ToolRequest(arguments or {}),
            context or describe_context(),
        )
    )


def jaw_entry(
    kind: str,
    max_opening_m: float | None,
    max_effort_n: float | None,
    *,
    min_opening_m: float | None = 0.0,
    measured_opening_m: float | None = None,
    active: bool = False,
    supported_operations: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "min_opening_m": min_opening_m,
        "max_opening_m": max_opening_m,
        "max_effort_n": max_effort_n,
        "measured_opening_m": measured_opening_m,
        "active": active,
        "supported_operations": supported_operations
        or [DESCRIBE_OPERATION, SET_OPENING_OPERATION],
    }


def test_describe_reports_heterogeneous_bounds(heterogeneous_config: EffectorPolicyConfig) -> None:
    result = describe(EffectorDescribeQuery(heterogeneous_config))

    assert result.status == "succeeded"
    assert result.outputs == {
        "effectors": {
            "piper_gripper": jaw_entry("parallel_jaw", 0.105, 20.0),
            "zerith_gripper": jaw_entry("parallel_jaw", 0.08, 12.0),
        }
    }


def test_describe_reports_live_measured_opening(piper_dual_config: EffectorPolicyConfig) -> None:
    cache = MeasuredOpeningCache()
    query = EffectorDescribeQuery(piper_dual_config, cache)
    assert describe(query).outputs["effectors"]["right_gripper"]["measured_opening_m"] is None

    cache.update(
        JointState(
            name=["right_gripper", "left_gripper"],
            position=[0.032, 0.041],
            velocity=[0.0, 0.0],
            effort=[0.4, 0.5],
        )
    )
    outputs = describe(query).outputs["effectors"]
    assert outputs["right_gripper"]["measured_opening_m"] == 0.032
    assert outputs["left_gripper"]["measured_opening_m"] == 0.041

    cache.update(JointState(name=["right_gripper"], position=[0.05]))
    outputs = describe(query).outputs["effectors"]
    assert outputs["right_gripper"]["measured_opening_m"] == 0.05
    assert outputs["left_gripper"]["measured_opening_m"] is None

    cache.update(JointState(name=["right_gripper"], position=[], effort=[]))
    assert describe(query).outputs["effectors"]["right_gripper"]["measured_opening_m"] is None


def test_describe_filters_one_effector(heterogeneous_config: EffectorPolicyConfig) -> None:
    result = describe(
        EffectorDescribeQuery(heterogeneous_config),
        {"effector_id": "zerith_gripper"},
    )

    assert list(result.outputs["effectors"]) == ["zerith_gripper"]
    assert result.outputs["effectors"]["zerith_gripper"]["max_opening_m"] == 0.08


def test_describe_treats_none_effector_id_same_as_omitted(
    heterogeneous_config: EffectorPolicyConfig,
) -> None:
    query = EffectorDescribeQuery(heterogeneous_config)
    omitted = describe(query, {})
    explicit_none = describe(query, {"effector_id": None})

    assert explicit_none == omitted
    assert list(explicit_none.outputs["effectors"]) == [
        "piper_gripper",
        "zerith_gripper",
    ]


def test_describe_dexterous_hand_capabilities(dexterous_config: EffectorPolicyConfig) -> None:
    outputs = describe(EffectorDescribeQuery(dexterous_config)).outputs["effectors"]

    assert outputs["right_hand"] == jaw_entry(
        "dexterous_hand",
        None,
        None,
        min_opening_m=None,
        supported_operations=[DESCRIBE_OPERATION, SET_POSTURE_OPERATION, SET_JOINTS_OPERATION],
    )
    assert outputs["piper_gripper"]["supported_operations"] == [
        DESCRIBE_OPERATION,
        SET_OPENING_OPERATION,
    ]


def test_describe_rejects_unknown_and_malformed_arguments(
    piper_dual_config: EffectorPolicyConfig,
) -> None:
    query = EffectorDescribeQuery(piper_dual_config)

    with pytest.raises(ToolEndpointError) as unknown:
        describe(query, {"effector_id": "ghost"})
    assert unknown.value.error.code == "EFFECTOR_UNKNOWN_ID"
    assert unknown.value.error.details["known_effector_ids"] == [
        "left_gripper",
        "right_gripper",
    ]

    for bad_id in (5, "", "   ", True):
        with pytest.raises(ToolEndpointError) as malformed:
            describe(query, {"effector_id": bad_id})
        assert malformed.value.error.code == "EFFECTOR_INVALID_ARGUMENT"

    with pytest.raises(ToolEndpointError) as unexpected:
        describe(query, {"all": True})
    assert unexpected.value.error.code == "EFFECTOR_INVALID_ARGUMENT"
    assert unexpected.value.error.details["unexpected"] == ["all"]

    with pytest.raises(ToolEndpointError) as expired:
        describe(query, context=describe_context(deadline_ms=1_000))
    assert expired.value.error.code == "FORGE_DEADLINE_EXCEEDED"


def test_describe_reports_the_active_effector(piper_dual_config: EffectorPolicyConfig) -> None:
    goals: list[tuple[str, str, GripperCommandGoal]] = []
    endpoint = EffectorActionEndpoint(
        piper_dual_config,
        lambda effector_id, goal_id, goal: goals.append((effector_id, goal_id, goal)),
        lambda effector_id, goal_id: None,
    )
    query = EffectorDescribeQuery(
        piper_dual_config, MeasuredOpeningCache(), is_active=endpoint.is_active
    )

    key = ToolExecutionKey("describe-active", "attempt")
    context = ToolContext(
        execution_key=key,
        tool_id="effector.set_opening",
        implementation_id="effector",
        endpoint_id="effector.controller",
        operation=SET_OPENING_OPERATION,
    )
    asyncio.run(
        endpoint.start(
            ToolRequest({"effector_id": "right_gripper", "opening_m": 0.04}),
            context,
            Events(),
        )
    )

    outputs = describe(query).outputs["effectors"]
    assert outputs["right_gripper"]["active"] is True
    assert outputs["left_gripper"]["active"] is False

    goal_id = goals[0][1]
    asyncio.run(endpoint.handle_result(goal_id, _result(position=0.04), "succeeded"))
    assert describe(query).outputs["effectors"]["right_gripper"]["active"] is False


def test_descriptor_for_parallel_jaws_only(piper_dual_config: EffectorPolicyConfig) -> None:
    descriptor = build_descriptor(piper_dual_config)

    assert descriptor.endpoint_id == "effector.controller"
    assert [operation.name for operation in descriptor.operations] == [
        DESCRIBE_OPERATION,
        SET_OPENING_OPERATION,
    ]
    describe_operation, set_opening = descriptor.operations
    assert describe_operation.semantics == "query"
    assert describe_operation.max_concurrency == 1
    assert set_opening.semantics == "action"
    assert set_opening.cancellable is True
    assert set_opening.status_supported is True
    assert set_opening.max_concurrency == 2


def test_descriptor_concurrency_tracks_the_jaw_count(
    single_effector_config: EffectorPolicyConfig,
) -> None:
    descriptor = build_descriptor(single_effector_config)

    set_opening = next(
        operation
        for operation in descriptor.operations
        if operation.name == SET_OPENING_OPERATION
    )
    assert set_opening.max_concurrency == 1


def test_descriptor_exposes_reserved_hand_slots(dexterous_config: EffectorPolicyConfig) -> None:
    descriptor = build_descriptor(dexterous_config)

    assert [operation.name for operation in descriptor.operations] == [
        DESCRIBE_OPERATION,
        SET_OPENING_OPERATION,
        SET_POSTURE_OPERATION,
        SET_JOINTS_OPERATION,
    ]
    assert descriptor.operations[1].max_concurrency == 2
    for operation in descriptor.operations[2:]:
        assert operation.semantics == "action"
        assert operation.cancellable is True
        assert operation.status_supported is True
        assert operation.max_concurrency == 1


def _result(position: float | None = 0.04) -> GripperCommandResult:
    return GripperCommandResult(
        error_code="SUCCESS",
        message="done",
        elapsed_ns=1,
        position=position,
        velocity=0.0,
        effort=1.0,
        stalled=False,
        reached_goal=True,
    )

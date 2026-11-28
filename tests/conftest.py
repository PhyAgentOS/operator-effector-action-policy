"""Shared effector inventories used by the policy node tests."""

from __future__ import annotations

from typing import Any

import pytest

from effector_action_policy_node.config import EffectorPolicyConfig, config_from_mapping


def _parallel_jaw(
    route_key: str,
    joint_name: str,
    max_opening_m: float,
    max_effort_n: float,
    *,
    min_opening_m: float = 0.0,
) -> dict[str, Any]:
    return {
        "kind": "parallel_jaw",
        "route_key": route_key,
        "joint_name": joint_name,
        "min_opening_m": min_opening_m,
        "max_opening_m": max_opening_m,
        "max_effort_n": max_effort_n,
    }


def _dexterous_hand(route_key: str, joint_name: str) -> dict[str, Any]:
    return {"kind": "dexterous_hand", "route_key": route_key, "joint_name": joint_name}


@pytest.fixture
def piper_dual_mapping() -> dict[str, Any]:
    """Two identical Piper jaws, the ``docs/dataflow.piper_dual.yaml`` layout."""
    return {
        "endpoint_id": "effector.controller",
        "effectors": {
            "right_gripper": _parallel_jaw("right", "right_gripper", 0.105, 20.0),
            "left_gripper": _parallel_jaw("left", "left_gripper", 0.105, 20.0),
        },
    }


@pytest.fixture
def heterogeneous_jaws_mapping() -> dict[str, Any]:
    """Piper ``0.105 m`` next to Zerith ``0.08 m`` in the same endpoint."""
    return {
        "endpoint_id": "effector.controller",
        "effectors": {
            "piper_gripper": _parallel_jaw("right", "right_gripper", 0.105, 20.0),
            "zerith_gripper": _parallel_jaw("left", "left_gripper", 0.08, 12.0),
        },
    }


@pytest.fixture
def dexterous_mapping() -> dict[str, Any]:
    """Two parallel jaws plus one dexterous hand that has no opening bounds."""
    return {
        "endpoint_id": "effector.controller",
        "effectors": {
            "piper_gripper": _parallel_jaw("right", "right_gripper", 0.105, 20.0),
            "zerith_gripper": _parallel_jaw("left", "left_gripper", 0.08, 12.0),
            "right_hand": _dexterous_hand("hand", "right_hand_thumb"),
        },
    }


@pytest.fixture
def single_effector_mapping() -> dict[str, Any]:
    """One jaw with un-suffixed Dora ports (2.0.0 backward compatibility)."""
    return {
        "effectors": {
            "gripper": _parallel_jaw("", "gripper", 0.08, 10.0),
        }
    }


@pytest.fixture
def piper_dual_config(piper_dual_mapping: dict[str, Any]) -> EffectorPolicyConfig:
    return config_from_mapping(piper_dual_mapping)


@pytest.fixture
def heterogeneous_config(
    heterogeneous_jaws_mapping: dict[str, Any],
) -> EffectorPolicyConfig:
    return config_from_mapping(heterogeneous_jaws_mapping)


@pytest.fixture
def dexterous_config(dexterous_mapping: dict[str, Any]) -> EffectorPolicyConfig:
    return config_from_mapping(dexterous_mapping)


@pytest.fixture
def single_effector_config(
    single_effector_mapping: dict[str, Any],
) -> EffectorPolicyConfig:
    return config_from_mapping(single_effector_mapping)

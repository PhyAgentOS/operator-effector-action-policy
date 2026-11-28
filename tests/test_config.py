from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

import pytest

from effector_action_policy_node.config import (
    DEFAULT_ENDPOINT_ID,
    EffectorPolicyConfig,
    EffectorSpec,
    config_from_mapping,
    load_config,
)

PIPER_DUAL_YAML = textwrap.dedent(
    """
    endpoint_id: effector.controller
    effectors:
      right_gripper:
        kind: parallel_jaw
        route_key: right
        joint_name: right_gripper
        min_opening_m: 0.0
        max_opening_m: 0.105
        max_effort_n: 20.0
      left_gripper:
        kind: parallel_jaw
        route_key: left
        joint_name: left_gripper
        min_opening_m: 0.0
        max_opening_m: 0.105
        max_effort_n: 20.0
    """
)


def test_load_config_reads_the_piper_dual_inventory(tmp_path: Path) -> None:
    path = tmp_path / "effectors.yaml"
    path.write_text(PIPER_DUAL_YAML, encoding="utf-8")

    config = load_config(path)

    assert config.endpoint_id == "effector.controller"
    assert list(config.effectors) == ["right_gripper", "left_gripper"]
    right = config.get("right_gripper")
    assert right is not None
    assert right.kind == "parallel_jaw"
    assert right.route_key == "right"
    assert right.joint_name == "right_gripper"
    assert right.opening_bounds == (0.0, 0.105)
    assert right.max_effort_n == 20.0
    assert config.parallel_jaw_effectors == (right, config.effectors["left_gripper"])
    assert config.dexterous_hand_effectors == ()
    assert config.has_dexterous_hand is False
    assert config.get("unknown") is None


def test_route_key_selects_the_port_suffix(
    tmp_path: Path, piper_dual_mapping: dict[str, Any]
) -> None:
    path = tmp_path / "single.yaml"
    path.write_text(
        textwrap.dedent(
            """
            effectors:
              gripper:
                kind: parallel_jaw
                route_key: ""
                joint_name: gripper
                min_opening_m: 0.0
                max_opening_m: 0.08
                max_effort_n: 10.0
            """
        ),
        encoding="utf-8",
    )

    config = load_config(path)
    spec = config.effectors["gripper"]

    assert config.endpoint_id == DEFAULT_ENDPOINT_ID
    assert spec.port_suffix == ""
    assert spec.port("gripper_goal") == "gripper_goal"
    assert spec.port("gripper_feedback") == "gripper_feedback"

    routed = config_from_mapping(piper_dual_mapping).effectors["right_gripper"]
    assert routed.port_suffix == "/right"
    assert routed.port("gripper_goal") == "gripper_goal/right"
    assert routed.port("gripper_cancel") == "gripper_cancel/right"
    assert routed.port("gripper_result") == "gripper_result/right"


def test_dexterous_hand_may_omit_opening_bounds(dexterous_mapping: dict[str, Any]) -> None:
    config = config_from_mapping(dexterous_mapping)

    hand = config.effectors["right_hand"]
    assert hand.kind == "dexterous_hand"
    assert hand.opening_bounds is None
    assert hand.max_effort_n is None
    assert config.has_dexterous_hand is True
    assert [spec.effector_id for spec in config.dexterous_hand_effectors] == ["right_hand"]
    assert [spec.effector_id for spec in config.parallel_jaw_effectors] == [
        "piper_gripper",
        "zerith_gripper",
    ]


def test_heterogeneous_inventories_keep_their_own_bounds(
    heterogeneous_jaws_mapping: dict[str, Any],
) -> None:
    config = config_from_mapping(heterogeneous_jaws_mapping)

    assert config.effectors["piper_gripper"].max_opening_m == 0.105
    assert config.effectors["zerith_gripper"].max_opening_m == 0.08
    assert config.effectors["zerith_gripper"].max_effort_n == 12.0


def _single(mapping: dict[str, Any]) -> dict[str, Any]:
    return {"effectors": {"gripper": mapping}}


@pytest.mark.parametrize(
    ("mapping", "message"),
    [
        ({}, "fields differ"),
        ({"effectors": {}}, "non-empty mapping"),
        ({"effectors": {"g": {}}, "unknown": 1}, "fields differ"),
        (_single({"kind": "parallel_jaw"}), "fields differ"),
        (_single({"kind": "screw_driver", "route_key": "r"}), "kind must be one of"),
        (
            _single(
                {
                    "kind": "parallel_jaw",
                    "route_key": "r",
                    "min_opening_m": 0.0,
                    "max_opening_m": 0.1,
                    "max_effort_n": 1.0,
                    "extra": True,
                }
            ),
            "fields differ",
        ),
        (
            _single({"kind": "parallel_jaw", "route_key": "r", "min_opening_m": 0.0}),
            "requires",
        ),
        (
            _single(
                {
                    "kind": "parallel_jaw",
                    "route_key": "r",
                    "min_opening_m": 0.1,
                    "max_opening_m": 0.05,
                    "max_effort_n": 1.0,
                }
            ),
            "must not exceed",
        ),
        (
            _single(
                {
                    "kind": "parallel_jaw",
                    "route_key": "r",
                    "min_opening_m": 0.0,
                    "max_opening_m": 0.1,
                    "max_effort_n": 0.0,
                }
            ),
            "must be positive",
        ),
        (
            _single(
                {
                    "kind": "parallel_jaw",
                    "route_key": "r",
                    "min_opening_m": 0.0,
                    "max_opening_m": float("inf"),
                    "max_effort_n": 1.0,
                }
            ),
            "must be finite",
        ),
        (
            _single(
                {
                    "kind": "parallel_jaw",
                    "route_key": "r",
                    "min_opening_m": True,
                    "max_opening_m": 0.1,
                    "max_effort_n": 1.0,
                }
            ),
            "must be a number",
        ),
    ],
)
def test_invalid_configurations_are_rejected(
    mapping: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        config_from_mapping(mapping)


def test_duplicate_route_keys_are_rejected() -> None:
    mapping = {
        "effectors": {
            "a": {
                "kind": "parallel_jaw",
                "route_key": "right",
                "min_opening_m": 0.0,
                "max_opening_m": 0.1,
                "max_effort_n": 1.0,
            },
            "b": {
                "kind": "parallel_jaw",
                "route_key": "right",
                "min_opening_m": 0.0,
                "max_opening_m": 0.1,
                "max_effort_n": 1.0,
            },
        }
    }
    with pytest.raises(ValueError, match="share route_key"):
        config_from_mapping(mapping)


def test_duplicate_joint_names_are_rejected(piper_dual_mapping: dict[str, Any]) -> None:
    piper_dual_mapping["effectors"]["left_gripper"]["joint_name"] = "right_gripper"
    with pytest.raises(ValueError, match="share joint_name"):
        config_from_mapping(piper_dual_mapping)


def test_route_keys_must_be_port_safe_strings(
    single_effector_mapping: dict[str, Any],
) -> None:
    single_effector_mapping["effectors"]["gripper"]["route_key"] = "right/gripper"
    with pytest.raises(ValueError, match="route_key must match"):
        config_from_mapping(single_effector_mapping)

    single_effector_mapping["effectors"]["gripper"]["route_key"] = "right\n"
    with pytest.raises(ValueError, match="route_key must match"):
        config_from_mapping(single_effector_mapping)

    single_effector_mapping["effectors"]["gripper"]["route_key"] = 7
    with pytest.raises(ValueError, match="route_key must be a string"):
        config_from_mapping(single_effector_mapping)


def test_root_config_example_yaml_loads_cleanly() -> None:
    root = Path(__file__).resolve().parent.parent
    config = load_config(root / "config.example.yaml")

    assert config.endpoint_id == "effector.controller"
    assert list(config.effectors) == ["right_gripper", "left_gripper"]
    assert config.effectors["right_gripper"].opening_bounds == (0.0, 0.105)
    assert config.effectors["left_gripper"].opening_bounds == (0.0, 0.105)


def test_endpoint_id_and_effector_keys_are_validated(
    single_effector_mapping: dict[str, Any],
) -> None:
    single_effector_mapping["endpoint_id"] = 5
    with pytest.raises(ValueError, match="endpoint_id must be a string"):
        config_from_mapping(single_effector_mapping)

    spec = EffectorSpec(
        effector_id="gripper",
        kind="parallel_jaw",
        route_key="",
        joint_name=None,
        min_opening_m=0.0,
        max_opening_m=0.1,
        max_effort_n=1.0,
    )
    with pytest.raises(ValueError, match="does not match spec id"):
        EffectorPolicyConfig(effectors={"other": spec}, endpoint_id="effector.controller")


def test_non_mapping_yaml_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "list.yaml"
    path.write_text("- one\n- two\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must be a YAML mapping"):
        load_config(path)


def test_effector_spec_normalizes_integer_bounds() -> None:
    spec = EffectorSpec(
        effector_id="gripper",
        kind="parallel_jaw",
        route_key="",
        min_opening_m=0,
        max_opening_m=1,
        max_effort_n=1,
    )
    assert isinstance(spec.min_opening_m, float)
    assert isinstance(spec.max_opening_m, float)
    assert isinstance(spec.max_effort_n, float)

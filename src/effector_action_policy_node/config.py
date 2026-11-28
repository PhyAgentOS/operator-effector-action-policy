"""Typed configuration for the unified multi-effector policy node.

The YAML file is the single declaration of which end effectors exist, which Dora port
suffix each one routes through, and what the physical bounds of each jaw are. Opening
bounds are declared per effector here so that no downstream schema (``gateway.yaml``)
has to hard-code one machine's ``0.105`` maximum again.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

import yaml

EffectorKind = Literal["parallel_jaw", "dexterous_hand"]

EFFECTOR_KINDS: frozenset[str] = frozenset(("parallel_jaw", "dexterous_hand"))
DEFAULT_ENDPOINT_ID = "effector.controller"

_TOP_LEVEL_FIELDS = frozenset(("endpoint_id", "effectors"))
_EFFECTOR_REQUIRED_FIELDS = frozenset(("kind", "route_key"))
_EFFECTOR_OPTIONAL_FIELDS = frozenset(
    ("joint_name", "min_opening_m", "max_opening_m", "max_effort_n")
)
_ROUTE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\Z")


def _finite_float(value: Any, name: str) -> float:
    """Validate one finite JSON number and normalize it to ``float``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class EffectorSpec:
    """One configured effector and the static capability bounds that describe it.

    ``route_key`` selects the Dora port suffix: an empty value keeps the un-suffixed
    ``gripper_goal`` / ``gripper_cancel`` / ``gripper_feedback`` / ``gripper_result``
    ports of the single-effector 2.0.0 node (backward compatibility), while ``right``
    turns them into ``gripper_goal/right`` and friends.

    ``joint_name`` is optional. When present it names the joint in ``joint_state`` that
    carries this effector's measured opening, so ``describe`` can report live feedback.

    Opening bounds are required for ``parallel_jaw`` and optional for ``dexterous_hand``;
    a hand that has no metre-based opening still declares its kind and route.
    """

    effector_id: str
    kind: EffectorKind
    route_key: str
    joint_name: str | None = None
    min_opening_m: float | None = None
    max_opening_m: float | None = None
    max_effort_n: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.effector_id, str) or not self.effector_id.strip():
            raise ValueError("effector_id must be a non-empty string")
        if self.kind not in EFFECTOR_KINDS:
            raise ValueError(
                f"effector {self.effector_id!r} kind must be one of {sorted(EFFECTOR_KINDS)}"
            )
        if not isinstance(self.route_key, str):
            raise ValueError(f"effector {self.effector_id!r} route_key must be a string")
        if self.route_key and not _ROUTE_KEY_PATTERN.fullmatch(self.route_key):
            raise ValueError(
                f"effector {self.effector_id!r} route_key must match [a-z][a-z0-9_]* "
                "or be empty"
            )
        if self.joint_name is not None and (
            not isinstance(self.joint_name, str) or not self.joint_name.strip()
        ):
            raise ValueError(
                f"effector {self.effector_id!r} joint_name must be a non-empty string"
            )
        if self.kind == "parallel_jaw":
            missing = [
                name
                for name in ("min_opening_m", "max_opening_m", "max_effort_n")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(
                    f"effector {self.effector_id!r} kind 'parallel_jaw' requires {missing}"
                )
        for name in ("min_opening_m", "max_opening_m", "max_effort_n"):
            value = getattr(self, name)
            if value is None:
                continue
            normalized = _finite_float(value, f"effector {self.effector_id!r} {name}")
            object.__setattr__(self, name, normalized)
        if (
            self.min_opening_m is not None
            and self.max_opening_m is not None
            and self.min_opening_m > self.max_opening_m
        ):
            raise ValueError(
                f"effector {self.effector_id!r} min_opening_m must not exceed max_opening_m"
            )
        if self.max_effort_n is not None and self.max_effort_n <= 0.0:
            raise ValueError(
                f"effector {self.effector_id!r} max_effort_n must be positive"
            )

    @property
    def port_suffix(self) -> str:
        """Return the Dora port suffix implied by ``route_key`` (may be empty)."""
        return f"/{self.route_key}" if self.route_key else ""

    def port(self, base: str) -> str:
        """Return the concrete Dora port for one logical channel of this effector."""
        return f"{base}{self.port_suffix}"

    @property
    def opening_bounds(self) -> tuple[float, float] | None:
        """Return ``(min, max)`` opening bounds, or ``None`` when unconstrained."""
        if self.min_opening_m is None or self.max_opening_m is None:
            return None
        return (self.min_opening_m, self.max_opening_m)


@dataclass(frozen=True, slots=True)
class EffectorPolicyConfig:
    """Immutable effector inventory keyed by the caller-facing ``effector_id``."""

    effectors: Mapping[str, EffectorSpec]
    endpoint_id: str = DEFAULT_ENDPOINT_ID

    def __post_init__(self) -> None:
        if not isinstance(self.endpoint_id, str) or not self.endpoint_id.strip():
            raise ValueError("endpoint_id must be a non-empty string")
        supplied = self.effectors
        if not isinstance(supplied, Mapping) or not supplied:
            raise ValueError("effectors must be a non-empty mapping")
        effectors: dict[str, EffectorSpec] = {}
        route_keys: dict[str, str] = {}
        joint_names: dict[str, str] = {}
        for effector_id, spec in supplied.items():
            if not isinstance(effector_id, str) or not effector_id.strip():
                raise ValueError("effector ids must be non-empty strings")
            if not isinstance(spec, EffectorSpec):
                raise ValueError(f"effector {effector_id!r} must be an EffectorSpec")
            if spec.effector_id != effector_id:
                raise ValueError(
                    f"effector key {effector_id!r} does not match spec id "
                    f"{spec.effector_id!r}"
                )
            previous_route = route_keys.get(spec.route_key)
            if previous_route is not None:
                raise ValueError(
                    f"effectors {previous_route!r} and {effector_id!r} share route_key "
                    f"{spec.route_key!r}"
                )
            route_keys[spec.route_key] = effector_id
            if spec.joint_name is not None:
                previous_joint = joint_names.get(spec.joint_name)
                if previous_joint is not None:
                    raise ValueError(
                        f"effectors {previous_joint!r} and {effector_id!r} share joint_name "
                        f"{spec.joint_name!r}"
                    )
                joint_names[spec.joint_name] = effector_id
            effectors[effector_id] = spec
        object.__setattr__(self, "effectors", MappingProxyType(effectors))

    def get(self, effector_id: str) -> EffectorSpec | None:
        """Return one effector spec, or ``None`` when the id is unknown."""
        return self.effectors.get(effector_id)

    @property
    def parallel_jaw_effectors(self) -> tuple[EffectorSpec, ...]:
        """Return configured parallel jaws in declaration order."""
        return tuple(
            spec for spec in self.effectors.values() if spec.kind == "parallel_jaw"
        )

    @property
    def dexterous_hand_effectors(self) -> tuple[EffectorSpec, ...]:
        """Return configured dexterous hands in declaration order."""
        return tuple(
            spec for spec in self.effectors.values() if spec.kind == "dexterous_hand"
        )

    @property
    def has_dexterous_hand(self) -> bool:
        """Report whether any configured effector is a dexterous hand."""
        return any(spec.kind == "dexterous_hand" for spec in self.effectors.values())


def _effector_from_mapping(effector_id: str, value: Any) -> EffectorSpec:
    if not isinstance(effector_id, str) or not effector_id.strip():
        raise ValueError("effector ids must be non-empty strings")
    if not isinstance(value, Mapping):
        raise ValueError(f"effector {effector_id!r} must be a mapping")
    missing = sorted(_EFFECTOR_REQUIRED_FIELDS - set(value))
    unexpected = sorted(set(value) - _EFFECTOR_REQUIRED_FIELDS - _EFFECTOR_OPTIONAL_FIELDS)
    if missing or unexpected:
        raise ValueError(
            f"effector {effector_id!r} fields differ: missing={missing}, "
            f"unexpected={unexpected}"
        )
    kind = value["kind"]
    if kind not in EFFECTOR_KINDS:
        raise ValueError(
            f"effector {effector_id!r} kind must be one of {sorted(EFFECTOR_KINDS)}"
        )
    route_key = value["route_key"]
    if not isinstance(route_key, str):
        raise ValueError(f"effector {effector_id!r} route_key must be a string")
    joint_name = value.get("joint_name")
    if joint_name is not None and not isinstance(joint_name, str):
        raise ValueError(f"effector {effector_id!r} joint_name must be a string")
    return EffectorSpec(
        effector_id=effector_id,
        kind=cast(EffectorKind, kind),
        route_key=route_key,
        joint_name=joint_name,
        min_opening_m=value.get("min_opening_m"),
        max_opening_m=value.get("max_opening_m"),
        max_effort_n=value.get("max_effort_n"),
    )


def config_from_mapping(data: Mapping[str, Any]) -> EffectorPolicyConfig:
    """Build a validated config from an already-decoded YAML mapping."""
    if not isinstance(data, Mapping):
        raise ValueError("effector policy config must be a mapping")
    missing = sorted({"effectors"} - set(data))
    unexpected = sorted(set(data) - _TOP_LEVEL_FIELDS)
    if missing or unexpected:
        raise ValueError(
            f"config fields differ: missing={missing}, unexpected={unexpected}"
        )
    raw_effectors = data["effectors"]
    if not isinstance(raw_effectors, Mapping) or not raw_effectors:
        raise ValueError("effectors must be a non-empty mapping")
    endpoint_id = data.get("endpoint_id", DEFAULT_ENDPOINT_ID)
    if not isinstance(endpoint_id, str):
        raise ValueError("endpoint_id must be a string")
    effectors: dict[str, EffectorSpec] = {}
    for effector_id, value in raw_effectors.items():
        spec = _effector_from_mapping(effector_id, value)
        effectors[spec.effector_id] = spec
    return EffectorPolicyConfig(effectors=effectors, endpoint_id=endpoint_id)


def load_config(path: str | Path) -> EffectorPolicyConfig:
    """Read and validate one ``effectors.yaml`` file."""
    config_path = Path(path).expanduser()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("effector policy config must be a YAML mapping")
    return config_from_mapping(dict(data))


__all__ = [
    "DEFAULT_ENDPOINT_ID",
    "EFFECTOR_KINDS",
    "EffectorKind",
    "EffectorPolicyConfig",
    "EffectorSpec",
    "config_from_mapping",
    "load_config",
]

"""Forge ToolEndpoint surface for the unified multi-effector policy node.

The module owns exactly three things:

* the ``describe`` Query endpoint that reports configured effector capability;
* the ``set_opening`` Action endpoint that routes one gripper goal per effector;
* the reserved dexterous-hand ``set_posture`` / ``set_joints`` operation slots.

It contains no grasp planning, no trajectory generation and no servo logic. Every
parallel jaw is still executed by its downstream ``gripper_action_controller``; this
node only validates a strongly typed request, routes it to the effector-specific Dora
ports, and translates the controller's terminal ``GripperCommandResult`` back into a
``ToolResult``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

from forge_msgs import (
    GripperCommandFeedback,
    GripperCommandGoal,
    GripperCommandResult,
    JointState,
)
from forge_tool import (
    TOOL_ENDPOINT_PROTOCOL,
    ExecutionPhase,
    ToolAccepted,
    ToolContext,
    ToolControlResponse,
    ToolEndpointDescriptor,
    ToolEndpointError,
    ToolError,
    ToolEvent,
    ToolEventEmitter,
    ToolEventType,
    ToolExecutionKey,
    ToolExecutionStatus,
    ToolOperationDescriptor,
    ToolRequest,
    ToolResult,
    ToolResultResponse,
)

from .config import DEFAULT_ENDPOINT_ID, EffectorPolicyConfig, EffectorSpec

ENDPOINT_ID = DEFAULT_ENDPOINT_ID
DESCRIBE_OPERATION = "describe"
SET_OPENING_OPERATION = "set_opening"
SET_POSTURE_OPERATION = "set_posture"
SET_JOINTS_OPERATION = "set_joints"

#: ``opening_m`` (and ``max_effort_n``) values inside this tolerance of the configured
#: bounds are clamped onto the bound instead of being rejected, so a caller rounding to
#: the physical limit is not punished for a sub-micrometre representation error.
MIN_OPENING_EPSILON_M = 1e-6

_PARALLEL_JAW_OPERATIONS = (DESCRIBE_OPERATION, SET_OPENING_OPERATION)
_DEXTEROUS_HAND_OPERATIONS = (
    DESCRIBE_OPERATION,
    SET_POSTURE_OPERATION,
    SET_JOINTS_OPERATION,
)
_SET_OPENING_REQUIRED = frozenset(("opening_m",))
_SET_OPENING_OPTIONAL = frozenset(("effector_id", "max_effort_n", "max_velocity_mps"))
_POSTURE_REQUIRED = frozenset(("effector_id", "posture_name"))
_POSTURE_OPTIONAL = frozenset(("force_scale",))
_JOINTS_REQUIRED = frozenset(("effector_id", "positions"))
_JOINTS_OPTIONAL = frozenset(("max_effort",))
_DEFAULT_FORCE_SCALE = 1.0

#: The controller reports ``canceled``; accept the British spelling as well because
#: ``goal_status`` is free-form Dora metadata, not a protocol enum.
_CANCELED_STATUSES = frozenset(("canceled", "cancelled"))

GoalSender = Callable[[str, str, GripperCommandGoal], None]
CancelSender = Callable[[str, str], None]
ActivityProbe = Callable[[str], bool]
ShutdownPhase = Literal["TERMINAL_CONFIRMED", "CANCEL_REQUESTED", "OUTCOME_UNKNOWN"]

logger = logging.getLogger(__name__)


def _error(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: Mapping[str, Any] | None = None,
) -> ToolEndpointError:
    return ToolEndpointError(
        ToolError(code=code, message=message, retryable=retryable, details=details or {})
    )


def _number(value: Any, name: str, code: str, *, positive: bool = False) -> float:
    """Validate one finite JSON number, optionally requiring a strictly positive value."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _error(code, f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise _error(code, f"{name} must be finite")
    if positive and result <= 0.0:
        raise _error(code, f"{name} must be positive")
    return result


def _strict(
    arguments: Mapping[str, Any],
    required: frozenset[str],
    optional: frozenset[str],
    code: str,
) -> None:
    """Reject missing and undeclared arguments; this node has no catch-all command."""
    missing = sorted(required - set(arguments))
    unexpected = sorted(set(arguments) - required - optional)
    if missing or unexpected:
        raise _error(
            code,
            f"invalid arguments: missing={missing}, unexpected={unexpected}",
            details={"missing": missing, "unexpected": unexpected},
        )


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats so terminal outputs stay JSON-encodable."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def _finite_or_none(value: float | None) -> float | None:
    """Return ``value`` when it is a finite float, else ``None``."""
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def goal_id_for_key(key: ToolExecutionKey) -> str:
    """Map an execution attempt to a deterministic, bounded controller goal ID."""
    digest = hashlib.sha256(
        f"{key.invocation_id}\0{key.attempt_id}".encode()
    ).hexdigest()
    return f"tool-{digest}"


def supported_operations(spec: EffectorSpec) -> tuple[str, ...]:
    """Return the operations one configured effector kind can serve."""
    if spec.kind == "dexterous_hand":
        return _DEXTEROUS_HAND_OPERATIONS
    return _PARALLEL_JAW_OPERATIONS


def _require_effector(
    config: EffectorPolicyConfig,
    requested: Any,
    code: str = "EFFECTOR_INVALID_GOAL",
) -> EffectorSpec:
    """Resolve one explicitly requested ``effector_id`` or raise a typed error."""
    if not isinstance(requested, str) or not requested.strip():
        raise _error(code, "effector_id must be a non-empty string")
    spec = config.effectors.get(requested)
    if spec is None:
        raise _error(
            "EFFECTOR_UNKNOWN_ID",
            f"unknown effector_id {requested!r}",
            details={"known_effector_ids": sorted(config.effectors)},
        )
    return spec


class MeasuredOpeningCache:
    """Latest measured joint positions, indexed by joint name.

    ``measured_opening_m`` is deliberately advisory: it is the last observed position of
    the configured ``joint_name`` and never participates in goal validation.
    """

    __slots__ = ("_positions",)

    def __init__(self) -> None:
        self._positions: Mapping[str, float] = {}

    def update(self, state: JointState) -> None:
        """Replace the cache with one complete ``JointState`` sample."""
        positions: dict[str, float] = {}
        for name, position in zip(state.name, state.position, strict=False):
            number = float(position)
            if math.isfinite(number):
                positions[name] = number
        self._positions = positions

    def measured(self, spec: EffectorSpec) -> float | None:
        """Return this effector's measured opening, or ``None`` when unobserved."""
        if spec.joint_name is None:
            return None
        return self._positions.get(spec.joint_name)


@dataclass(frozen=True, slots=True)
class EffectorShutdown:
    """Best-effort shutdown state for one active effector goal.

    Cancellation admission is not terminal confirmation: only ``TERMINAL_CONFIRMED``
    claims that the controller's result is already authoritative.
    """

    effector_id: str
    goal_id: str
    phase: ShutdownPhase
    cancel_requested: bool


@dataclass(frozen=True, slots=True)
class ShutdownOutcome:
    """Aggregate shutdown state across every effector that was still active."""

    entries: tuple[EffectorShutdown, ...] = ()

    @property
    def active_goal_ids(self) -> tuple[str, ...]:
        """Return the goal IDs that were active when shutdown began."""
        return tuple(entry.goal_id for entry in self.entries)

    @property
    def ambiguous(self) -> bool:
        """Report whether any active goal lacks authoritative terminal confirmation."""
        return any(entry.phase != "TERMINAL_CONFIRMED" for entry in self.entries)


class EffectorDescribeQuery:
    """Query endpoint reporting the configured effector inventory and live openings."""

    __slots__ = ("_config", "_epoch_ms", "_is_active", "_measured")

    def __init__(
        self,
        config: EffectorPolicyConfig,
        measured: MeasuredOpeningCache | None = None,
        *,
        is_active: ActivityProbe | None = None,
        epoch_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
    ) -> None:
        self._config = config
        self._measured = measured or MeasuredOpeningCache()
        self._is_active = is_active or (lambda effector_id: False)
        self._epoch_ms = epoch_ms

    async def query(self, request: ToolRequest, context: ToolContext) -> ToolResult:
        """Describe every effector, or exactly one when ``effector_id`` is given."""
        if context.deadline_ms is not None and self._epoch_ms() >= context.deadline_ms:
            raise _error(
                "FORGE_DEADLINE_EXCEEDED",
                "the Tool invocation deadline has expired",
            )
        arguments = request.arguments
        unexpected = sorted(set(arguments) - {"effector_id"})
        if unexpected:
            raise _error(
                "EFFECTOR_INVALID_ARGUMENT",
                f"describe accepts at most effector_id: unexpected={unexpected}",
                details={"unexpected": unexpected},
            )
        requested_id = arguments.get("effector_id")
        if requested_id is not None:
            selected = (
                _require_effector(
                    self._config, requested_id, "EFFECTOR_INVALID_ARGUMENT"
                ),
            )
        else:
            selected = tuple(self._config.effectors.values())
        return ToolResult(
            status="succeeded",
            outputs={
                "effectors": {
                    spec.effector_id: self._describe(spec) for spec in selected
                }
            },
        )

    def _describe(self, spec: EffectorSpec) -> dict[str, Any]:
        return {
            "kind": spec.kind,
            "min_opening_m": spec.min_opening_m,
            "max_opening_m": spec.max_opening_m,
            "max_effort_n": spec.max_effort_n,
            "measured_opening_m": self._measured.measured(spec),
            "active": bool(self._is_active(spec.effector_id)),
            "supported_operations": list(supported_operations(spec)),
        }


@dataclass(slots=True)
class _Execution:
    key: ToolExecutionKey
    effector_id: str
    goal_id: str
    arguments_json: str
    emitter: ToolEventEmitter
    phase: str = "accepted"
    result: ToolResult | None = None


class EffectorActionEndpoint:
    """``set_opening`` Action adapter with one independent concurrency slot per effector.

    Two different effectors may execute simultaneously; a second goal for an effector
    that is already executing is rejected with ``RESOURCE_BUSY`` (retryable). Retrying
    one ``ToolExecutionKey`` with identical arguments is idempotent and never resends.
    """

    __slots__ = (
        "_accepting",
        "_active_by_effector",
        "_by_goal_id",
        "_config",
        "_epoch_ms",
        "_executions",
        "_result_cache_size",
        "_send_cancel",
        "_send_goal",
    )

    def __init__(
        self,
        config: EffectorPolicyConfig,
        send_goal: GoalSender,
        send_cancel: CancelSender,
        *,
        result_cache_size: int = 128,
        epoch_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
    ) -> None:
        if result_cache_size < 1:
            raise ValueError("result_cache_size must be positive")
        self._config = config
        self._send_goal = send_goal
        self._send_cancel = send_cancel
        self._result_cache_size = result_cache_size
        self._epoch_ms = epoch_ms
        self._executions: OrderedDict[ToolExecutionKey, _Execution] = OrderedDict()
        self._by_goal_id: dict[str, ToolExecutionKey] = {}
        self._active_by_effector: dict[str, ToolExecutionKey] = {}
        self._accepting = True

    @property
    def active_effector_ids(self) -> tuple[str, ...]:
        """Return effectors that currently hold an execution slot."""
        return tuple(self._active_by_effector)

    def is_active(self, effector_id: str) -> bool:
        """Report whether one effector currently has an active execution."""
        return effector_id in self._active_by_effector

    def effector_for_goal(self, goal_id: str) -> str | None:
        """Return the effector that owns one controller goal ID, if it is retained."""
        key = self._by_goal_id.get(goal_id)
        if key is None:
            return None
        execution = self._executions.get(key)
        return None if execution is None else execution.effector_id

    async def start(
        self,
        request: ToolRequest,
        context: ToolContext,
        events: ToolEventEmitter,
    ) -> ToolAccepted:
        if context.operation != SET_OPENING_OPERATION:
            raise _error(
                "FORGE_PROTOCOL_UNKNOWN_OPERATION",
                f"unknown operation {context.operation!r}",
            )
        if not self._accepting:
            raise _error(
                "FORGE_ENDPOINT_STOPPING",
                "effector Action endpoint is shutting down and no longer accepts goals",
                retryable=True,
            )
        if context.deadline_ms is not None and self._epoch_ms() >= context.deadline_ms:
            raise _error(
                "FORGE_DEADLINE_EXCEEDED",
                "the Tool invocation deadline has expired",
            )

        key = context.execution_key
        arguments_json = json.dumps(request.arguments, sort_keys=True, separators=(",", ":"))
        existing = self._executions.get(key)
        if existing is not None:
            if existing.arguments_json != arguments_json:
                raise _error(
                    "FORGE_EXECUTION_CONFLICT",
                    "execution key was already used with different action arguments",
                )
            return ToolAccepted(
                details={
                    "goal_id": existing.goal_id,
                    "effector_id": existing.effector_id,
                    "idempotent": True,
                }
            )

        goal, spec = self._goal(request.arguments)
        active = self._active_by_effector.get(spec.effector_id)
        if active is not None:
            raise _error(
                "RESOURCE_BUSY",
                f"effector {spec.effector_id!r} already has an active goal",
                retryable=True,
                details={
                    "effector_id": spec.effector_id,
                    "goal_id": self._executions[active].goal_id,
                },
            )

        goal_id = goal_id_for_key(key)
        execution = _Execution(key, spec.effector_id, goal_id, arguments_json, events)
        self._executions[key] = execution
        self._by_goal_id[goal_id] = key
        self._active_by_effector[spec.effector_id] = key
        try:
            self._send_goal(spec.effector_id, goal_id, goal)
        except Exception:
            self._executions.pop(key, None)
            self._by_goal_id.pop(goal_id, None)
            self._active_by_effector.pop(spec.effector_id, None)
            raise
        execution.phase = "running"
        return ToolAccepted(
            details={
                "goal_id": goal_id,
                "effector_id": spec.effector_id,
                "idempotent": False,
            }
        )

    async def cancel(
        self, key: ToolExecutionKey, reason: str | None = None
    ) -> ToolControlResponse:
        execution = self._executions.get(key)
        if execution is None:
            return ToolControlResponse(
                command="cancel",
                status="rejected",
                error=ToolError(
                    code="FORGE_EXECUTION_NOT_FOUND",
                    message="execution key is unknown",
                ),
            )
        if execution.result is not None:
            return ToolControlResponse(command="cancel", status="terminal")
        if execution.phase != "stopping":
            self._send_cancel(execution.effector_id, execution.goal_id)
            execution.phase = "stopping"
        return ToolControlResponse(
            command="cancel",
            status="accepted",
            details={
                "goal_id": execution.goal_id,
                "effector_id": execution.effector_id,
                "reason": reason,
            },
        )

    async def status(self, key: ToolExecutionKey) -> ToolExecutionStatus:
        execution = self._executions.get(key)
        if execution is None:
            return ToolExecutionStatus(
                phase="unknown",
                error=ToolError(
                    code="FORGE_EXECUTION_NOT_FOUND",
                    message="execution key is unknown or its result expired",
                ),
            )
        return ToolExecutionStatus(
            phase=cast(ExecutionPhase, execution.phase),
            error=(
                execution.result.error
                if execution.phase in ("failed", "unknown") and execution.result is not None
                else None
            ),
            details={
                "goal_id": execution.goal_id,
                "effector_id": execution.effector_id,
                "operation": SET_OPENING_OPERATION,
            },
        )

    async def result(self, key: ToolExecutionKey) -> ToolResultResponse:
        execution = self._executions.get(key)
        if execution is None:
            return ToolResultResponse(status="not_found")
        if execution.result is None:
            return ToolResultResponse(status="pending")
        return ToolResultResponse(status="available", result=execution.result)

    async def handle_feedback(self, goal_id: str, feedback: GripperCommandFeedback) -> None:
        execution = self._execution_for_goal(goal_id)
        if execution is None or execution.result is not None:
            return
        try:
            await execution.emitter.emit(
                ToolEvent(
                    type="progress",
                    data={
                        "goal_id": goal_id,
                        "effector_id": execution.effector_id,
                        **_json_safe(feedback.model_dump(mode="json")),
                    },
                )
            )
        except Exception:
            logger.exception("failed to emit advisory effector progress event")

    async def handle_result(
        self,
        goal_id: str,
        result: GripperCommandResult,
        goal_status: str,
    ) -> None:
        execution = self._execution_for_goal(goal_id)
        if execution is None or execution.result is not None:
            return
        # ``goal_status`` arrives as free-form Dora metadata; match it case-insensitively
        # so a controller that reports "SUCCEEDED" is not misread as a failure.
        status = goal_status.strip().lower()
        outputs = _json_safe(
            {
                "goal_id": goal_id,
                "effector_id": execution.effector_id,
                "measured_opening_m": _finite_or_none(result.position),
                "stalled": bool(result.stalled),
                "reached_goal": bool(result.reached_goal),
                "effort": _finite_or_none(result.effort),
                "terminal_status": status,
                "gripper_result": result.model_dump(mode="json"),
            }
        )
        code = result.error_code
        if status == "succeeded" and code == "SUCCESS":
            execution.phase = "completed"
            execution.result = ToolResult(status="succeeded", outputs=outputs)
            event_type = "executor_completed"
        elif status in _CANCELED_STATUSES or code == "CANCELED":
            execution.phase = "cancelled"
            execution.result = ToolResult(status="cancelled", outputs=outputs)
            event_type = "cancelled"
        else:
            error = ToolError(
                code=code,
                message=result.message or f"gripper controller reported {code}",
                retryable=code == "BUSY",
            )
            execution.phase = "failed"
            execution.result = ToolResult(status="failed", outputs=outputs, error=error)
            event_type = "executor_failed"
        if self._active_by_effector.get(execution.effector_id) == execution.key:
            self._active_by_effector.pop(execution.effector_id, None)
        try:
            await execution.emitter.emit(
                ToolEvent(
                    type=cast(ToolEventType, event_type),
                    data={
                        "goal_id": goal_id,
                        "effector_id": execution.effector_id,
                        "error_code": code,
                    },
                )
            )
        except Exception:
            logger.exception("failed to emit advisory effector terminal event")
        self._executions.move_to_end(execution.key)
        self._trim_cache()

    def begin_shutdown(self) -> ShutdownOutcome:
        """Stop admission and request cancellation without claiming completion."""
        self._accepting = False
        entries: list[EffectorShutdown] = []
        for effector_id, key in sorted(self._active_by_effector.items()):
            execution = self._executions.get(key)
            if execution is None:
                continue
            if execution.result is not None:
                entries.append(
                    EffectorShutdown(
                        effector_id, execution.goal_id, "TERMINAL_CONFIRMED", False
                    )
                )
                continue
            if execution.phase == "stopping":
                entries.append(
                    EffectorShutdown(
                        effector_id, execution.goal_id, "CANCEL_REQUESTED", True
                    )
                )
                continue
            try:
                self._send_cancel(effector_id, execution.goal_id)
            except Exception:
                logger.exception(
                    "failed to request cancellation during effector endpoint shutdown"
                )
                entries.append(
                    EffectorShutdown(
                        effector_id, execution.goal_id, "OUTCOME_UNKNOWN", False
                    )
                )
                continue
            execution.phase = "stopping"
            entries.append(
                EffectorShutdown(effector_id, execution.goal_id, "CANCEL_REQUESTED", True)
            )
        return ShutdownOutcome(tuple(entries))

    def _goal(
        self, arguments: Mapping[str, Any]
    ) -> tuple[GripperCommandGoal, EffectorSpec]:
        """Validate one ``set_opening`` request and resolve its effector."""
        _strict(
            arguments,
            _SET_OPENING_REQUIRED,
            _SET_OPENING_OPTIONAL,
            "EFFECTOR_INVALID_GOAL",
        )
        spec = self._resolve_effector(arguments.get("effector_id"))
        if spec.kind != "parallel_jaw":
            raise _error(
                "EFFECTOR_UNSUPPORTED_OPERATION",
                f"effector {spec.effector_id!r} is kind {spec.kind!r}; "
                f"{SET_OPENING_OPERATION} requires 'parallel_jaw'",
                details={"effector_id": spec.effector_id, "kind": spec.kind},
            )
        opening = _number(
            arguments["opening_m"], "opening_m", "EFFECTOR_INVALID_GOAL"
        )
        bounds = spec.opening_bounds
        if bounds is None:  # pragma: no cover - parallel_jaw always declares bounds
            raise _error(
                "EFFECTOR_UNSUPPORTED_OPERATION",
                f"effector {spec.effector_id!r} declares no opening bounds",
            )
        lower, upper = bounds
        if opening < lower - MIN_OPENING_EPSILON_M or opening > upper + MIN_OPENING_EPSILON_M:
            raise _error(
                "EFFECTOR_OUT_OF_RANGE",
                f"opening_m {opening} is outside the configured bounds "
                f"[{lower}, {upper}] for effector {spec.effector_id!r}",
                details={
                    "effector_id": spec.effector_id,
                    "opening_m": opening,
                    "min_opening_m": lower,
                    "max_opening_m": upper,
                },
            )
        clamped = min(max(opening, lower), upper)

        effort: float | None = None
        if arguments.get("max_effort_n") is not None:
            effort = _number(
                arguments["max_effort_n"],
                "max_effort_n",
                "EFFECTOR_INVALID_GOAL",
                positive=True,
            )
            limit = spec.max_effort_n
            if limit is not None and effort > limit + MIN_OPENING_EPSILON_M:
                raise _error(
                    "EFFECTOR_OUT_OF_RANGE",
                    f"max_effort_n {effort} exceeds the configured limit {limit} for "
                    f"effector {spec.effector_id!r}",
                    details={
                        "effector_id": spec.effector_id,
                        "max_effort_n": effort,
                        "limit_n": limit,
                    },
                )
            if limit is not None:
                effort = min(effort, limit)

        velocity: float | None = None
        if arguments.get("max_velocity_mps") is not None:
            velocity = _number(
                arguments["max_velocity_mps"],
                "max_velocity_mps",
                "EFFECTOR_INVALID_GOAL",
                positive=True,
            )

        return (
            GripperCommandGoal(
                position=clamped, max_velocity=velocity, max_effort=effort
            ),
            spec,
        )

    def _resolve_effector(self, requested: Any) -> EffectorSpec:
        """Resolve the target effector, defaulting only for a sole parallel jaw."""
        if requested is not None:
            return _require_effector(self._config, requested)
        parallel = self._config.parallel_jaw_effectors
        if len(parallel) == 1:
            return parallel[0]
        if not parallel:
            raise _error(
                "EFFECTOR_UNSUPPORTED_OPERATION",
                "no 'parallel_jaw' effector is configured",
            )
        raise _error(
            "EFFECTOR_INVALID_GOAL",
            "effector_id is required when multiple 'parallel_jaw' effectors are "
            "configured",
            details={"candidates": [spec.effector_id for spec in parallel]},
        )

    def _execution_for_goal(self, goal_id: str) -> _Execution | None:
        key = self._by_goal_id.get(goal_id)
        return None if key is None else self._executions.get(key)

    def _trim_cache(self) -> None:
        terminal = sum(item.result is not None for item in self._executions.values())
        while terminal > self._result_cache_size:
            key, execution = next(
                (key, item) for key, item in self._executions.items() if item.result is not None
            )
            self._executions.pop(key)
            self._by_goal_id.pop(execution.goal_id, None)
            terminal -= 1


class ReservedDexterousOperation:
    """Reserved Action slot for one dexterous-hand operation.

    Exposes ``set_posture`` / ``set_joints`` so that a Tool schema can bind them
    before any hand hardware exists. Arguments are validated with the same strictness as
    ``set_opening`` and every admitted call is then rejected with
    ``EFFECTOR_UNSUPPORTED_OPERATION``: no hand transport, and therefore no admission,
    is implemented yet. A future hand driver replaces this object in the runner's
    operation mapping; no other change is required.
    """

    __slots__ = ("_config", "_operation")

    def __init__(self, operation: str, config: EffectorPolicyConfig) -> None:
        if operation not in (SET_POSTURE_OPERATION, SET_JOINTS_OPERATION):
            raise ValueError(f"unsupported dexterous operation {operation!r}")
        self._operation = operation
        self._config = config

    async def start(
        self,
        request: ToolRequest,
        context: ToolContext,
        events: ToolEventEmitter,
    ) -> ToolAccepted:
        self._validate(request.arguments)
        raise _error(
            "EFFECTOR_UNSUPPORTED_OPERATION",
            f"{self._operation!r} is a reserved dexterous-hand operation: no hand "
            "driver is configured",
            details={"operation": self._operation},
        )

    async def cancel(
        self, key: ToolExecutionKey, reason: str | None = None
    ) -> ToolControlResponse:
        return ToolControlResponse(
            command="cancel",
            status="rejected",
            error=ToolError(
                code="FORGE_EXECUTION_NOT_FOUND",
                message="the reserved dexterous-hand operation admits no execution",
            ),
        )

    async def status(self, key: ToolExecutionKey) -> ToolExecutionStatus:
        return ToolExecutionStatus(
            phase="unknown",
            error=ToolError(
                code="FORGE_EXECUTION_NOT_FOUND",
                message="the reserved dexterous-hand operation admits no execution",
            ),
        )

    async def result(self, key: ToolExecutionKey) -> ToolResultResponse:
        return ToolResultResponse(status="not_found")

    def _validate(self, arguments: Mapping[str, Any]) -> EffectorSpec:
        if self._operation == SET_POSTURE_OPERATION:
            _strict(
                arguments,
                _POSTURE_REQUIRED,
                _POSTURE_OPTIONAL,
                "EFFECTOR_INVALID_GOAL",
            )
            spec = _require_effector(self._config, arguments.get("effector_id"))
            self._require_hand(spec)
            posture_name = arguments["posture_name"]
            if not isinstance(posture_name, str) or not posture_name.strip():
                raise _error(
                    "EFFECTOR_INVALID_GOAL", "posture_name must be a non-empty string"
                )
            _number(
                arguments.get("force_scale", _DEFAULT_FORCE_SCALE),
                "force_scale",
                "EFFECTOR_INVALID_GOAL",
                positive=True,
            )
            return spec

        _strict(arguments, _JOINTS_REQUIRED, _JOINTS_OPTIONAL, "EFFECTOR_INVALID_GOAL")
        spec = _require_effector(self._config, arguments.get("effector_id"))
        self._require_hand(spec)
        positions = arguments["positions"]
        if not isinstance(positions, list) or not positions:
            raise _error(
                "EFFECTOR_INVALID_GOAL",
                "positions must be a non-empty array of numbers",
            )
        for index, position in enumerate(positions):
            _number(
                position,
                f"positions[{index}]",
                "EFFECTOR_INVALID_GOAL",
            )
        if arguments.get("max_effort") is not None:
            _number(
                arguments["max_effort"],
                "max_effort",
                "EFFECTOR_INVALID_GOAL",
                positive=True,
            )
        return spec

    def _require_hand(self, spec: EffectorSpec) -> None:
        if spec.kind != "dexterous_hand":
            raise _error(
                "EFFECTOR_UNSUPPORTED_OPERATION",
                f"effector {spec.effector_id!r} is kind {spec.kind!r}; "
                f"{self._operation} requires 'dexterous_hand'",
                details={"effector_id": spec.effector_id, "kind": spec.kind},
            )


def build_descriptor(config: EffectorPolicyConfig) -> ToolEndpointDescriptor:
    """Build the endpoint descriptor for one effector inventory.

    ``set_opening`` is declared only when at least one configured effector is a
    ``parallel_jaw``, and ``set_posture`` / ``set_joints`` are declared only when at least
    one configured effector is a ``dexterous_hand``.
    """
    operations = [
        ToolOperationDescriptor(
            name=DESCRIBE_OPERATION,
            semantics="query",
            max_concurrency=1,
        ),
    ]
    if config.parallel_jaw_effectors:
        operations.append(
            ToolOperationDescriptor(
                name=SET_OPENING_OPERATION,
                semantics="action",
                cancellable=True,
                status_supported=True,
                max_concurrency=len(config.parallel_jaw_effectors),
            )
        )
    if config.has_dexterous_hand:
        hand_concurrency = max(1, len(config.dexterous_hand_effectors))
        for name in (SET_POSTURE_OPERATION, SET_JOINTS_OPERATION):
            operations.append(
                ToolOperationDescriptor(
                    name=name,
                    semantics="action",
                    cancellable=True,
                    status_supported=True,
                    max_concurrency=hand_concurrency,
                )
            )
    return ToolEndpointDescriptor(
        protocol_version=TOOL_ENDPOINT_PROTOCOL,
        endpoint_id=config.endpoint_id,
        operations=tuple(operations),
    )


__all__ = [
    "DESCRIBE_OPERATION",
    "ENDPOINT_ID",
    "MIN_OPENING_EPSILON_M",
    "SET_JOINTS_OPERATION",
    "SET_OPENING_OPERATION",
    "SET_POSTURE_OPERATION",
    "ActivityProbe",
    "CancelSender",
    "EffectorActionEndpoint",
    "EffectorDescribeQuery",
    "EffectorShutdown",
    "GoalSender",
    "MeasuredOpeningCache",
    "ReservedDexterousOperation",
    "ShutdownOutcome",
    "ShutdownPhase",
    "build_descriptor",
    "goal_id_for_key",
    "supported_operations",
]

# Effector Action Policy Node

[English](README.md) | [简体中文](README_zh.md)

Standalone Dora policy Node that owns the unified Forge ToolEndpoint
`effector.controller` for every end effector of one robot: it answers `describe` about
the configured inventory and routes a typed `set_opening` goal to the matching
`forge_msgs.GripperCommand` controller. Dexterous-hand `set_posture` / `set_joints`
operation slots are declared when configured and reserved for a future hand driver.

One Node manages `right_gripper`, `left_gripper`, or any heterogeneous combination of
jaws (for example `0.105 m` alongside `0.08 m`) and hands without conflicting bounds in a
shared Gateway schema.

## Node interfaces and wiring

Route Tool calls to the selected end effector. A parallel jaw receives opening goals through its controller. The configured hand operations are reserved and reject execution.

| Entry point | Inputs | Outputs | Typical upstream | Typical downstream |
| --- | --- | --- | --- | --- |
| `effector-action-policy` | `tick`, `tool_in`, `joint_state`, `gripper_feedback[/<route>]`, `gripper_result[/<route>]` | `tool_out`, `gripper_goal[/<route>]`, `gripper_cancel[/<route>]` | gateway / controller / robot | gateway / controller |

Declared commands · [pyproject.toml](pyproject.toml) (`effector-action-policy`)

Port definitions · [config.py](src/effector_action_policy_node/config.py) · [endpoint.py](src/effector_action_policy_node/endpoint.py) · [runner.py](src/effector_action_policy_node/runner.py)

### Endpoints and Tool bindings

The provider announces its descriptor over `tool_out` and receives Gateway messages on `tool_in`. Public Tool IDs come from `tools.specs` in the deployment profile.

| Endpoint | Operation | Semantics | What it does |
| --- | --- | --- | --- |
| `effector.controller` | `describe` | Query | List configured end effectors and their capabilities. |
| `effector.controller` | `set_opening` | Action | Set the parallel-jaw opening through its controller. |
| `effector.controller` | `set_posture` | Action | Reserved for a configured dexterous hand. |
| `effector.controller` | `set_joints` | Action | Reserved for a configured dexterous hand. |

Descriptor and registration · [endpoint.py](src/effector_action_policy_node/endpoint.py) · [endpoint_lease.py](src/effector_action_policy_node/endpoint_lease.py) · [runner.py](src/effector_action_policy_node/runner.py)

### Version lines

| Branch | Runtime family | Source for this line |
| --- | --- | --- |
| `master` | Forge 2.x | [pyproject.toml](pyproject.toml) · [interface](src/effector_action_policy_node/endpoint.py) |

## Node, Endpoint and Tool API

| Item | Current implementation |
| --- | --- |
| Production Nodes | 1: `effector_action_policy`; source command `effector-action-policy --config <effectors.yaml>`, packaged entrypoint `dist/effector_action_policy` |
| Tool integration | Dora `ToolMessage` provider; caller-facing access through Gateway |
| Direct HTTP Tool API | 0; this Node does not listen on HTTP; Gateway owns the invocation URL |
| Endpoints | 1: `effector.controller` (`endpoint_id` is configurable) |
| Operations | 2 for `parallel_jaw`-only inventories: `describe` (Query) and `set_opening` (Action, cancellable, status supported, `max_concurrency = number of parallel jaws`); 4 when a `dexterous_hand` effector is configured, adding the reserved `set_posture` / `set_joints` Action slots |
| Gateway Tools | Deployment-defined in `tools.specs` (for example one Tool per gripper) |

| Tool ID (Skill configuration) | Endpoint / operation | Provider Node |
| --- | --- | --- |
| deployment-defined | `effector.controller / describe` | `effector_action_policy` |
| deployment-defined, e.g. `effector.set_opening` | `effector.controller / set_opening` | `effector_action_policy` |

The Node translates one Tool invocation into `GripperCommandGoal`, then translates downstream
feedback/results into Tool events and results. It neither executes a controller nor runs a
learned model.

```text
Gateway -> effector_action_policy -> gripper_goal/right -> right_gac -> robot_router
                                  -> gripper_goal/left  -> left_gac  -> robot_router
                 <- gripper_feedback/<route>, gripper_result/<route>, joint_state <-
```

`gripper_action_controller` belongs to `operator-controls`. It
generates joint-position commands and monitors arrival, stall, timeout and cancellation; it does
not provide a ToolEndpoint itself.

Implementation: [configuration](src/effector_action_policy_node/config.py),
[descriptor, `describe` and `set_opening`](src/effector_action_policy_node/endpoint.py),
[Dora runner](src/effector_action_policy_node/runner.py).

Compatibility: current dependency declarations are `dora-rs>=1.0.1,<2`, `forge-msgs>=2.1.0,<3`,
`forge-tool[dora]>=2.0.0,<3`, `pyarrow>=15` and `pyyaml>=6.0`. See [pyproject.toml](pyproject.toml).
The Tool protocol implementation comes from the official `forge-tool[dora]` distribution. These
declarations do not guarantee cross-version interoperability; also check the build revision and
Skill lock when using artifacts.

Changes to Node entrypoints, Endpoints or Tool APIs must update this section and the associated
configuration/contracts. Follow the [Node README contract](https://github.com/PhyAgentOS/forge/blob/master/CONTRIBUTING.md#node-readme-contract).

## Configuration

The Node is started with `--config <effectors.yaml>`; see [config.example.yaml](config.example.yaml)
for a fully annotated configuration template.

```yaml
endpoint_id: effector.controller
effectors:
  right_gripper:
    kind: parallel_jaw          # "parallel_jaw" | "dexterous_hand"
    route_key: right            # routes to gripper_goal/right, gripper_cancel/right, ...
    joint_name: right_gripper   # optional joint name in joint_state for measured_opening_m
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
```

* `endpoint_id` defaults to `effector.controller`.
* `route_key` may be empty for a single-effector deployment; the Dora ports then stay
  un-suffixed (`gripper_goal`, `gripper_cancel`, `gripper_feedback`, `gripper_result`).
  A non-empty `route_key` must match `[a-z][a-z0-9_]*` and is unique per inventory.
* `min_opening_m` / `max_opening_m` / `max_effort_n` are mandatory for `parallel_jaw` and optional
  for `dexterous_hand`. These declare and enforce each effector's physical bounds directly in
  this policy node without hard-coding machine limits in downstream Gateway schemas.
* `joint_name` is optional and only feeds the advisory `measured_opening_m` field of `describe`.

## Contract

**`describe` (Query)** accepts `{}`, `{"effector_id": null}`, or `{"effector_id": "<id>"}` and returns:

```json
{"effectors": {"right_gripper": {
  "kind": "parallel_jaw", "min_opening_m": 0.0, "max_opening_m": 0.105,
  "max_effort_n": 20.0, "measured_opening_m": 0.032, "active": false,
  "supported_operations": ["describe", "set_opening"]}}}
```

`measured_opening_m` is the last observed position of the configured `joint_name` in
`joint_state`, or `null` when the joint is not configured or not yet observed. `active` reports
whether that effector currently holds an execution slot.

**`set_opening` (Action)** accepts exactly
`{"effector_id": str | null, "opening_m": float, "max_effort_n": float | null, "max_velocity_mps": float | null}`.

* `effector_id` may be omitted (or `null`) only when exactly one `parallel_jaw` effector is configured.
* `opening_m` outside `[min_opening_m - 1e-6, max_opening_m + 1e-6]` is rejected with
  `EFFECTOR_OUT_OF_RANGE` (not retryable); a value inside that epsilon is clamped onto the bound.
  When `max_effort_n` is supplied, values exceeding the configured `max_effort_n + 1e-6` are
  likewise rejected with `EFFECTOR_OUT_OF_RANGE`.
* Effectors execute independently: `right_gripper` and `left_gripper` may run at the same time.
  A second goal for an **already active** effector is rejected with `RESOURCE_BUSY`
  (retryable).
* Retrying one `ToolExecutionKey` with identical arguments is idempotent and never resends;
  reusing it with different arguments returns `FORGE_EXECUTION_CONFLICT`.
* A terminal `GripperCommandResult` with `goal_status=succeeded` and `error_code=SUCCESS` is a
  success **even when `stalled=true` and `reached_goal=false`** (object-contact stall with
  `allow_stalling` in the controller). The result reports `measured_opening_m`, `stalled`,
  `reached_goal`, `effort`, `terminal_status` and the raw `gripper_result`.
* `goal_status=canceled` (or `error_code=CANCELED`) yields `status="cancelled"`; any other
  terminal status yields `status="failed"` carrying the controller's `error_code`. Because
  `goal_status` is free-form Dora metadata, it is matched case-insensitively and reported
  normalized in `terminal_status`.

Errors: `EFFECTOR_UNKNOWN_ID`, `EFFECTOR_UNSUPPORTED_OPERATION`, `EFFECTOR_INVALID_GOAL`,
`EFFECTOR_INVALID_ARGUMENT`, `EFFECTOR_OUT_OF_RANGE`, `RESOURCE_BUSY`, plus the Forge protocol
codes `FORGE_EXECUTION_CONFLICT`, `FORGE_ENDPOINT_STOPPING`, `FORGE_DEADLINE_EXCEEDED`,
`FORGE_PROTOCOL_UNKNOWN_OPERATION` and `FORGE_EXECUTION_NOT_FOUND`.

`set_posture(effector_id, posture_name, force_scale=1.0)` and
`set_joints(effector_id, positions, max_effort=None)` are declared **only** when at least one
effector has `kind: dexterous_hand`. Their arguments are validated with the same strictness, and
because no hand transport exists yet every admitted call is rejected with
`EFFECTOR_UNSUPPORTED_OPERATION`; a future hand driver replaces the reserved slot in the runner's
operation mapping. There is no untyped catch-all command: unknown arguments are rejected, never
forwarded.

## Install and run

```bash
uv sync
uv run effector-action-policy --config config.example.yaml
```

## Dora ports

Inputs:

* `tick`: drives Endpoint lease registration and renewal.
* `tool_in`: Forge `ToolMessage`, including registry responses and Action control requests.
* `joint_state`: `forge_msgs.JointState` used only for `describe.measured_opening_m`.
* `gripper_feedback/<route_key>` (or `gripper_feedback` when `route_key` is empty):
  `forge_msgs.GripperCommandFeedback`, with `goal_id` in metadata.
* `gripper_result/<route_key>` (or `gripper_result` when `route_key` is empty):
  `forge_msgs.GripperCommandResult`, with `goal_id` and `goal_status` in metadata.

Outputs:

* `tool_out`: registration, unregistration, Action/Query responses, status, results and `ToolEvent`.
* `gripper_goal/<route_key>` (or `gripper_goal`): `forge_msgs.GripperCommandGoal`, with `goal_id`
  in metadata.
* `gripper_cancel/<route_key>` (or `gripper_cancel`): boolean trigger, with `goal_id` in metadata.

The runner composes Forge's public `ToolEndpointHandler`, `DoraToolEndpointBinding` and
`EndpointLease`; it does not implement its own Tool Wire dispatch. A feedback or result arriving
on a route that belongs to a different effector is dropped with a warning instead of being
attributed to the wrong jaw. Shutdown (`STOP`, `ERROR`, or event-stream EOF) stops accepting new
goals, requests cancellation for every active effector, unregisters the lease on a best-effort
basis, and closes the async runner. Accepted cancellation is not a controller-confirmed terminal
state, so a shutdown with an active goal is explicitly reported as ambiguous (`OUTCOME_UNKNOWN`)
rather than as completion.

## Test and build

```bash
uv run pytest
uv run ruff check .
./scripts/build_pyinstaller.sh
```

The PyInstaller single-file output is `dist/effector_action_policy`.

## Development

```bash
uv sync --all-groups
uv run pytest
uv run ruff check .
```

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

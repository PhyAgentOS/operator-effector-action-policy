# Security policy

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Use GitHub's private
vulnerability reporting for `PhyAgentOS/operator-effector-action-policy`.
Include affected versions, reproduction steps, impact, and any suggested
mitigation.

## Deployment boundary

The Effector Action Policy Node is a command-line Dora Tool/Action policy node
exposing the unified Forge ToolEndpoint `effector.controller` (`describe` Query
and `set_opening` Action, plus reserved dexterous-hand operation slots when
configured). It performs no authentication and routes validated effector goals
to downstream `GripperCommand` controllers.

- Run policy nodes only on trusted hosts within an isolated robot network.
- This node enforces per-effector `min_opening_m`, `max_opening_m`, and
  `max_effort_n` declared in its YAML configuration: goals outside those bounds
  (beyond a `1e-6` rounding epsilon) are rejected with `EFFECTOR_OUT_OF_RANGE`,
  and undeclared or malformed arguments are strictly rejected. Hardware servo
  execution, force limiting, and stall handling remain the responsibility of
  the downstream controller and actuator firmware.
- Shutdown stops admitting new goals and requests cancellation for all active
  effectors, but cancellation admission does not guarantee a controller-confirmed
  terminal state; treat shutdown of an active goal as ambiguous
  (`OUTCOME_UNKNOWN`) and require an operator-accessible emergency stop near
  the robot.
- Do not expose policy processes, Dora ports, or configuration files to
  untrusted networks.

Security fixes are supported on the latest released version.

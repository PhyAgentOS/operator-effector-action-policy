# 统一末端动作策略节点

[English](README.md) | [简体中文](README_zh.md)

独立 Dora 策略节点，独占同一台机器人所有末端的统一 Forge ToolEndpoint
`effector.controller`：对外回答 `describe` 能力自省，并把强类型 `set_opening` 目标路由到对应的
`forge_msgs.GripperCommand` 控制器。配置灵巧手时会声明预留的 `set_posture` / `set_joints`
operation 槽位，待后续灵巧手驱动接入后启用。

单个节点即可统一管理 `right_gripper`、`left_gripper` 或任意异构夹爪组合（例如 `0.105 m` 与
`0.08 m` 并存）及未来灵巧手，避免不同物理行程在共享 Gateway schema 中冲突。

## 节点接口与接线

按目标末端执行器路由 Tool 请求。平行夹爪的开度目标会发给对应控制器，灵巧手的预留操作会拒绝执行。

| 运行入口 | 输入 | 输出 | 常见上游类型 | 常见下游类型 |
| --- | --- | --- | --- | --- |
| `effector-action-policy` | `tick`, `tool_in`, `joint_state`, `gripper_feedback[/<route>]`, `gripper_result[/<route>]` | `tool_out`, `gripper_goal[/<route>]`, `gripper_cancel[/<route>]` | Gateway / 控制器 / 机器人 | Gateway / 控制器 |

命令定义 · [pyproject.toml](pyproject.toml) (`effector-action-policy`)

端口定义 · [config.py](src/effector_action_policy_node/config.py) · [endpoint.py](src/effector_action_policy_node/endpoint.py) · [runner.py](src/effector_action_policy_node/runner.py)

### Endpoint 注册与 Tool 映射

提供节点通过 `tool_out` 通告描述符，从 `tool_in` 接收 Gateway 消息。对外 Tool ID 由部署 profile 的 `tools.specs` 配置。

| Endpoint | Operation | 语义 | 功能 |
| --- | --- | --- | --- |
| `effector.controller` | `describe` | Query | 列出已配置的末端执行器及能力。 |
| `effector.controller` | `set_opening` | Action | 通过控制器设置平行夹爪开度。 |
| `effector.controller` | `set_posture` | Action | 配置灵巧手时声明的预留操作。 |
| `effector.controller` | `set_joints` | Action | 配置灵巧手时声明的预留操作。 |

描述符与注册实现 · [endpoint.py](src/effector_action_policy_node/endpoint.py) · [endpoint_lease.py](src/effector_action_policy_node/endpoint_lease.py) · [runner.py](src/effector_action_policy_node/runner.py)

### 版本适用范围

| 分支 | 运行环境 | 对应版本源码 |
| --- | --- | --- |
| `master` | Forge 2.x | [pyproject.toml](pyproject.toml) · [接口实现](src/effector_action_policy_node/endpoint.py) |

## Node、Endpoint 与 Tool API

| 项目 | 当前实现 |
| --- | --- |
| 生产 Node | 1：`effector_action_policy`；源码命令 `effector-action-policy --config <effectors.yaml>`，打包入口 `dist/effector_action_policy` |
| Tool 接入方式 | Dora `ToolMessage` provider；通过 Gateway 暴露调用入口 |
| 直接 HTTP Tool API | 0；本 Node 不监听 HTTP，调用地址属于 Gateway |
| Endpoint 数 | 1：`effector.controller`（`endpoint_id` 可配置） |
| operation 数 | 纯 `parallel_jaw` 配置下 2 个：`describe`（Query）与 `set_opening`（Action，可取消、可查状态，`max_concurrency` = 平行夹爪数量）；配置了 `dexterous_hand` 时额外增加预留的 `set_posture` / `set_joints` Action 槽位 |
| Gateway Tool 数 | 由部署的 `tools.specs` 决定（例如为每个夹爪各配置一个 Tool） |

| Tool ID（Skill 配置） | Endpoint / operation | provider Node |
| --- | --- | --- |
| 由部署定义 | `effector.controller / describe` | `effector_action_policy` |
| 由部署定义，例如 `effector.set_opening` | `effector.controller / set_opening` | `effector_action_policy` |

本节点把 Tool 调用转换为 `GripperCommandGoal`，再把下游 feedback/result 转回 Tool 事件与结果。
它不承担控制器执行，也不运行学习模型。

```text
Gateway -> effector_action_policy -> gripper_goal/right -> right_gac -> robot_router
                                  -> gripper_goal/left  -> left_gac  -> robot_router
                 <- gripper_feedback/<route>, gripper_result/<route>, joint_state <-
```

`gripper_action_controller` 属于 `operator-controls`，按目标生成关节位置
命令并监视到位、卡滞、超时和取消；它自身不提供 ToolEndpoint。

实现：[配置](src/effector_action_policy_node/config.py)、
[descriptor、`describe` 与 `set_opening`](src/effector_action_policy_node/endpoint.py)、
[Dora runner](src/effector_action_policy_node/runner.py)。

兼容性：当前依赖声明为 `dora-rs>=1.0.1,<2`、`forge-msgs>=2.1.0,<3`、`forge-tool[dora]>=2.0.0,<3`、
`pyarrow>=15` 与 `pyyaml>=6.0`；以 [pyproject.toml](pyproject.toml) 为准。Tool 协议实现来自正式
`forge-tool[dora]` 分发包。这些声明不构成跨版本互操作保证；使用制品时还需核对 build revision
和 Skill lock。

后续修改 Node 入口、Endpoint 或 Tool API 时，请同步更新本节及对应配置/契约，遵循
[Node README 规范](https://github.com/PhyAgentOS/forge/blob/master/CONTRIBUTING.md#node-readme-contract)。

## 配置

节点以 `--config <effectors.yaml>` 启动；完整字段说明与示例参见 [config.example.yaml](config.example.yaml)。

```yaml
endpoint_id: effector.controller
effectors:
  right_gripper:
    kind: parallel_jaw          # "parallel_jaw" | "dexterous_hand"
    route_key: right            # 路由到 gripper_goal/right、gripper_cancel/right 等
    joint_name: right_gripper   # 可选：joint_state 中用于 measured_opening_m 的关节名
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

* `endpoint_id` 缺省为 `effector.controller`。
* 单末端部署可令 `route_key` 为空字符串，此时 Dora 端口保持无后缀
  （`gripper_goal`、`gripper_cancel`、`gripper_feedback`、`gripper_result`）。
  非空 `route_key` 必须匹配 `[a-z][a-z0-9_]*`，且在同一份配置中唯一。
* `min_opening_m` / `max_opening_m` / `max_effort_n` 对 `parallel_jaw` 必填，对 `dexterous_hand`
  选填。本节点直接按配置强制校验每个末端的物理行程和最大夹持力边界，下游 Gateway schema 无需写死机型极值。
* `joint_name` 可选，仅用于填充 `describe` 的参考性 `measured_opening_m`。

## 契约

**`describe`（Query）** 接受 `{}`、`{"effector_id": null}` 或 `{"effector_id": "<id>"}`，返回：

```json
{"effectors": {"right_gripper": {
  "kind": "parallel_jaw", "min_opening_m": 0.0, "max_opening_m": 0.105,
  "max_effort_n": 20.0, "measured_opening_m": 0.032, "active": false,
  "supported_operations": ["describe", "set_opening"]}}}
```

`measured_opening_m` 取 `joint_state` 中配置 `joint_name` 的最近一次观测位置；未配置或尚未观测到时为
`null`。`active` 表示该末端当前是否持有执行槽位。

**`set_opening`（Action）** 参数严格为
`{"effector_id": str | null, "opening_m": float, "max_effort_n": float | null, "max_velocity_mps": float | null}`。

* 仅当只配置了一个 `parallel_jaw` 末端时 `effector_id` 可省略（或传 `null`）。
* `opening_m` 超出 `[min_opening_m - 1e-6, max_opening_m + 1e-6]` 时返回 `EFFECTOR_OUT_OF_RANGE`
  （不可重试）；落在该 epsilon 内的值会被夹紧到边界。传入 `max_effort_n` 且超出配置的
  `max_effort_n + 1e-6` 时同样返回 `EFFECTOR_OUT_OF_RANGE`。
* 各末端独立并发：`right_gripper` 与 `left_gripper` 可同时执行；对**同一正在执行**末端再下发目标返回
  `RESOURCE_BUSY`（可重试）。
* 同一 `ToolExecutionKey` 以相同参数重试是幂等的，不会重复下发；参数不同则返回
  `FORGE_EXECUTION_CONFLICT`。
* 终态 `GripperCommandResult` 为 `goal_status=succeeded` 且 `error_code=SUCCESS` 时视为成功，
  **即使 `stalled=true`、`reached_goal=false`**（controller 在 `allow_stalling` 下的接触堵转）。
  结果返回 `measured_opening_m`、`stalled`、`reached_goal`、`effort`、`terminal_status` 以及原始
  `gripper_result`。
* `goal_status=canceled`（或 `error_code=CANCELED`）返回 `status="cancelled"`；其他终态返回
  `status="failed"`，并携带 controller 的 `error_code`。`goal_status` 属于自由格式 Dora metadata，
  因此按大小写不敏感匹配，并在 `terminal_status` 中归一化输出。

错误码：`EFFECTOR_UNKNOWN_ID`、`EFFECTOR_UNSUPPORTED_OPERATION`、`EFFECTOR_INVALID_GOAL`、
`EFFECTOR_INVALID_ARGUMENT`、`EFFECTOR_OUT_OF_RANGE`、`RESOURCE_BUSY`，以及 Forge 协议级
`FORGE_EXECUTION_CONFLICT`、`FORGE_ENDPOINT_STOPPING`、`FORGE_DEADLINE_EXCEEDED`、
`FORGE_PROTOCOL_UNKNOWN_OPERATION`、`FORGE_EXECUTION_NOT_FOUND`。

`set_posture(effector_id, posture_name, force_scale=1.0)` 与
`set_joints(effector_id, positions, max_effort=None)` **仅在**存在 `kind: dexterous_hand` 末端时声明。
参数按同等严格度校验；由于目前没有灵巧手传输层，所有被受理的调用都会以
`EFFECTOR_UNSUPPORTED_OPERATION` 拒绝，未来灵巧手驱动替换 runner 中的预留槽位即可。本节点没有弱类型
万能字典命令：未声明参数一律拒绝，绝不透传。

## 安装与运行

```bash
uv sync
uv run effector-action-policy --config config.example.yaml
```

## Dora 端口

输入：

* `tick`：驱动 endpoint lease 注册和续租。
* `tool_in`：Forge `ToolMessage`，包括 registry response 与 Action 控制请求。
* `joint_state`：`forge_msgs.JointState`，仅用于 `describe.measured_opening_m`。
* `gripper_feedback/<route_key>`（`route_key` 为空时为 `gripper_feedback`）：
  `forge_msgs.GripperCommandFeedback`，metadata 带 `goal_id`。
* `gripper_result/<route_key>`（`route_key` 为空时为 `gripper_result`）：
  `forge_msgs.GripperCommandResult`，metadata 带 `goal_id` 与 `goal_status`。

输出：

* `tool_out`：注册、注销、Action/Query 响应、状态、结果及 `ToolEvent`。
* `gripper_goal/<route_key>`（或 `gripper_goal`）：`forge_msgs.GripperCommandGoal`，metadata 带
  `goal_id`。
* `gripper_cancel/<route_key>`（或 `gripper_cancel`）：布尔触发值，metadata 带 `goal_id`。

runner 组合 Forge 公共 `ToolEndpointHandler`、`DoraToolEndpointBinding` 与 `EndpointLease`，不自行实现
Tool Wire dispatch。若 feedback/result 出现在属于其他末端的路由上，会被丢弃并告警，绝不归属到错误的夹爪。
进程停止（`STOP`、`ERROR` 或事件流 EOF）时统一先停止接收新 goal、对所有活跃末端请求取消、尽力发送注销消息并关闭异步运行器。cancel 被接收不代表 controller 已确认终态，因此存在活跃 goal 的 shutdown 明确报告为 ambiguous（`OUTCOME_UNKNOWN`），不谎称完成。

## 测试与构建

```bash
uv run pytest
uv run ruff check .
./scripts/build_pyinstaller.sh
```

PyInstaller 单文件产物为 `dist/effector_action_policy`。

## 开发

```bash
uv sync --all-groups
uv run pytest
uv run ruff check .
```

## 许可证

本仓库使用 Apache-2.0，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。

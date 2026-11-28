# 统一末端动作策略节点

[English](README.md) | [简体中文](README_zh.md)

独立 Dora policy node，独占同一台机器人所有末端的统一 Forge ToolEndpoint
`effector.controller`：对外回答 `describe` 能力自省，并把强类型 `set_opening` 目标路由到对应的
`forge_msgs.GripperCommand` 控制器。灵巧手的 `set_posture` / `set_joints` operation 槽位已预留，
待后续 hand driver 接入后启用。

## BREAKING CHANGE：Forge 2.x / Dora 1.x 迁移

本次从 Forge 1.x / Dora 0.4.x 升级需要协同部署。节点对接前必须对齐 Forge 包、Dora CLI/coordinator/daemon、本节点及上下游节点的版本；不支持在 Forge 1.x 部署中只替换单个节点。可执行产物也需要使用匹配环境重新构建和部署。仍使用旧技术栈的部署请保留在 `stable/1.x`。

本轮验证的 Python 基线为 `forge-msgs==2.1.0`、`Pillow==13.0.0`、`forge-common==2.1.0`、按需使用的 `forge-robot` / `forge-policy` / `forge-kinematics` / `forge-tool` 为 `2.0.0`，以及 `dora-rs==1.0.1`。同时遵守本仓库的 Python 和 SDK 平台要求。Forge 各包族独立发布，无需强行使用同一个版本号。Rust 节点继续使用已发布的 `forge_msgs` crate `2.0.0` 和 Dora `1.0.1`；Python Msgs `2.1.0` 不要求升级到尚未发布的 Rust `2.1.0`。消息命名空间 `forge_msgs.v1` 保持不变。

这里的 breaking change 指旧技术栈的部署迁移，不代表真机、真实模型或长时间运行已完成验收。

本版本取代单夹爪 `gripper.controller` 节点（`operator-gripper-action-policy` 2.0.0）：同一个节点管理
`right_gripper`、`left_gripper` 及未来灵巧手，异构机型（Piper `0.105 m`、Zerith `0.08 m`）不再在同一个
Gateway schema 中冲突。

## Node、Endpoint 与 Tool API

| 项目 | 当前实现 |
| --- | --- |
| 生产 Node | 1：`effector_action_policy`；源码命令 `effector-action-policy --config <effectors.yaml>`，打包入口 `dist/effector_action_policy` |
| Tool 接入方式 | Dora `ToolMessage` provider；通过 Gateway 暴露调用入口 |
| 直接 HTTP Tool API | 0；本 Node 不监听 HTTP，调用地址属于 Gateway |
| Endpoint 数 | 1：`effector.controller`（`endpoint_id` 可配置） |
| operation 数 | 纯 `parallel_jaw` 配置下 2 个：`describe`（Query）与 `set_opening`（Action，可取消、可查状态，`max_concurrency` = 平行夹爪数量）；配置了 `dexterous_hand` 时额外增加预留的 `set_posture` / `set_joints` Action 槽位 |
| Gateway Tool 数 | 由部署的 `tools.specs` 决定；`piper_dual` 为每个夹爪各配置一个 Tool |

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

兼容性：当前依赖声明为 `dora-rs>=1.0.1,<2`、`forge-msgs>=2.1.0,<3`、`forge-tool[dora]>=2.0.0,<3`
与 `pyyaml>=6.0`；以 [pyproject.toml](pyproject.toml) 为准。Tool 协议实现来自正式
`forge-tool[dora]` 分发包。这些声明不构成跨版本互操作保证；使用制品时还需核对 build revision
和 Skill lock。

后续修改 Node 入口、Endpoint 或 Tool API 时，请同步更新本节及对应配置/契约，遵循
[Node README 规范](https://github.com/PhyAgentOS/forge/blob/master/CONTRIBUTING.md#node-readme-contract)。

## 配置

节点以 `--config <effectors.yaml>` 启动；部署接线参见 [Piper 双臂 Dataflow](../../docs/dataflow.piper_dual.yaml)。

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
  （`gripper_goal`、`gripper_cancel`、`gripper_feedback`、`gripper_result`），与 2.0.0 完全兼容。
  非空 `route_key` 必须匹配 `[a-z][a-z0-9_]*`，且在同一份配置中唯一。
* `min_opening_m` / `max_opening_m` / `max_effort_n` 对 `parallel_jaw` 必填，对 `dexterous_hand`
  选填。这是整机物理极值的唯一声明处，下游 schema 不再写死 `0.105`。
* `joint_name` 可选，仅用于填充 `describe` 的参考性 `measured_opening_m`。

## 契约

**`describe`（Query）** 接受 `{}` 或 `{"effector_id": "<id>"}`，返回：

```json
{"effectors": {"right_gripper": {
  "kind": "parallel_jaw", "min_opening_m": 0.0, "max_opening_m": 0.105,
  "max_effort_n": 20.0, "measured_opening_m": 0.032, "active": false,
  "supported_operations": ["describe", "set_opening"]}}}
```

`measured_opening_m` 取 `joint_state` 中配置 `joint_name` 的最近一次观测位置；未配置或尚未观测到时为
`null`。`active` 表示该末端当前是否持有执行槽位。

**`set_opening`（Action）** 参数严格为
`{"effector_id": str, "opening_m": float, "max_effort_n": float | null, "max_velocity_mps": float | null}`。

* 仅当只配置了一个 `parallel_jaw` 末端时 `effector_id` 可省略。
* `opening_m` 超出 `[min_opening_m - 1e-6, max_opening_m + 1e-6]` 时返回 `EFFECTOR_OUT_OF_RANGE`
  （不可重试）；落在该 epsilon 内的值会被夹紧到边界。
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
`EFFECTOR_UNSUPPORTED_OPERATION` 拒绝，未来 hand driver 替换 runner 中的预留槽位即可。本节点没有弱类型
万能字典命令：未声明参数一律拒绝，绝不透传。

## 安装与运行

```bash
uv sync
uv run effector-action-policy --config /path/to/effectors.yaml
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
进程停止时先停止接收新 goal，并对所有活跃末端请求取消，然后注销。cancel 被接收不代表 controller 已确认
终态，因此存在活跃 goal 的 shutdown 明确报告为 ambiguous（`OUTCOME_UNKNOWN`），不谎称完成。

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

## Forge 2.x 迁移

本分支准备节点版本 `2.0.0`，适配 Dora 1.x，迁移验证锁定 Dora `1.0.1`。使用正式 Forge 2.x 分发包；
Common 至少为 `2.1.0`。此次更新包括依赖锁文件与各独立可执行入口。

每轮报告必须列出仓库、改动和测试证据，包括各节点的 `dora run` 记录，以及包含
`adapter-forge-gateway` 的串联测试。缺少硬件或模型的验收项保持待验证。源码 PR 不等于正式发布；
整体验收通过后再同步 GitLab。

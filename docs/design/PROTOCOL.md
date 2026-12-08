# GodotForge 接口协议设计（Godot ↔ Agent）

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.2.0 |
| 编制日期 | 2026-11-11；最近修订 2026-11-18 |
| 状态 | 已实现至协议 2.18.0；**1.0 冻结**（M10，2026-11-29）：之后同一主版本内只做兼容的增加，由 `scripts/schema_compat.py` 检查（第 9 节）；各版本新增内容见第 9 节 |
| 上级文档 | [DESIGN.md](../DESIGN.md) |
| 相关文档 | [GODOT.md](GODOT.md) · [FRONTEND.md](FRONTEND.md) · [AGENT.md](AGENT.md) · [PERIPHERALS.md](PERIPHERALS.md) · [ROADMAP.md](../ROADMAP.md)（I 轨道） |

本协议是 Godot 侧（编辑器进程）与 Agent 侧（Runtime 进程）之间**唯一的耦合点**。两侧只依赖本协议，不依赖对方的实现语言与内部结构。协议的权威定义是仓库中的 JSON Schema（`schemas/v2/`），本文是其说明；两者冲突时以 Schema 为准，并修正本文。

文中所有方法名、字段与错误码均为 GodotForge 拟定协议，不是 Godot 或任何框架已有的 API。

## 1. 设计目标

| 目标 | 做法 |
|---|---|
| 两侧可并行开发 | 协议先行；双方各有 mock 对端（第 10 节） |
| 双向通信 | 连接建立后双方都可以发请求、发通知 |
| 流式与长任务 | 事件带递增序号，可断线续读；长操作可取消 |
| 安全 | 本机鉴权；控制面消息与模型工具调用严格分离 |
| 可演进 | 语义化版本 + 能力协商；不兼容时拒绝写操作 |

## 2. 连接与生命周期

### 2.1 拓扑

- MVP 中，每个编辑器实例对应一个 Runtime 进程，由插件启动。
- Runtime 在 `127.0.0.1` 的随机端口监听 WebSocket（传输方式最终由 M0 ADR 确定，备选命名管道）；EditorHost 作为客户端连接。
- 传输上的客户端 / 服务端与逻辑角色无关：连接建立后，Runtime 可以向 EditorHost 发起 `tool.invoke` 请求。

### 2.2 发现与启动

1. 插件启用时，EditorHost 检查会话发现文件 `<用户数据目录>/GodotForge/runtime/<editor_instance_id>.json`。
2. 文件不存在或其中的进程已退出时，EditorHost 启动 Runtime（固定可执行路径 + 参数数组），并传入一次性启动凭据。
3. Runtime 写入发现文件：`port`、`token`、`pid`、`protocol_version`、`started_at`。文件权限仅限当前用户。
4. EditorHost 读取后连接，执行握手。

token MUST NOT 出现在项目文件、URL、日志或模型上下文中。

### 2.3 握手

```json
{
  "jsonrpc": "2.0", "id": 1, "method": "session.hello",
  "params": {
    "protocol_version": "2.0.0",
    "token": "<from discovery file>",
    "editor_instance_id": "ed-7f3a",
    "godot_version": "4.x.y-stable",
    "project": {"root": "D:/Games/MyGame", "project_id": "demo-001"},
    "capabilities": ["undo_redo", "script_buffer", "debugger_bridge"],
    "resume": {"session_id": null, "last_sequence": null}
  }
}
```

```json
{
  "jsonrpc": "2.0", "id": 1,
  "result": {
    "protocol_version": "2.0.0",
    "runtime_version": "0.1.0",
    "capabilities": ["providers", "transactions", "validation"],
    "connection_id": "conn-001",
    "resumed": false
  }
}
```

- 主版本不同：Runtime 拒绝握手，返回 `PROTOCOL_INCOMPATIBLE`，插件提示升级。
- 次版本不同：按能力交集工作；任何一方都不得调用对方未声明的能力。
- `resume` 用于断线重连后续读事件（第 6 节）。

### 2.4 断连与退出

- EditorHost 断连后，Runtime 把所有会话置为 `PAUSED`，停止一切写操作；批量事务若正在提交，按 DESIGN 第 9.5 节恢复。
- EditorHost 按退避策略重连；重连成功后用 `resume` 恢复。
- 编辑器正常关闭时发送 `session.bye`；Runtime 在宽限期（默认 30 秒）内无新连接即退出。会话状态已持久化，下次启动可继续。

## 3. 消息信封

采用 JSON-RPC 2.0：

| 类型 | 字段 | 说明 |
|---|---|---|
| 请求 | `jsonrpc`、`id`、`method`、`params` | 必须得到响应 |
| 响应 | `jsonrpc`、`id`、`result` 或 `error` | — |
| 通知 | `jsonrpc`、`method`、`params`（无 `id`） | 不需要响应；事件流使用通知 |

所有 `params` 中的业务对象携带 `schema_version`。`error` 对象为 `{code, message, data: {gf_code, retryable, details}}`，其中 `gf_code` 是第 8 节的错误码。

单条消息上限默认 4MB；更大的载荷（大 diff、截图、长日志）以引用方式传递：消息中给出 `blob_ref`（SHA-256），接收方用 `blob.get` 分块获取。

## 4. 方法清单

### 4.1 Godot → Agent

| 方法 | 类型 | 说明 | 控制面 |
|---|---|---|---|
| `session.hello` / `session.bye` | 请求 | 握手、正常关闭 | — |
| `context.update` | 通知 | 选中、当前脚本与光标、报错、`editor_epoch` 变化（防抖后发送） | — |
| `index.update` | 通知 | IndexScanner 结果：每批最多 200 个文件（路径、大小、修改时间、SHA-256、uid、依赖摘要）；最后一批带删除列表、revision 与统计（M1 起） | — |
| `task.start` | 请求 | 开发者发起任务：文本、模式、来源触点、附带上下文；执行模式的权限档位 `level`（`manual` / `plan` / `auto`，M8，功能 `levels`；不带时为 M8 之前的行为） | 是 |
| `task.cancel` | 请求 | 取消任务 | 是 |
| `plan.confirm` / `plan.revise` / `plan.reject` | 请求 | 开发者对计划的决定（CP-PLAN）：确认、要求调整（必须带 `feedback`）、拒绝（M3，见 5.5） | 是 |
| `ask.answer` | 请求 | 回答问题卡片：选项、自由文本，或两者（至少一项）（M3，见 5.5）；一次回答多个问题时用 `answers`，每个问题一项（M8，功能 `ask_batch`） | 是 |
| `step.apply` / `step.reject` / `step.skip` / `step.takeover` / `step.undo` | 请求 | 开发者对步骤（修改组）的操作；`step.apply` 可带 `exclude` 去掉部分项。M2 起实现除 `step.skip`（执行模式，M3）外的四个 | 是 |
| `txn.approve` / `txn.discard` / `txn.restore` | 请求 | 开发者对批量事务的决定：批准（绑定预览时的候选 Hash）、丢弃、恢复中断的事务（M4，见 5.6） | 是 |
| `policy.get` / `policy.update` | 请求 | 读取 / 修改外发策略与自主度。自主度按 `scope`（`project` = 项目内的 `godotforge.toml`，`user` = 开发者自己的设置）修改；结果给出两层配置、合并后的有效值与不可放宽的硬性关键点（M3） | 是（update） |
| `egress.grant` | 请求 | 外发授权（CP-EGRESS，每个云端模型首次） | 是 |
| `exec.grant` | 请求 | 执行授权（CP-EXEC）：回答 `exec.request`，`allow_session`（本会话内运行验证不再询问）、`allow_project`（本项目之后不再询问，只在请求带 `project_option` 时可用；`policy.update` 的 `exec_grant: "revoke"` 撤销，M8）或 `deny`（M5，见 5.7） | 是 |
| `validation.run` / `validation.cancel` | 请求 | 开发者在 Dock 中运行验证（点击本身就是授权）/ 取消正在进行的验证（M5，见 5.7） | 是 |
| `classdb.describe` | 请求（Runtime → 编辑器） | 引擎 API 参考中没有的类：编辑器的 ClassDB 中的类（已安装的 GDExtension 或插件注册的类）给出本类的方法、属性、信号、常量的签名与来源（`api_type`）；工程的 `class_name` 脚本只给出路径与基类，**不加载脚本**（加载会运行它的静态初始化代码）。只读，不实例化、不调用任何方法（M8，功能 `api_reference`，2.14；AGENT.md 7.1） |
| `session.list` | 请求 | 本工程过去的对话，按最近更新排序，分页（`limit`、`before` / `next`）：标题（第一条消息，不含编辑器上下文）、模式、状态、是否在等开发者（`waiting`）、是否正在运行（`running`）、模型、时间。只读，内容不离开本机（M8，功能 `conversations`，2.13；FRONTEND.md 4） |
| `session.history` | 请求 | 一个对话可以重新显示的条目：开发者的话（`user`，可带触点类型）、AI 的回答（`assistant`）、工具行（`tool`，与 `task.event` 的 `tool_finished` 相同）、提示（`note`，`info` / `warning`）、卡片的一行结果（`card`）。不含提示词与完整的工具结果；最多 2000 条，超出时保留最新的（`truncated`）。等待中的卡片仍经会话恢复重发，不在这里（M8，功能 `conversations`，2.13） |
| `audit.report` | 请求 | 一个会话的审计报告（A-11）：需求、计划与其中的测试、问答、步骤与 diff、执行授权、验证、开发者的决定、工具调用、Provider 与费用；JSON 与 Markdown；只读，经内置规则脱敏，不含模型的推理过程（M5） | 否 |
| `game.state` | 通知（编辑器 → Runtime） | 游戏运行开始、停止或崩溃——包括开发者自己按 F5 的运行，让 AI 知道有游戏可以观察；带运行 ID、由谁启动、探针是否连接、仍在生效的临时修改数（M6，见 5.8） | 否 |
| `egress.last` | 请求 | 查看最近一次实际发往云端模型的内容（脱敏后）与脱敏统计（M4） | — |
| `provider.list` / `provider.select` | 请求 | 查看 / 选择模型 | 是（select） |
| `provider.set_key` / `provider.delete_key` | 请求 | 首次运行向导：把开发者输入的云端 API Key 存入 / 删出系统凭据库（Windows 凭据管理器）。Key 不写入文件、日志、审计与录制，回复只给 Key 的来源（`credential_source`），格式错误的请求不引用原值（M8，功能 `setup`） | 是 |
| `provider.configure_local` | 请求 | 首次运行向导：保存本地 OpenAI 兼容端点与模型名（按开发者保存，只接受本机地址），回复给出是否可连接（M8，功能 `setup`） | 是 |
| `blob.get` | 请求 | 分块获取大载荷（`blob_ref` = 内容 SHA-256；每块最多 1MB，base64）；超过 64KB 的 diff 不内联（M2 起） | — |

### 4.2 Agent → Godot

| 方法 | 类型 | 说明 |
|---|---|---|
| `tool.invoke` | 请求 | 执行编辑器工具（第 5 节），返回 `tool.result` |
| `tool.cancel` | 通知 | 取消尚未执行的工具请求 |
| `task.event` | 通知 | 流式文本、步骤状态、工具调用摘要、预算变化 |
| `ask.question` / `ask.state` | 通知 | 显示问题卡片；问题已回答或已取消（卡片可以关闭）（M3，见 5.5） |
| `plan.proposed` / `plan.state` | 通知 | 计划等待确认；计划与各步骤的状态变化（M3，见 5.5） |
| `step.proposed` | 通知 | 修改组：逐项摘要与提案 diff，以及应用后涉及哪些撤销机制（场景 / 脚本 / 文件账本）；会话等待开发者操作。2.14（功能 `api_reference`）起，脚本项可带 `api_warnings`：这一组写入的行中 Godot 3 的写法或不存在的成员（行号、写法、建议；只是提示，不阻止应用；AGENT.md 7.1.3） |
| `step.state` | 通知 | 修改组状态变化（应用、拒绝、接手、撤销、冲突）与逐项结果、实际 diff、是否与提案不一致 |
| `edit.apply` | 请求 | 应用一个修改组（Undo 组，见 5.4）：编辑器先校验全部操作，任一不合法则全部不执行；全部合法才执行 |
| `edit.undo` | 请求 | 撤销已应用的修改组：每一部分只在“仍保持应用后的样子”时撤销，否则跳过并报告 |
| `txn.proposed` / `txn.state` | 通知 | 批量事务已在候选区准备好、等待批准；事务状态变化与逐文件结果、需要人工恢复的文件（M4，见 5.6） |
| `fs.status` / `fs.refresh` | 请求 | 提交前查询受影响文件是否打开、是否有未保存的修改；提交或恢复后让编辑器重新导入文件、重载没有修改的场景（M4，见 5.6） |
| `candidate.scene` | 请求 | 批量事务：在候选区的场景上执行场景操作并返回新的场景文本。由编辑器进程执行（场景不打开、不进入撤销历史；编辑器中只有 `@tool` 脚本会运行，无头 Godot 加载场景会运行工程脚本），保留场景的 uid（M4，见 5.6） |
| `fs.unsaved` | 请求 | 运行验证：编辑器中有未保存修改的脚本（编辑器缓冲区）与场景（打开的场景树打包为 .tscn 文本，保留 uid）的当前内容，写入验证副本；只读，不保存任何东西；无法带入的（二进制 .scn、超过大小上限）列在 `skipped` 中，验证报告会写明（M5，见 5.7） |
| `exec.request` | 通知 | 会话要运行项目代码（在工程副本中用无头 Godot 验证），等待开发者授权（CP-EXEC，M5，见 5.7） |
| `validation.state` | 通知 | 验证的进度（正在运行的层级）与完成后的 ValidationReport（M5，见 5.7） |
| `notify` | 通知 | 非打断式提示（等待决策、外发确认等） |
| `blob.get` | 请求 | 获取编辑器侧的大载荷（如截图） |

### 4.3 控制面隔离

- 标记为“控制面”的方法只能由开发者在 UI 上的真实操作触发。EditorHost 只在 UI 事件回调中发送它们，并附带 `origin: {kind: "ui", widget, action}`。
- Runtime 只接受来自已鉴权编辑器连接的控制面请求。模型工具调用、MCP 客户端、外部框架适配器的路径中**不存在**发送控制面请求的代码路径；该约束由 Runtime 的结构保证，并由合同测试覆盖。
- MCP 客户端（M9，[MCP.md](MCP.md)）经桥接进程连接 Runtime 的 **agent 通道**：同一个回环端口，第一条消息为 `agent.hello` + 单独的 MCP token。agent 连接由单独的分发器处理，只认识 `agent.hello` / `agent.tools` / `agent.call` / `agent.bye`（注册表的 `agent_methods`），其他任何方法都返回 JSON-RPC `-32601`；编辑器 token 打不开 agent 通道，MCP token 也打不开编辑器通道（`tests/runtime/test_mcp_m9.py`）。
- 控制面请求全部写入审计。

## 5. 工具调用

### 5.1 执行位置

| 位置 | 工具 |
|---|---|
| EditorHost（经 `tool.invoke`） | `project.inspect`、`scene.inspect`、`node.inspect`、`script.read`、`editor.context`、`errors.read`、`node.*`、`signal.connect`、`script.edit`、`script.create`、`script.attach`、`scene.create`、`resource.assign`、`input.configure`、`project_setting.set`、`game.run`、`game.stop`、`runtime.*` |
| Runtime 本地 | `plan.propose`、`ask_developer`、`batch.prepare`、`validate.run`（headless）、`lsp.diagnostics`（Runtime 直接连接编辑器内置 LSP） |

工具的完整清单、参数与风险类别见 DESIGN 第 6.2 节；参数的权威定义在 `schemas/v2/tools/`。

### 5.2 `tool.invoke`

```json
{
  "jsonrpc": "2.0", "id": 57, "method": "tool.invoke",
  "params": {
    "schema_version": "2.0",
    "request_id": "req-001",
    "session_id": "sess-001",
    "step_id": "step-002",
    "base_epoch": 17,
    "undo_label": "AI: 添加 Hurtbox",
    "tool": "node.add",
    "arguments": {
      "scene_path": "res://scenes/player.tscn",
      "parent_path": ".",
      "type": "Area2D",
      "name": "Hurtbox"
    },
    "deadline_ms": 5000
  }
}
```

```json
{
  "jsonrpc": "2.0", "id": 57,
  "result": {
    "schema_version": "2.0",
    "request_id": "req-001",
    "success": true,
    "new_epoch": 18,
    "data": {"node_path": "Hurtbox"},
    "diff": {"nodes_added": ["res://scenes/player.tscn::Hurtbox"], "files": []},
    "undo": {"label": "AI: 添加 Hurtbox", "history_id": 0},
    "file_ops": []
  }
}
```

规则：
- `tool.invoke` 只会在 PolicyEngine 已判定为可执行（auto，或 ask 后已被开发者确认）后发出；EditorHost 仍独立做参数与路径校验（纵深防御）。
- EditorHost 执行前比较 `base_epoch`；不一致时返回 `EDITOR_STATE_CHANGED`，不执行。
- 同一 `step_id` 的多个工具调用可以合并为一条 Undo 记录：Runtime 发送 `undo_group: {id, final: bool}`，EditorHost 在 `final: true` 时提交该 Undo 动作。
- 文件级操作（新建 / 写入未打开的文件）在 `file_ops` 中回报路径与前后 Hash，供 Runtime 记录到文件操作账本。

### 5.4 修改组：`edit.apply` / `edit.undo`（M2）

建议模式中，模型的修改工具调用不直接执行，而是成为“修改组”中的提案项；开发者审查后，Runtime 用一次 `edit.apply` 把整组发给编辑器（上一节 `undo_group` 的设想由这个方法取代，使“全部或全不”可以由编辑器单方面保证）：

```json
{"jsonrpc": "2.0", "id": "r12", "method": "edit.apply", "params": {
  "group_id": "grp-7", "step_id": "step-7", "undo_label": "AI: 修复角色不动", "base_epoch": 18,
  "operations": [
    {"request_id": "req-21", "tool": "script.edit", "arguments": {
      "path": "res://scripts/player.gd", "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": "",
      "expected_sha256": "<提案时缓冲区的 Hash>"}},
    {"request_id": "req-22", "tool": "node.set_property", "arguments": {
      "node_path": "Sprite2D", "property": "position", "value": {"type": "Vector2", "x": 0, "y": -16}}}]}}
```

- 编辑器先校验全部操作（参数、路径、`expected_sha256`、`old_text` 是否恰好出现一次、节点与类型）；任一不合法则什么也不做，错误的 `data.details` 给出 `operation_index` 与 `request_id`。
- 全部合法后执行：每个受影响的场景一条 `EditorUndoRedoManager` 动作（名称即 `undo_label`，场景编辑器中一次 Ctrl+Z 撤销）；每个脚本在缓冲区中一次复合编辑（脚本编辑器中一次 Ctrl+Z 撤销）；新建文件经 FileOps 写入并在 `file_ops` 中回报前后 Hash。
- 结果按操作顺序给出每个工具的结果（含实际 diff，`diff.kind` 与工具对应），以及撤销所需的信息 `undo: {scene_actions, scripts, file_ops}`。Runtime 保存它，`edit.undo` 时原样发回；编辑器只撤销仍保持应用后状态的部分，其余跳过并说明原因，绝不覆盖开发者的修改。
- 跨场景（M4）：场景工具的 `scene_path` 可以是当前场景以外的场景（已存在，或同一组中先 `scene.create`）。编辑器应用时依次打开（或切换到）目标场景再修改，**每个场景在自己的 Undo 历史中各一条记录**（`scene_actions` 每个场景一项），完成后切回开发者原来的场景；为此新打开的场景列在结果的 `opened_scenes` 中，保持打开、修改未保存。组中途失败时回滚，并关闭为它新打开的场景。`scene.inspect` / `node.inspect` 读取其他场景时不切换编辑器：已打开的场景读其标签页中的内容（含未保存的修改），未打开的从磁盘加载后读取。
- `script.edit` 用“旧文本 → 新文本”（旧文本必须恰好出现一次）而不是行号：模型数行号容易出错，旧文本既定位又自带校验。`expected_sha256` 由 Runtime 填写，模型不需要提供。

### 5.5 计划、提问与等待（M3）

执行模式下，模型有两个由 Runtime 执行、不经过编辑器的工具；它们的结果就是开发者的决定：

| 模型工具 | Runtime 发给编辑器 | 开发者的回应（控制面） | 工具结果 |
|---|---|---|---|
| `plan.propose`（摘要、步骤及每步涉及的文件、验收条件） | `plan.proposed` | `plan.confirm` / `plan.revise` / `plan.reject` | `decision`: `confirmed` / `revision_requested`（带开发者的原话）/ `rejected` |
| `ask_developer`（问题、2–4 个选项及利弊、推荐项；或 `questions` 一次 2–5 个，M8） | `ask.question` | `ask.answer` | `option_id` 与 / 或 `text`；多题时 `answers` |

- **等待不超时。** 会话处于 `WAITING_FOR_DEVELOPER`，`task.event` 的 `session_state` 为 `waiting`。等待中的计划、问题、步骤都已持久化；编辑器重连（握手带 `resume`）后，Runtime **原样重发**仍在等待的那条 `plan.proposed` / `ask.question` / `step.proposed`（同一个 id，编辑器按 id 去重）。
- **开发者的决定不是模型工具。** 确认计划、回答问题、应用 / 跳过步骤、修改自主度都只有控制面方法，注册表里没有对应的工具；`ask_developer` 的 `checkpoint` 只能是 `CP-DECISION` / `CP-CLARIFY`，其余关键点由策略引擎判定。
- **计划即范围。** 计划确认后，修改工具只能作用于各步骤 `files` 中列出的文件（输入映射与项目设置对应 `res://project.godot`）；范围之外的修改触发 CP-SCOPE，`step.proposed.policy.checkpoint` 标明原因。要求调整后重新提出的计划带 `revision_of`。
- **执行模式的步骤。** `step.proposed` 增加 `plan_id`、`plan_step` 与 `policy`（`level`: `ask` 等待开发者；`auto` 直接应用，随后是 `step.state` `APPLIED`）。新增 `step.skip`：不应用这一步，继续下一步（状态 `SKIPPED`）；`step.reject` 则把“开发者拒绝”交给模型处理。
- **`project.godot` 工具。** `input.configure`（输入动作）与 `project_setting.set`（项目设置，不含 `autoload/*` 与 `input/*`）由编辑器执行，立即写入 `project.godot`，不进入编辑器 Undo。修改组的撤销信息带 `project_settings`（每项设置在这组修改之前的值，Godot 文本格式；协议 2.7.0）：`edit.undo` 只在 `project.godot` 仍是这组修改之后的样子时恢复它们，否则跳过并说明（撤销结果的 `kind` 为 `project_setting`）；风险类别 `modify_project_godot`（CP-IMPACT，默认询问）。diff 类型为 `input_action` / `project_setting`。
- 模式随 `task.start` 的 `mode` 传递（追问时可以换模式），不设单独的 `task.set_mode`。

### 5.6 批量事务（轨道 B，M4）

跨多个文件、多个场景的修改在**候选区**中进行（工程文件的副本，位于 Runtime 数据目录），完成后整体给开发者预览：

```text
Runtime：准备候选区、写入修改、验证 → txn.proposed（逐文件 diff，状态 PREVIEWED）
开发者：txn.approve（带预览时的 candidate_sha256）/ txn.discard
Runtime：fs.status（受影响的文件有未保存的修改 → 阻止提交，R-02）
       → 快照旧字节、写 journal → 逐文件原子替换（txn.state APPLYING / 逐文件状态）
       → fs.refresh（重新导入、重载没有修改的场景）→ txn.state COMMITTED
```

- **批准绑定内容**：`txn.approve` 必须带预览时的候选 Hash；候选区之后有任何变化都不能用这次批准提交。
- **提交前再确认**：每个文件的当前 Hash 必须仍等于准备时的 before Hash；开发者在批准之后改过的文件使事务进入 `CONFLICTED`，开发者的修改保留（R-01）。
- **中断与恢复**：替换前后任何一步失败，只还原“当前内容仍等于本事务写入的 Hash”的文件；无法安全还原的进入 `RECOVERY_REQUIRED`，`txn.state.recovery` 列出这些文件与本事务版本保存的位置，由开发者用 `txn.restore` 决定（还原或保留现状）。Runtime 重启时先扫描未完成的 journal；恢复完成之前该工程不接受新的提交（R-04~R-06、R-12）。
- 编辑器 Undo 历史与磁盘替换不能天然同步：提交后重载的场景，其 Undo 历史会被重置，界面上说明。

### 5.7 运行验证与执行授权（M5）

验证在**工程的副本**中进行（Runtime 数据目录下的验证目录，编辑器中未保存的脚本与场景以当前内容写入副本），由 Runtime 用固定的 Godot 二进制无头运行，开发者的工程不受影响。无头 Godot 加载场景就会运行工程脚本，所以任何验证都是“运行项目代码”：

```text
模型：validate.run {levels, scene?, tests?}           （测试只能引用已确认的测试计划，不能内联）
Runtime：策略 CP-EXEC → 本会话已授权？否 → exec.request（卡片）→ 开发者 exec.grant allow_session / deny
       → 同步工程到验证副本 + fs.unsaved（编辑器中未保存的内容）→ L1 结构 → L2 解析与加载 → L3 启动场景 → L4 运行已确认的测试计划
       → validation.state running（逐层）→ validation.state done {report}
       → 工具结果：ValidationReport
开发者：validation.run（Dock 中的“验证”，点击即授权）/ validation.cancel（终止进程树）
```

- **ValidationReport**（`common.json`，DESIGN 7.7）：总体状态只在“要求的每一层都运行并通过、收到完成标记、没有关键项被跳过 / 阻塞 / 超时”时才是 `passed`；退出码为 0 本身不算通过（R-10）。`functional_validation` 为 false 表示没有运行 L4 断言，界面与模型都必须说“未做功能验证”，不能说“已验证”。报错带引擎报告的真实文件与行号。
- **声明式测试计划**（`TestPlan`）：场景、固定物理帧率与随机种子、步骤（`wait` 等待若干帧；`press` 按下真实按键若干帧后释放，经过工程的 InputMap；`record` 记录一个属性值；`assert` 对属性或其变化做比较，期望值可以是常量或另一个属性乘以系数，例如“半秒移动 speed × 0.5”）。测试计划是数据，由受保护的测试驱动器解释执行，**不能包含代码**；模型在 `plan.propose` 的 `tests` 中提出，开发者确认计划后锁定，模型不能修改已确认的测试。
- **执行授权**按会话：每个会话第一次要运行验证时 `exec.request`，开发者 `allow_session` 后本会话不再询问；`deny` 时工具结果为 `DEVELOPER_DECLINED`。自主度 `run_game = never` 时直接拒绝。`exec.grant` 是控制面方法，模型没有任何途径发出。授权记录在项目数据库中，等待授权时 Runtime 重启会重新发出同一张卡片。引用了未确认测试的 `validate.run` 在询问之前就被拒绝（`INVALID_ARGUMENT`），不会让开发者授权一个跑不了的请求。
- **开发者的验证**：`validation.run` 立即返回 `report_id`，进度与报告经 `validation.state` 送达；带 `session_id` 时运行该会话已确认计划中的测试（没有时只做 L1~L3）。同一工程同时只有一个验证（`EDITOR_BUSY`）。`validation.cancel` 对已结束的验证返回 `FINISHED`。
- **验证副本与进程**：副本按文件大小与修改时间增量同步，不含版本库、编辑器状态与 GodotForge 自己的插件；受保护的测试驱动器只放在副本的 `res://godotforge_tests/`。每个 Godot 进程用固定的可执行文件与参数数组启动（不经 shell），放进 Windows Job Object：整次验证共享一个墙钟预算（默认 120 秒）、每个进程的输出上限（10 MB）与内存上限；超时、取消、输出超限或进程结束时，整个进程树（包括工程脚本启动的子进程）都被终止（R-09）。测试驱动器的报告只有在完整、测试计划 Hash 一致、输出中有带同一 Hash 的完成标记时才被采信（R-10）。
- **验证失败后的修复方向（CP-REPAIR）**：模型先用 `ask_developer`（`checkpoint` 为 `CP-REPAIR`）说明原因与修复方向，开发者选择后再修改（`repair_after_failure = ask`，默认）。这由 Runtime 强制：验证失败后、开发者回答 CP-REPAIR 问题之前，任何修改都被拒绝（`POLICY_REQUIRES_APPROVAL`）；`auto` 时不必询问，但最多自动修复 3 轮（之后 `BUDGET_EXCEEDED`）；`never` 时验证失败后不再修改（`POLICY_DENIED`）。确认后的测试只存在于已确认的计划中，模型没有修改它们的工具；要改测试只能提出新计划并重新确认。`res://godotforge_tests/` 对模型只读（测试驱动器所在目录）。`CP-EXEC` 不是模型可以发起的关键点。

### 5.8 运行中的游戏（M6）

游戏内的调试探针经 `EngineDebugger` 与编辑器内的 DebuggerBridge（`EditorDebuggerPlugin`）通信；Runtime 不直接连接游戏，`game.*` 与 `runtime.*` 都是编辑器执行的工具（`tool.invoke`），由编辑器转发给探针。探针在插件启用期间注册为自动加载项（开发者确认，ADR-0006），只在编辑器调试会话中工作，导出时排除。

```text
开发者按 F5，或模型 game.run（CP-EXEC）→ 编辑器 game.state running {run_id, started_by, probe}
模型：runtime.inspect / runtime.sample / runtime.capture（读取；问答、建议、执行模式都可用）
     runtime.inject_input / runtime.set_temp / runtime.revert_temp / game.stop（作用于游戏：执行模式，CP-EXEC）
编辑器 → 探针：godotforge:<名字> {id, ...} → 探针：godotforge:reply {id, ok, result | error}（大数据先发 godotforge:chunk）
写回：临时调参确定后，模型用 node.set_property / script.edit 提出普通的修改组，开发者审查，编辑器 Undo
```

- **读取与作用分开**：观察开发者的运行（读取节点、采样属性、截图）属于读取；启动、停止、注入输入、临时调参属于运行项目代码（`run_game`），与验证共用每个会话一次的执行授权。`game.stop` 只能停止 AI 启动的运行。
- **采样**：最多 8 个属性、5~120 Hz、最长 20 秒；向量要指定分量；结果是每个属性的数值序列与最小、最大、平均、首末值。`runtime.inject_input` 的步骤只有 `wait` 与 `press`（真实按键，经工程的输入映射），没有任何字段能放代码。
- **临时调参**：只在这次运行中有效，不写磁盘；值只能是标量（不能新建资源）。游戏停止时全部失效，`game.state` 报告仍在生效的数量。
- **截图**：按外发策略——`deny` 与 `redact` 下不发给模型（结果中 `delivered: text_only`），`confirm` / `allow` 下只发给支持图片的模型；本地模型不受影响。PNG 以 `blob_ref` 留给开发者的面板。编辑器的回复带 `png_base64`；Runtime 把它存为 `blob_ref`，模型得到的结果里永远没有图片数据——允许发送时，图片作为紧随工具结果的一条用户消息（文字 + 图片）附上，各 Provider 适配器转换为自己的格式；外发审计记录图片的大小与 Hash。
- **调用方式**：`game.*` / `runtime.*` 的 `tool.invoke` 不带 `base_epoch`（游戏不是被编辑的场景），超时 60 秒，并带上 `session_id`（编辑器据此知道这次运行是哪个会话的）。执行授权卡片（`exec.request`）带 `tool`，说明这次授权最初是为什么而问的；授权覆盖整个会话的验证、运行与调参。
- **上下文**：有游戏在运行时（包括开发者自己的运行），模型的编辑器上下文里有 `game`：运行 ID、由谁启动、场景、探针状态，以及能否观察（`observable`）。
- **探针消息**：`schemas/v2/probe.json`。编辑器 → 游戏：`inspect`、`sample`、`inject_input`、`capture`、`set_temp`、`revert_temp`、`pause`、`step`；游戏 → 编辑器：`hello`（探针在调试会话中启动）、`reply`、`chunk`。探针从不写磁盘。

### 5.9 从触点发起的任务（M7）

开发者在 Dock 之外发起任务：场景树、文件系统、代码编辑器、Inspector 属性的右键菜单，报错入口，快捷键。触点不引入新方法——它们发出的仍是 `task.start`（控制面，`origin` 是真实的界面操作，例如 `{widget: "touchpoint", action: "scene_tree.explain"}`），只多带一个 `touchpoint`：

```text
task.start {text, mode, origin, context, session_id?（Dock 的当前对话）,
            touchpoint: {kind, action, note?, ...目标}}
```

- **动作**（`TouchpointAction`）：`explain`（解释，问答模式）、`fix`（修复，建议模式）、`change`（改这个，建议模式；Dock 已在执行模式时沿用执行模式）。`change` 必须带 `note`——开发者在小输入框里写的话。
- **目标**按 `kind` 区分（`common.json` 的 `Touchpoint`，每种一个形状）：`scene_tree`（场景 + 节点路径，最多 20 个）、`filesystem`（`res://` 路径，最多 20 个）、`script_code`（脚本、行范围与选中的文本，按脚本编辑器持有的样子，最多 4000 字符）、`inspector_property`（场景 + 节点，或资源；属性名与当前值的文本）、`error`（一条 `ErrorRecord`）、`shortcut`（没有单独的目标，用编辑器上下文中的当前脚本、选区与选中节点）。不同种类的字段不能混用。
- **同一套规则**：Runtime 对触点任务不开任何旁路——策略、自主度、执行授权、外发、预算、修改组与 Undo 都与从 Dock 发起时相同；问题、计划、修改组与授权卡片仍出现在 Dock 中。目标作为上下文优先选入（A7-1）。审计记录 `touchpoint`（`kind.action`）。
- **模式要合动作**：`explain` 只能是 `ask`；`fix` / `change` 只能是 `suggest` 或 `execute`。不合时 `task.start` 返回 `INVALID_ARGUMENT`，不调用模型——解释不会改东西，修改不会跳过审查。
- **忙**：接着的对话还有任务在运行（执行模式中等待开发者的问题、计划、修改组卡片也算）时，`task.start` 返回 `SESSION_BUSY`（可重试）；带 `touchpoint` 的任务另外在该对话还有建议模式的修改组等待审查时也被拒绝（触点看不到 Dock）。Dock 自己在修改组等待时仍可追问，与 M2 起的行为相同。触点据此提示“正在忙”，不排队。

### 5.3 超时与取消

- 每个请求带 `deadline_ms`；超时返回 `TIMEOUT`，结果未知时标注 `outcome: "unknown"`，Runtime 必须先对账（重新读取状态）再继续。
- `tool.cancel` 只能取消尚未开始执行的请求；已在主线程执行的操作不中途打断。

## 6. 事件流

- `task.event`、`ask.question`、`step.proposed`、`txn.state` 等通知带会话内递增的 `sequence`。
- EditorHost 记录已处理的最大 `sequence`；重连时在 `session.hello.resume` 中提供，Runtime 补发之后的事件。
- 事件超出保留期（默认 1000 条或 24 小时）时，Runtime 返回 `resync_required`，并附带会话完整快照。
- 网络层不承诺 exactly-once；接收方按 `(session_id, sequence)` 去重。

事件类型（`task.event.params.type`）：`text_delta`、`text_done`、`tool_started`、`tool_finished`、`step_state`、`plan_proposed`、`budget`、`validation`、`error`、`session_state`。

## 7. 上下文推送

- `context.update` 由 EditorHost 在相关信号触发后防抖（默认 300ms）发送，只包含变化的部分。
- 内容：`editor_epoch`、活动场景、选中对象、当前脚本路径 / 光标行 / 选区范围、未保存资源列表、新增报错。
- 不推送脚本全文或场景全量；Runtime 需要时通过 `script.read`、`scene.inspect` 拉取。
- `task.start` 附带发起时刻的上下文快照，确保任务依据确定的状态。

## 8. 错误码与幂等

| 错误码 | 含义 | 可重试 |
|---|---|---|
| `PROTOCOL_INCOMPATIBLE` | 协议主版本不兼容 | 否 |
| `AUTH_DENIED` | 鉴权失败 | 否 |
| `INVALID_ARGUMENT` | 参数不符合 Schema 或 Godot 类型 | 否 |
| `PATH_OUTSIDE_PROJECT` | 路径越界 | 否 |
| `DIRTY_RESOURCE` | 受影响资源未保存（批量轨道） | 否 |
| `EDITOR_STATE_CHANGED` | `editor_epoch` 或读集合已变化 | 否，需重新读取 |
| `REVISION_CONFLICT` | 磁盘 revision 冲突 | 否，需重新规划 |
| `UNSUPPORTED_OPERATION` | 不支持的操作或场景结构 | 否 |
| `EDITOR_BUSY` | 编辑器请求队列已满（背压，M2 起） | 是，稍后重试 |
| `POLICY_DENIED` | 策略拒绝 | 否 |
| `POLICY_REQUIRES_APPROVAL` | 需要开发者确认 | 否 |
| `DEVELOPER_DECLINED` | 开发者拒绝 | 否 |
| `EGRESS_DENIED` | 外发策略拒绝 | 否 |
| `EDITOR_DISCONNECTED` | 编辑器断连 | 是 |
| `TIMEOUT` | 超时 | 视 `outcome` |
| `ENGINE_ERROR` | 引擎执行错误 | 否 |
| `PROVIDER_ERROR` / `MODEL_UNAVAILABLE` | 模型服务错误 | 是（退避） |
| `VALIDATION_FAILED` | 验证失败 | 否 |
| `BUDGET_EXCEEDED` | 超出预算 | 否 |
| `RECOVERY_REQUIRED` | 需要人工恢复 | 否 |
| `IO_ERROR` | 文件系统错误：磁盘已满、文件被占用、无权限（M4，R-12）；写入停止，进入恢复 | 否 |
| `SESSION_BUSY` | `task.start` 接着的对话还有任务在运行（M7；此前为 `POLICY_DENIED`） | 是，等任务结束或取消后重试 |

错误码集合以 `common.json` 的 `ErrorCode` 为准（M4 定稿），本表与之逐项对应（合同测试检查）。“可重试”指同一请求原样重发可能成功；其余错误需要改变输入或由开发者处理。错误的 `data.details` 可带补充信息（如修改组中出错的 `operation_index`）。

幂等规则（M4 定稿）：

| 对象 | 键 | 规则 |
|---|---|---|
| `tool.invoke` | `request_id` | 编辑器缓存最近 64 个：同 ID 同参数返回已有结果；同 ID 不同参数返回 `INVALID_ARGUMENT`。Runtime 断线重连后以同一 ID 重发（M2） |
| `edit.apply` / `edit.undo` | `group_id` | 同上；同一修改组只应用 / 撤销一次 |
| 模型的工具调用 | 会话 + 历史位置 + 调用 ID | Runtime 记录在 SQLite：已完成的调用不再执行，直接返回记录的结果 |
| 开发者的决定（`step.*`、`plan.*`、`ask.answer`、`txn.*`） | 步骤 / 计划 / 问题 / 事务 ID | 只对处于等待状态的对象生效；重复的决定返回 `INVALID_ARGUMENT`，不会重复执行 |
| 通知（`step.proposed` 等） | 对象 ID | 编辑器按 ID 去重；重连后 Runtime 原样重发仍在等待的卡片 |
| `task.event` | 会话 + 序号 | 编辑器忽略已显示过的序号（恢复时重放） |
| 批量事务提交 | `txn_id` + journal | 每个文件的进度先写入 journal；中断后只按 journal 继续或恢复，不会重复替换（M4，见 5.6） |

## 9. 版本管理

- 协议版本采用语义化版本：主版本表示不兼容，次版本表示新增可选能力，修订号表示文档与校验修正。
- 新增方法或可选字段：提升次版本，并通过能力名声明。
- 删除或改变字段含义：提升主版本。
- Alpha（M8）之后，同一主版本内不得有破坏性变更；1.0（M10）冻结 `schemas/v2`。

**1.0 冻结（M10，I10-1，2026-11-29）**：
- 协议以 **2.17.0** 发布，去掉开发期间的里程碑后缀。M9 之后没有不兼容的修改，按上面的规则不需要新的主版本。
- **基线**：`schemas/frozen/2.17.0/` 是发布时 `schemas/v2` 的副本，不再修改。测试按 Hash 检查它没有被改动。
- **兼容性检查**（`scripts/schema_compat.py`，CI 中每次都跑）：拿当前的 `schemas/v2` 与最新的基线比较。
  - **允许**（每一项都要登记为功能，并按功能门控，旧的对端不会收到）：
    - 新的 Schema 文件，新的方法、工具或功能；
    - 新的可选字段、新的枚举值、新的 oneOf / anyOf 分支。
  - **破坏性变更**（检查失败）：
    - 删除文件、方法、工具、功能、字段或 `$defs`；
    - 改变 type、const、`$ref`、format、pattern 或任何数值、长度、数量的上下限；
    - `required` 集合有任何变化：新增必填字段会让旧的发送方出错，去掉必填会让旧的接收方出错；
    - 改变 `additionalProperties` / `unevaluatedProperties`；
    - 删除枚举值或 oneOf / anyOf 分支；
    - 注册表条目的方向、类型、控制面标记、Schema 文件、功能、执行位置或风险类别改变；工具少了某个模式；功能的 `since` 改变。
  - 说明、标题、注释、示例与默认值可以随意改。
  - **版本规则**：主版本必须与基线相同。Schema 有任何实质改动时，次版本必须高于基线。
- **发布新的协议版本时**：把当时的 `schemas/v2` 复制为 `schemas/frozen/<版本>/`，并在 `tests/runtime/test_schema_compat_m10.py` 中登记它的 Hash。
- M10 的退出标准“连续两个版本没有破坏性的协议变更”，就是指之后的两个发布都通过这个检查。

**Alpha 兼容承诺与功能协商（M8，协议 2.12）**：
- **主版本不同**：握手被拒绝（`PROTOCOL_INCOMPATIBLE`）。**主版本相同、次版本不同**：可以连接，双方只使用两边都支持的功能。
- **功能表**：`registry.json` 的 `features` 列出每个功能及引入它的次版本（`suggest` 2.4、`execute` 2.6、`project_settings` 2.7、`batch` 2.8、`validation` 2.9、`running_game` 2.10、`touchpoints` 2.11、`negotiation` 2.12、`setup` 2.12、`levels` 2.12、`ask_batch` 2.12、`conversations` 2.13、`api_reference` 2.14、`mcp` 2.15、`semantic_diff` 2.16、`skills` 2.17、`locale` 2.18）。一条连接的共同功能 = 引入版本不高于两边较低次版本的全部功能。这只靠双方的协议版本号就能算出，所以 2.12 之前的编辑器与 Runtime 也适用。
- **Runtime 一侧**：握手结果带 `features`（共同功能）；模型只会看到连接的编辑器支持的工具（工具在注册表中标明所需的 `feature`）；即使模型调用了也被拒绝（`UNSUPPORTED_OPERATION`，说明需要哪个功能、从哪个版本起），请求不会到达编辑器；编辑器不支持的模式（`task.start` 的 `mode`）被拒绝；编辑器不支持批量事务时修改组留在编辑器中应用。
- **编辑器一侧**：使用握手结果中的 `features`；旧 Runtime 没有这一项时，按其协议版本与编辑器内的功能表副本（`ipc_client.gd` 的 `FEATURE_SINCE`，合同测试保证与注册表一致）推算；Runtime 不支持的功能（例如触点）不发出，改为提示更新。
- 新增可选字段或方法时：提升次版本，在功能表中登记，并按上面的规则门控。
- 模型工具 `api.lookup`（AGENT.md 7.1）只在 Runtime 中执行，不是协议消息，不随协议版本变化；它向编辑器查询的 `classdb.describe` 属于功能 `api_reference`（2.14），旧编辑器没有这个功能时只查 Runtime 的参考。

版本记录（注册表 `protocol_version`；开发期间带里程碑后缀，如 `2.10.0-m6`；2.17.0 起发布的版本不带后缀）：

| 版本 | 里程碑 | 新增 |
|---|---|---|
| 2.0.0 | M0 | 握手、`tool.invoke`、上下文、事件流的子集；6 个方法、9 个工具 |
| 2.1.0 ~ 2.3.0 | M1 | 运行时骨架与生命周期、按编辑器实例的发现文件、问答模式、最低外发控制 |
| 2.4.0 / 2.5.0 | M2 | 建议模式：修改组 `edit.apply` / `edit.undo`（5.4）、修改类工具、步骤消息、`blob.get`；`lsp.diagnostics` 与应用后验证 |
| 2.6.0 / 2.7.0 | M3 | 执行模式：计划、提问与等待（5.5）、自主度；开发者修改检测（S-04）、`input.configure` / `project_setting.set` |
| 2.8.0 | M4 | 批量事务（5.6）、编辑器协调 `fs.status` / `fs.refresh`、外发脱敏与查看、预算、错误码定稿 |
| 2.9.0 | M5 | 运行验证与执行授权（5.7）、声明式测试计划、CP-REPAIR、`fs.unsaved`、`audit.report` |
| 2.10.0 | M6 | 运行中的游戏（5.8）：`game.*` / `runtime.*`、`game.state`、探针消息 `probe.json` |
| 2.11.0 | M7 | 从触点发起的任务（5.9）：`task.start` 的 `touchpoint`；错误码 `SESSION_BUSY` |
| 2.15.0 | M9 | MCP 接入（[MCP.md](MCP.md)，功能 `mcp`）：`policy.get` / `policy.update` 的 `mcp`（档位 off / read / suggest、可否开启、已连接的客户端、客户端配置）；`step.proposed` 与 `session.list` 条目的 `source`（如 `mcp:Claude Code`）；agent 通道的方法与 MCP 专用工具 `changes.*` 写入注册表的 `agent_methods` / `agent_tools`，不属于编辑器通道 |
| 2.16.0 | M9 | 语义层 v2（[AGENT.md](AGENT.md) 7.2，功能 `semantic_diff`）：`step.proposed` 的 `semantic`（按场景 / 节点与脚本顶层声明汇总的改动，以及引用了这些文件的其他文件）；模型工具 `project.refs`（引用关系、传递查询、断开的引用；Runtime 执行，不经过编辑器）；MCP `changes.preview` 的结果同样带 `semantic` |
| 2.17.0 | M9 | 工程内的 Skills（[AGENT.md](AGENT.md) 7.3，功能 `skills`）：`skill.list`（编辑器取得 `godotforge/skills/` 中的 Skill 与不合格文件的原因）；模型工具 `skill.load`（Runtime 执行；工程中没有 Skill 时不提供）；任务文字开头的 `/名称` 由 Runtime 解析 |
| 2.18.0 | M10 | 开发者的语言（功能 `locale`）：`session.set_locale {locale: zh / en}`，编辑器在握手之后发送（`session.hello` 的参数不接受新字段，所以是一个新方法）；Runtime 把语言记在编辑器的连接上（重连后保留），之后给开发者看的文字（错误、卡片摘要、状态）与模型的回答都用这种语言。只给模型看的提示词与工具结果仍是中文。与 2.17.0 兼容（`scripts/schema_compat.py`） |
| 2.14.0 | M8 | 引擎 API 参考（AGENT.md 7.1）：`classdb.describe`（功能 `api_reference`），Runtime 的参考中没有的类向编辑器查询；`step.proposed` 的项可带 `api_warnings`（写入检查的提醒，显示在修改组卡片上） |
| 2.13.0 | M8 | 过去的对话（FRONTEND.md 4）：`session.list`、`session.history`（功能 `conversations`）；开发者每次发起任务时的原话按会话记录（`turn`），用于在历史中放回原处 |
| 2.12.0 | M8 | Alpha 兼容承诺与功能协商（第 9 节）：`registry.json` 的 `features`、工具的 `feature`、握手结果的 `features`；首次运行向导 `provider.set_key` / `delete_key` / `configure_local`（功能 `setup`）；执行模式的权限档位与本项目运行授权（功能 `levels`）；一次问多个问题（功能 `ask_batch`） |

## 10. 合同测试与 mock 对端

> **M0 现状（2026-11-12）：** `schemas/v2/` 已包含 M0 子集（6 个方法、9 个工具、注册表 `registry.json`）。合同测试 `tests/contract/test_contract.py` 已覆盖：Schema 自检、注册表一致性、29 个夹具用例、Runtime 工具清单与 GDScript 执行器是否与注册表一致，以及**录制的真实流量**逐条校验（`tests/contract/recordings/`，由 `GODOTFORGE_RECORD` 开启，token 与本地路径已脱敏），另有 5 个故意破坏流量的变异测试，用来证明检查器确实有效。Mock Runtime / Mock Editor 尚未实现（I1-2）。
>
> **M6 现状（2026-11-18）：** 协议 2.10.0。Mock Editor（`tests/support/mock_editor.py`）与 Mock LSP 在 M1 起实现，Runtime 的集成测试对它们运行；Godot 侧不另建 Mock Runtime，而是在真实编辑器中对真实 Runtime 运行（Fake Provider 代替模型）。合同测试除夹具外，逐条校验 CI 中每次新录制的双方真实流量（编辑器套件、真实模型实测），并检查 GDScript 执行器处理的工具与注册表一致。

为了让两侧并行开发，协议轨道（I 轨道）同时交付：

| 交付物 | 用途 |
|---|---|
| `schemas/v2/` | JSON Schema，两侧代码生成或运行时校验的来源 |
| `tests/contract/fixtures/` | 黄金消息夹具：每个方法的合法与非法示例 |
| Mock Runtime | 供 Godot 侧开发：按脚本回放事件、发起 `tool.invoke`、校验收到的消息 |
| Mock Editor | 供 Agent 侧开发：模拟 EditorHost 执行工具（内存中的场景树模型）、推送上下文、模拟开发者回答 |
| 合同测试套件 | 两侧在 CI 中分别对夹具和 mock 对端运行；任何一侧变更都不能破坏夹具 |

## 11. 端到端示例

```mermaid
sequenceDiagram
    participant D as 开发者
    participant G as Godot 侧（插件 + EditorHost）
    participant A as Agent 侧（Runtime）
    participant M as 模型
    D->>G: 在 Dock 输入“受伤后加 1 秒无敌”
    G->>A: task.start（模式=执行，附上下文快照）
    A->>M: 上下文 + 工具清单
    M-->>A: plan.propose
    A-->>G: task.event(plan_proposed)
    D->>G: 确认计划
    G->>A: ask.answer / step.apply（控制面，origin=ui）
    A->>M: 继续
    M-->>A: ask_developer（扣血逻辑放哪里？）
    A-->>G: ask.question
    D->>G: 选 B
    G->>A: ask.answer
    M-->>A: node.add（Hurtbox）
    A->>A: PolicyEngine：scene_edit = ask
    A-->>G: step.proposed（diff）
    D->>G: 应用
    G->>A: step.apply
    A->>G: tool.invoke(node.add, base_epoch=17)
    G-->>A: result(new_epoch=18, undo=AI: 添加 Hurtbox)
    A-->>G: task.event(step_state=APPLIED)
```

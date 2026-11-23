# MCP 映射规范

| 项目 | 内容 |
|---|---|
| 工作项 | I9-1（[ROADMAP](../ROADMAP.md)），实现见 A9-1，验证见 P9-1 |
| 状态 | v1 已实现（M9 步骤 2，2026-11-22）；实现中的修正记在第 12 节 |
| 依据 | DESIGN ADR-009（协议可映射为 MCP）、第 2 节的信任边界；[PERIPHERALS.md](PERIPHERALS.md) P6；[PROTOCOL.md](PROTOCOL.md) 4.3（控制面隔离） |

本文规定外部 agent（Claude Code、Cursor 一类的 MCP 客户端）怎样经 MCP 使用 GodotForge 的工具：拓扑、连接与鉴权、工具映射、控制面排除、策略、外发与审计。

## 1. 范围

**M9 做：**
- 传输只做 stdio：MCP 客户端以子进程方式启动桥接进程。
- 能力只做工具（`tools/list`、`tools/call`），不提供 resources、prompts、sampling。
- 会话是**建议模式**：读工具直接返回结果；编辑工具不执行，变成修改组，提交后在编辑器里由开发者应用或拒绝。只开读工具时等同问答模式。

**M9 不做（记录原因）：**
- 执行模式：需要计划、提问、运行授权与修复的往返，这些都要在编辑器里等开发者决定，外部 agent 的回合模型与之不匹配。外部 agent 想“直接改”，由开发者在卡片上应用即可。
- 本机 HTTP 传输：P6 原设想支持；stdio 已覆盖主流客户端，HTTP 需要另外的端口暴露与 token 分发，留到有需求时。
- 运行中的游戏（`game.*`、`runtime.*` 中会改变游戏的工具）：只在执行模式中存在，同上。

## 2. 拓扑

```mermaid
flowchart LR
    C[MCP 客户端] -- stdio JSON-RPC --> B[桥接进程<br/>godotforge_runtime --mode mcp]
    B -- 回环 WebSocket<br/>agent 通道 + MCP token --> R[Runtime]
    R -- 编辑器通道 --> E[Godot 编辑器 + 插件]
    R --> PE[PolicyEngine / ToolGateway]
```

- 桥接进程只翻译 MCP 与 agent 通道，不持有任何项目状态，也不直接读写工程文件。
- 编辑器必须在运行并打开了该工程：编辑器工具在编辑器里执行，修改组的审查也在编辑器里。编辑器没有运行时，桥接进程仍能完成 MCP 握手，但每次工具调用都返回错误“GodotForge 没有在运行：请在 Godot 中打开这个工程并启用插件”。
- 一个 Runtime 同时服务编辑器与若干 MCP 连接；每个 MCP 连接对应一个会话。

## 3. 开启、端点与 token

- **默认关闭**，按工程开启。设置页“MCP 接入”有三档：**关闭 / 只读 / 只读 + 建议修改**。设置由开发者在 UI 中修改（控制面 `policy.update`），存在 Runtime 的工程存储中。
- 开启后，Runtime 写一个端点文件：`<数据目录>/mcp/<工程键>.json` = `{port, token, project_root, pid, protocol_version}`。
  - 工程键：规范化后的工程根目录的 SHA-256 前 16 位。
  - 位置与编辑器的发现文件相同（用户目录下，按用户的 ACL）。
- MCP token 与编辑器 token **不同**。它只能用于 agent 通道，每次 Runtime 启动时重新生成；关闭 MCP 时删除端点文件并断开现有 MCP 连接。
- 桥接进程用 `--project <工程根目录>` 找到端点文件。MCP 客户端的配置里只有命令与参数，**没有 token**；设置页的“复制 MCP 配置”生成这段配置。
- 端点文件不存在、pid 已退出或 token 不被接受时，桥接进程按第 2 节的“没有在运行”处理，下一次调用时重新读取端点文件。

## 4. agent 通道

agent 通道与编辑器通道共用 Runtime 的回环 WebSocket 端口。连接的第一条消息决定角色：`session.hello` + 编辑器 token 是编辑器；`agent.hello` + MCP token 是 agent。其余一律断开。

| 方法 | 方向 | 内容 |
|---|---|---|
| `agent.hello` | 桥接 → Runtime | `{token, client: {name, version}, mcp_protocol}`；返回 `{session_id, access: "read" \| "suggest", project: {name}}` |
| `agent.tools` | 桥接 → Runtime | 返回本连接可用的工具清单（第 5 节的映射结果） |
| `agent.call` | 桥接 → Runtime | `{name, arguments, call_id}`；返回 `{content, is_error}` |
| `agent.bye` | 桥接 → Runtime | 结束会话；未提交的修改丢弃 |

**结构隔离**（PROTOCOL 4.3）：agent 连接由单独的分发器处理，它只认识上表四个方法；其他任何方法（包括所有控制面方法与 `origin.kind = "ui"` 的伪装）都返回 JSON-RPC 错误 `-32601`（`gf_code` 为 `UNSUPPORTED_OPERATION`）。这个分发器不引用控制面的处理代码，合同测试逐个发送注册表中的每个方法来验证。

限制：
- 每个 agent 连接同时只处理一个调用（串行）。
- 单次参数不超过 256 KB。
- 每个会话最多 1000 次工具调用，超过后返回错误，需要重新连接。

## 5. 工具映射

### 5.1 哪些工具

从 ToolGateway 的注册表中取模型可见的工具，再按下表过滤：

| 类别 | 条件 | 例子 |
|---|---|---|
| 读工具 | 档位为“只读”或“只读 + 建议修改”；`modes` 含 `ask` | `editor.context`、`scene.inspect`、`node.inspect`、`script.read`、`errors.read`、`api.lookup`、`project.index`、`project.refs`（M9 A9-2）、`skill.load`（M9 A9-3；`initialize` 的说明中列出工程的 Skills）、`lsp.diagnostics`、`runtime.inspect` / `sample` / `capture`（游戏没在运行时返回对应错误） |
| 编辑工具 | 档位为“只读 + 建议修改”；`modes` 含 `suggest` | `node.add`、`node.set_property`、`script.edit`、`script.create`、`scene.create`、`node.reparent`、`signal.connect`、`script.attach`、`resource.assign`、`input.configure`、`project_setting.set` |
| MCP 专用 | 档位为“只读 + 建议修改” | `changes.preview`、`changes.submit`、`changes.status`（5.4） |
| 不映射 | — | `plan.propose`、`ask_developer`、`validate.run`、`game.*`、会改变游戏的 `runtime.*`（只在执行模式中）；`debug.*`（M0 专用）；全部控制面方法 |

另外，连接的编辑器不支持某个工具的协议功能时，该工具不出现（与内置 agent 相同，PROTOCOL 9）。

### 5.2 命名与参数

- **名称**：注册表名中的 `.` 换成 `_`，如 `scene.inspect` → `scene_inspect`。这样满足常见客户端与模型 API 对工具名的限制（字母、数字、`_`、`-`，不超过 64 个字符）。注册表中不允许出现映射后重名的工具，由测试检查。
- **说明**：用注册表中给模型的说明。另加一句来源说明：“GodotForge：Godot 4 编辑器中正在打开的工程”。
- **`inputSchema`**：工具参数的 JSON Schema，`$ref` 全部展开成自包含的对象（MCP 客户端不会解析我们的引用）。展开后的 Schema 由测试对照原 Schema 校验同一组合法与非法参数。
- **`annotations`**：读工具 `readOnlyHint: true`；编辑工具 `readOnlyHint: false, destructiveHint: false`（它们只产生提议，不改工程）；`changes.submit` 的 `openWorldHint: false`。

### 5.3 结果

- 成功：`content` 为一个 `text` 项，内容是结果的 JSON。协商的 MCP 版本不低于 2025-06-18 时，另外给出 `structuredContent`（同一个对象）。
- 工具层面的失败（参数不符、策略拒绝、编辑器报错、游戏没在运行等）：`isError: true`，文本为 `错误码：说明`，让外部 agent 的模型能看到原因并换一种做法。这与内置 agent 收到的错误相同。
- MCP 协议层面的错误（未知方法、参数不是对象）用 JSON-RPC 错误：`-32601`、`-32602`。
- 截图（`runtime.capture`）：外发策略允许发送截图时，以 `image` 项返回；否则只返回文字说明。

### 5.4 编辑工具与修改组

- 编辑工具的调用交给会话的 `ChangeGroupBuilder`（与内置建议模式相同）：在虚拟副本上算出改动，结果告诉外部 agent“已加入待提交的修改组”，并附上该项的摘要。工程不会被修改。
- 读工具读的是工程的真实状态，不包含待提交的改动。外部 agent 要看自己累积的改动，用 `changes.preview`。
- `changes.preview {}`：返回待提交修改组的各项与文本 diff。
- `changes.submit {title, summary}`：把待提交的修改组定稿（含写入检查的提醒，M8），作为 `step.proposed` 发给编辑器，返回 `{step_id, state: "proposed"}`。
  - `title` 不超过 60 个字符，`summary` 不超过 2000 个字符。
  - 没有待提交的修改时返回错误。
- `changes.status {step_id, wait_seconds?}`：返回修改组状态：`proposed`、`applied`、`rejected`、`taken_over` 或 `undone`；被拒绝时附开发者的理由。
  - `wait_seconds` 不超过 50：这么长足以等到开发者的决定，又在常见客户端的调用超时之内。
- 一个会话同时只有一组修改在等待审查。等待期间再调用编辑工具，返回 `SESSION_BUSY`“上一组修改还在等待开发者审查”。
- 应用、拒绝、接管、撤销只能由开发者在编辑器中操作（控制面）。外部 agent 没有任何途径做这些。

## 6. 策略

- 每个调用都经过同一个 `PolicyEngine`（模式 `suggest`；只读档位用 `ask`）与 ToolGateway 的检查：参数 Schema、路径（只允许 `res://`，排除插件目录与数据目录）、自主度中的 `never`。被拒绝的调用按 5.3 返回。
- 修改组的审查与内置建议模式相同：高影响操作（`project.godot`、自动加载）在卡片上照常标出；多场景写盘走批量事务，需要开发者批准（M4）。
- 预算：外部 agent 的模型费用不经过 GodotForge，不计入预算；调用次数受第 4 节的限制。

## 7. 外发

外部 agent 读到的内容会被发给它使用的模型，这是一种外发。按工程的外发设置处理：

| 外发设置 | MCP |
|---|---|
| 不外发（deny） | MCP 不可开启；已开启的连接在设置改为 deny 时断开 |
| 脱敏（redact） | 每个工具结果按与模型调用相同的规则（内置规则与 `godotforge.toml` 的 `[egress.redact]`）脱敏后再返回 |
| 确认（confirm） | 开发者开启 MCP 即视为同意；设置页写明“MCP 客户端读到的内容会发给它使用的模型” |

最近一次返回给 MCP 客户端的内容记入 `egress.last`（来源标为 MCP 客户端），开发者可以在 Dock 中查看。

## 8. 来源与审计

- 会话来源：`mcp:<客户端名>`，客户端名取自 MCP `initialize` 的 `clientInfo.name`（只保留字母、数字、空格与 `._-`，不超过 64 个字符）。客户端名由客户端自报，只用于显示与审计，不用于鉴权；鉴权靠 token。
- 审计日志中，MCP 会话的工具调用记录带 `source: "mcp:<客户端名>"`（内置 agent 为 `model`）。开发者的决定照常记录。
- 审计报告（`audit.report`）与过去的对话（`session.list`）显示来源。

## 9. 编辑器中的显示

- MCP 会话提交的修改组以 `step.proposed` 到达编辑器，带 `source`。Dock 正在显示别的对话时，标题栏下出现一行“Claude Code（MCP）提交了一组修改 · 查看”，点击切换到该对话。卡片上写明来源。
- 设置页“MCP 接入”一节：
  - 档位选择；
  - “复制 MCP 配置”按钮；
  - 当前已连接的客户端（名称、连接时间）。
  - 关闭 MCP 会断开全部连接。

## 10. 协议变更

GodotForge 协议新增功能 `mcp`（2.15）：

- `policy.update` 参数新增 `mcp: {access: "off" | "read" | "suggest"}`；`policy.get` / `policy.update` 的结果新增 `mcp: {access, available, clients, client_config}`（`available` 为 false 表示外发为 deny、不能开启；`client_config` 是设置页复制的命令与参数）。
- `step.proposed` 与 `session.list` 的条目新增可选 `source`。
- agent 通道的四个方法写入注册表的单独一节 `agent_methods`，有自己的 Schema 与合同测试；它们不属于编辑器通道。

MCP 一侧：
- 支持的协议版本为 `2025-06-18`、`2025-03-26`、`2024-11-05`。按规范协商：客户端请求的版本在列表中时用它，否则回答最新的 `2025-06-18`。
- 能力只声明 `tools`（`listChanged: false`）。
- 消息按 stdio 传输的规定，每行一个 JSON-RPC 消息。桥接进程的日志写到 stderr 与日志文件，不写 stdout。

## 11. 测试

- 合同测试：MCP 握手、版本协商、`tools/list` 的名称与展开后的 Schema、`tools/call` 的成功与 `isError`、JSON-RPC 错误。
- 隔离测试：agent 通道发送注册表中的每个方法（含控制面）均为 `METHOD_NOT_FOUND`；错误的 token、编辑器 token 用在 agent 通道、MCP token 用在编辑器通道都被拒绝；MCP 关闭时端点文件不存在、连接被拒绝。
- 策略：路径越界、`never`、只读档位下的编辑工具都被拒绝；外发为 deny 时不可开启；redact 时结果已脱敏。
- 真实编辑器（P9-1）：脚本客户端经桥接进程完成一个建议模式任务——读场景、提出修改、提交、开发者在卡片上应用、`changes.status` 得到 `applied`；审计中有 `mcp:` 来源。

## 12. 实现中的修正

- agent 通道的未知方法：规范原写 `METHOD_NOT_FOUND`（错误码表中没有这一项），实现为 JSON-RPC 标准的 `-32601`，`gf_code` 为 `UNSUPPORTED_OPERATION`。
- `policy.get` 的已连接客户端放在 `mcp.clients` 中，而不是单独的 `mcp_clients`；另加 `available` 与 `client_config`。
- 客户端配置的命令是 Runtime 自己的 Python 与 `run.py`（`--mode mcp --project <工程根目录>`）：开发环境与发布包（嵌入式 Python）都不需要额外的环境变量。
- `egress.last` 中 MCP 返回的内容记为 Provider `mcp`、模型名为“<客户端名>（MCP 客户端）”（`provider` 字段只允许 Provider 标识）。
- 脱敏在结果转成 JSON 文本之前、对每个字符串进行，否则引号被转义后 `key = "..."` 认不出来。
- MCP 会话的工具行与提交说明作为事件保存，但不实时发给编辑器（否则会混进 Dock 正在显示的对话）；在 Dock 中打开该对话时显示。
- 编辑器重新连接时，MCP 会话正在等待审查的修改组重新发送；被拒绝的理由保存在修改组中，`changes.status` 返回给外部 agent。
- 外部 agent 不必先查 `changes.status`：开发者做出决定后，下一次调用时会话即可提出新的修改。
- 设置页的已连接客户端在打开设置与收到 MCP 修改组时刷新（Runtime 不主动推送）。

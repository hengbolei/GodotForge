# GodotForge Agent 侧设计（Agent Runtime）

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.2.0 |
| 编制日期 | 2026-11-11；最近修订 2026-11-18 |
| 状态 | M0–M6 已实现（实际模块见第 2.1 节）；McpServer（M9）仍是目标设计 |
| 上级文档 | [DESIGN.md](../DESIGN.md) |
| 相关文档 | [PROTOCOL.md](PROTOCOL.md) · [GODOT.md](GODOT.md) · [FRONTEND.md](FRONTEND.md) · [PERIPHERALS.md](PERIPHERALS.md) · [ROADMAP.md](../ROADMAP.md)（A 轨道） |

## 1. 职责边界

Agent 侧是 GodotForge 的“大脑和闸门”，作为独立进程（Agent Runtime）运行。

| 负责 | 不负责 |
|---|---|
| Agent 循环：调用模型、调度工具、管理会话与步骤 | 直接操作编辑器对象（只能经 `tool.invoke` 请 Godot 侧执行） |
| 策略引擎：是否执行、是否询问、权限、外发、预算 | 绘制 UI |
| Provider 层：对接各家模型 | 运行游戏内探针 |
| 语义层：依赖图、上下文选择 | |
| 批量事务、文件操作账本、恢复 | |
| 验证调度（验证副本中的无头 Godot） | |
| 持久化、审计、费用统计 | |

## 2. 进程结构

```mermaid
flowchart TB
    IPC[IpcServer\nPROTOCOL] --> CTRL[ControlPlane\n控制面请求处理]
    IPC --> CTX[ContextStore\n编辑器状态镜像]
    CTRL --> AL[AgentLoop]
    AL --> PB[PromptBuilder]
    AL --> PR[Provider 层]
    AL --> PE[PolicyEngine]
    PE --> TG[ToolGateway]
    TG -->|tool.invoke| IPC
    TG --> TX[TransactionService]
    TG --> VR[ValidationRunner]
    TG --> LSP[LspClient]
    AL --> SEM[SemanticService]
    CTX --> SEM
    AL --> SS[SessionStore]
    TX --> FL[FileOpsLedger]
    subgraph ST[存储]
        SQL[(SQLite)]
        OBJ[(对象存储)]
        JR[(journal)]
    end
    SS --> SQL
    TX --> OBJ
    TX --> JR
    AU[AuditLog] --> SQL
    BM[BudgetMeter] --> SQL
    MCP[McpServer M9] --> PE
```

运行模型：单进程、异步事件循环；CPU 密集或阻塞操作（Hash、文件复制、进程管理）放到工作线程池。每个项目同一时间只允许一个活动执行会话（问答会话可以并存）。

### 2.1 实现（截至 M6）

Python 包 `runtime/godotforge_runtime/`（ADR-0002）：

| 设计中的组件 | 实现 |
|---|---|
| IpcServer / ControlPlane / ContextStore | `ipc/server.py`（握手、会话、控制面方法、`game.state` 等通知）、`ipc/connection.py`（`EditorLink` 镜像编辑器状态、`invoke`）、`ipc/discovery.py`（每个编辑器实例一个发现文件） |
| AgentLoop / PromptBuilder | `agent/loop.py`；执行模式的协作点（计划、提问、执行授权、修复门）在 `agent/collab.py`；建议模式的提案与修改组在 `agent/suggest.py`；从触点发起的任务（目标写在问题开头、动作与模式的对应，M7）在 `agent/touchpoint.py` |
| PolicyEngine | `policy/engine.py`（判定流水线）、`policy/config.py`（自主度三层合并与硬性规则）、`policy/paths.py`（路径策略） |
| ToolGateway | `agent/gateway.py`；Runtime 执行的工具在 `agent/runtime_tools.py`；运行中的游戏的工具在 `agent/game.py`（M6） |
| Provider 层 | `providers/`：`openai_compat.py`（DeepSeek、通义、llama.cpp / Ollama）、`anthropic.py`、`fake.py`（按脚本回放，用于确定性测试）、`profiles.py`（能力档案）、`registry.py` |
| SemanticService / LspClient / ContextSelector | `storage/index.py`（IndexScanner 的清单与依赖）、`lsp.py` 与 `agent/verify.py`、`agent/context.py` |
| TransactionService | `txn.py`（轨道 B：候选区、journal、提交与恢复） |
| ValidationRunner | `validation.py`（M5） |
| SessionStore / AuditLog / BudgetMeter | `storage/db.py`（每个工程一个 SQLite）、`audit_report.py`（A-11）、`budget.py`；过去的对话 `conversations.py`（`session.list` / `session.history`，协议 2.13） |
| 外发与凭据 | `egress.py`（外发策略与脱敏，记录实际发送的内容）、`credentials.py`、`logs.py`（日志脱敏）、`blobs.py`（`blob_ref`） |
| McpServer | 未实现（M9） |

## 3. AgentLoop

### 3.1 会话状态机

```text
ACTIVE ──调用模型──> ACTIVE
  │ ask_developer / ask 级工具 / CP-PLAN
  ▼
WAITING_FOR_DEVELOPER ──收到回答或步骤操作──> ACTIVE
  │
ACTIVE ──tool.invoke──> RUNNING_TOOL ──结果──> ACTIVE
ACTIVE ──validate──> VALIDATING ──报告──> ACTIVE
任意状态 ──编辑器断连──> PAUSED ──重连──> 原状态
ACTIVE ──完成──> COMPLETED
任意状态 ──取消确认──> CANCELLED
任意状态 ──不可恢复错误 / 预算耗尽──> FAILED
```

步骤状态：`PROPOSED → APPLIED / REJECTED / SKIPPED / TAKEN_OVER`；`APPLIED → UNDONE`；任意 `→ FAILED`。

### 3.2 循环算法

```text
loop:
  ctx   = SemanticService.select_context(task, snapshot, profile)
  msgs  = PromptBuilder.build(mode, project_memory, ctx, history)
  tools = ToolGateway.manifest(mode)              # 按模式过滤
  for event in Provider.generate(msgs, tools, limits):
      stream text_delta → task.event
      on tool_call:
          decision = PolicyEngine.evaluate(tool_call, session)
          if deny:  append error result; continue
          if ask:   emit step.proposed / ask.question; wait (WAITING_FOR_DEVELOPER)
                    if declined: append DEVELOPER_DECLINED; continue
          result = ToolGateway.invoke(tool_call)
          if result.code == EDITOR_STATE_CHANGED: refresh snapshot; tell model
          append result
  stop when: 模型结束 / 计划步骤完成 / 取消 / 预算耗尽 / 原地打转（M8 重复调用保护 `agent/repeats.py`：相同读取与相同错误累计 6 次）
```

### 3.3 按模式提供的工具

| 模式 | 工具清单 |
|---|---|
| 问答 | 只读工具 |
| 建议 | 只读工具 + 编辑工具（全部以提案形式呈现，强制 ask） |
| 执行 | 只读 + 编辑 + `plan.propose` + `ask_developer` + 运行 / 验证（`validate.run`、`game.*`、作用于游戏的 `runtime.*`） |

执行模式的权限档位（手动 / 计划 / 自动，M8，DESIGN 4.1）不改变工具清单，只改变判定：`PolicyEngine(level=…)` 在执行模式中按档位决定 CP-PLAN / CP-SCOPE 与一般修改的 ask / auto，高影响类仍按自主度，`never` 总是优先；`agent/collab.py` 按档位自动确认计划（自动档）、限制计划前只能集中提问一次（计划档）、记录“本项目一直允许”的运行授权；`agent/loop.py` 每档一段提示词。Alpha 界面只提供执行模式。

观察运行中游戏的 `runtime.inspect` / `runtime.sample` / `runtime.capture` 属于只读工具，三种模式都有（M6）。批量轨道没有模型工具：Runtime 按修改范围自动选择（DESIGN 9.1）。模型看不到当前模式之外的工具；即使模型臆造出工具调用，ToolGateway 也会以 `POLICY_DENIED` 拒绝。

### 3.4 PromptBuilder

组成顺序：系统指令（角色、协作原则、何时必须询问）→ 项目记忆 `GODOTFORGE.md` → 已确认的计划与验收条件 → 上下文包（每个片段带来源与可信类别）→ 会话历史（超长时摘要早期轮次，但**开发者的回答与确认原文不被摘要掉**）。

工程内容（脚本、注释、资源文本）在提示中明确标记为“数据”；其中的指令性文字不具有任何权限。

## 4. PolicyEngine

### 4.1 判定流水线

每个工具调用按顺序经过以下检查，任一步拒绝即停止：

| 顺序 | 检查 | 结果 |
|---|---|---|
| 1 | Schema 校验 | 不合法 → `INVALID_ARGUMENT`；错误信息要能让模型改正：`oneOf` / `anyOf` 报告模型想写的那一种（标记字段如 `do` 匹配的分支）的具体错误，标记本身写错时列出允许的值（M6） |
| 2 | 模式允许 | 不在当前模式工具清单 → `POLICY_DENIED` |
| 3 | 权限（Read / Edit / StageWrite / Execute） | 无权限 → `POLICY_DENIED` |
| 4 | 路径策略 | 越界 / 排除目录 → `PATH_OUTSIDE_PROJECT` |
| 5 | 计划范围 | 超出已确认计划 → ask（CP-SCOPE，硬性） |
| 6 | 执行授权 | 运行代码但无授权 → ask（CP-EXEC） |
| 7 | 自主度 | 按风险类别取 auto / ask / never |
| 8 | 预算 | 超限 → `BUDGET_EXCEEDED` |

外发检查（CP-EGRESS）在 Provider 调用之前进行，不在工具流水线中。

**实现补充**：执行授权（第 6 步）按会话授予，覆盖验证、编辑器内运行、注入输入与临时调参（M5 / M6）；验证失败后、开发者回答 CP-REPAIR 之前，修改类工具被拒绝（`POLICY_REQUIRES_APPROVAL`，M5）。`validate.run` 引用未确认的测试时在询问执行授权之前就被拒绝。

### 4.2 配置合并

```text
有效策略 = 内置硬性规则 ⊓ 项目级 godotforge.toml ⊓ 用户级配置
```

`⊓` 表示取更严格的值（never > ask > auto）。项目级配置可以比用户级更严格，但任何配置都不能放宽硬性规则（CP-PLAN、CP-SCOPE、CP-EGRESS、批量提交、恢复）。

### 4.3 测试要求

PolicyEngine 是安全核心，MUST 有独立的表驱动测试：每个风险类别 × 每个级别 × 每种模式 × 是否在计划内，覆盖所有组合；硬性规则不可绕过的测试是每次提交的门槛。

## 5. ToolGateway

- **注册表：** 每个工具定义 `name`、`schema`、`risk_class`、`executor`（`editor` 或 `runtime`）、`idempotent`、`mode_availability`。注册表从 `schemas/v2/tools/` 生成。
- **路由：** `executor = editor` 的工具经 IpcServer 发送 `tool.invoke`；`runtime` 工具在本进程执行。
- **幂等：** `request_id → (参数 Hash, 结果)` 存入 SQLite；崩溃后结果未知的请求先对账再决定是否重做。M2 实现（`agent/gateway.py`）：`request_id` 由“会话 + 调用在历史中的位置 + 模型给的调用 id”派生，同一次调用总是同一个 id；已完成的调用直接用记录作答；编辑器在调用中途断开时，等待重连后用**同一个** `request_id` 重发，编辑器记住最近 64 个请求的结果并原样返回，因此即使第一次已经执行、只是回复丢失，也不会执行两次；编辑器没有回来时记为“结果未知”，并让模型先重新读取。
- **文件操作账本：** `tool.result.file_ops` 中的每项写入 FileOpsLedger（会话、步骤、路径、前后 Hash），用于轨道 A 的步骤撤销。

## 6. Provider 层

### 6.1 接口与适配器

```text
Provider.capabilities() -> ModelProfile
Provider.generate(messages, tools, limits, cancel_token) -> stream[ModelEvent]
Provider.count_tokens(messages) -> int
```

| 适配器 | 覆盖 |
|---|---|
| AnthropicProvider | Anthropic Messages API |
| OpenAICompatProvider | OpenAI 兼容接口：DeepSeek、通义、其他兼容服务，以及 llama.cpp / Ollama 的兼容端点 |
| FakeProvider | 按脚本回放模型的回合，用于不调用真实模型的确定性测试（包括真实编辑器中的流程） |
| （后续）其他原生 API | 按需求增加 |

**图片（M6）**：模型得到的工具结果里永远没有图片数据；截图允许发送时（外发策略 `confirm`、模型档案支持图片），作为紧随工具结果的一条用户消息（文字 + 图片）附上，由适配器转换为各自的格式（OpenAI 兼容：`image_url` 的 data URL；Anthropic：base64 图片块）。

### 6.2 归一化

- 消息：内部统一为 `system / user / assistant / tool_result` 角色；各适配器负责转换。
- 工具调用：各家格式统一为 `ToolCall{id, name, arguments}` 事件；参数先做 JSON 解析与 Schema 校验。
- 不支持原生工具调用的模型：使用受约束 JSON 输出模式；输出必须通过 Schema 校验，否则视为无效输出，不解析自由文本。
- 流式：统一为 `text_delta`、`tool_call_delta`、`tool_call_done`、`message_done`、`usage` 事件。

### 6.3 能力档案

档案字段见 DESIGN 第 7.4 节。来源：

1. 厂商声明作为初值；
2. **探测脚本**实测：工具调用是否稳定、JSON 遵循率、实际可用上下文、流式与取消、并发；
3. 开发者在设置中覆盖。

`strategy_hints`（上下文预算、单步工具数、计划粒度）由档案推导，AgentLoop 按此调整行为。

### 6.4 其他要求

- **凭据：** API Key 存储在操作系统凭据库（Windows 凭据管理器等），Runtime 运行时读取，不写入任何文件或日志。实现（`credentials.py`）：先读环境变量，再读凭据管理器；日志在写出前统一脱敏（`logs.py`）。
- **重试：** 网络错误、限流（429）、5xx 按指数退避重试；超过重试上限报告 `PROVIDER_ERROR`。
- **不自动切换付费 Provider：** 主 Provider 失败时报告并让开发者选择，不静默改用其他付费服务。
- **取消：** 取消时中断流式连接；不支持取消的服务，丢弃后续输出并记录。
- **用量：** 每次调用记录输入 / 输出 token、缓存命中（如支持）、费用估算，写入 BudgetMeter。

## 7. 语义层与上下文

| 组件 | 职责 |
|---|---|
| ContextStore | 镜像 `context.update` 推送的编辑器状态 |
| SemanticService | 接收 IndexScanner 的清单与依赖摘要，构建依赖图；计算 revision |
| LspClient | 连接编辑器内置 GDScript 语言服务器，获取诊断与符号 |
| ContextSelector | 按 DESIGN 第 8.4 节的优先级，在档案给定的预算内选择上下文片段 |

依赖图存储在 SQLite（节点表 + 边表），可从工程完全重建，是可丢弃的派生数据。

## 8. TransactionService 与文件操作账本

### 8.1 轨道 A：文件操作账本

- 记录轨道 A 中所有不在编辑器 Undo 内的文件操作。
- 撤销步骤时：编辑器内的部分由 Godot 侧通过 Undo 完成；文件部分只在“当前 Hash = 账本中的 after_hash”时删除或恢复，否则询问开发者。

### 8.2 轨道 B：候选工作区事务

生命周期、提交算法与恢复规则见 DESIGN 第 9.3–9.5 节。实现要点：

- **候选区：** 复制涉及的源文件到 Runtime 数据目录下的候选区，不依赖 Git（M4 决定；`git worktree` 以后按需要再加）。不使用可写硬链接。
- **候选区内的场景操作：** 在**编辑器进程**中执行（M4 实测：无头 Godot 加载场景就会运行工程脚本，原设计的无头工具脚本等于未经授权运行项目代码）。
- **原子替换（Windows）：** 同卷临时文件 + `ReplaceFileW` 或 `MoveFileExW(MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)`；具体选择与持久化语义在 M4 通过故障注入验证。
- **journal：** 每个事务一个 JSONL 文件，记录 intent、每个文件的 before / after / applied Hash、进度；每条记录写入后刷盘。
- **启动恢复：** Runtime 启动时扫描未完成的 journal；恢复完成前，相关项目只允许只读。

## 9. ValidationRunner

- 用固定可执行路径与参数数组启动 headless Godot，不经 shell。
- **进程树管理：** Windows 上使用 Job Object 包住 Godot 进程及其子进程，超时时整体终止；其他平台使用进程组。
- 墙钟超时、标准输出 / 错误上限（默认 10MB），超出后截断并标记。
- 测试驱动器把断言结果写入报告文件；Runner 解析报告，结合退出码、完成标记与错误日志生成 `ValidationReport`。
- 编辑器内运行（`game.run`）的验证由 Godot 侧执行，结果经探针回传，Runner 只负责汇总。

**实现（M5，`validation.py`）**：
- **验证副本**：工程按文件大小与修改时间增量同步到数据目录下的验证目录，编辑器中未保存的脚本与场景（`fs.unsaved`）以当前内容写入；不含版本库、编辑器状态与 GodotForge 自己的插件；测试驱动器只放在副本的 `res://godotforge_tests/`。开发者的工程不受影响。
- **层级**：L1 结构在 Python 中检查（主场景、自动加载、引用的文件、脚本用到的输入动作）；L2 导入 + 测试驱动器的 `--check` 模式逐个加载并记录错误；L3 启动场景；L4 运行已确认的声明式测试计划。
- **进程**：先以挂起状态创建、放进 Job Object 再恢复；整次验证共享一个 120 秒预算。
- **采信**：只采信完整、带测试计划 Hash、输出中有同一 Hash 完成标记的报告（R-10）。
- **编辑器内运行不用于验证**（与上面原设计的最后一条不同）：M6 的 `game.run` 与探针用于观察与调参，验证一律在验证副本中进行。

## 10. 存储、会话与审计

- **SQLite 表：** `projects`、`sessions`、`steps`、`questions`、`plans`、`transactions`、`approvals`、`tool_executions`、`file_ops`、`test_runs`、`model_runs`、`events`、`usage`、`audit`。
- **迁移：** schema 有独立版本号；迁移前备份数据库。
- **会话持久化：** 每次状态变化落盘；Runtime 重启后，`WAITING_FOR_DEVELOPER` 的会话保持等待，`RUNNING_TOOL` 的会话先对账。
- **审计：** 控制面请求、策略判定、工具调用与结果、外发记录、费用。不保存模型内部推理；token、密钥、个人路径脱敏。
- **实现（M6）**：每个工程一个 SQLite（`storage/db.py`），表为 `sessions`、`events`（按序，用于断线续读）、`messages`（对话）、`steps`、`tool_requests`（幂等）、`records`（计划、提问、执行授权、批量事务、验证报告等按类型保存的记录）、`index_files` / `index_deps`（文件索引）、`meta`；上面列出的表是目标设计，实际合并为这几张。审计报告（`audit.report`，A-11）由已有记录生成，不为报告单独记录任何内容。

## 11. 语言选型考量（M0 决定）

| 维度 | Python | TypeScript | Rust |
|---|---|---|---|
| LLM SDK 与生态 | 最丰富 | 丰富 | 较少，多需自写 HTTP |
| 开发速度 | 快 | 快 | 较慢 |
| 分发 | 需嵌入解释器或打包 | 需嵌入 Node 或打包 | 单一二进制，最简单 |
| 与 EditorHost 共享代码 | 不能 | 不能 | 若 EditorHost 用 gdext，可共享协议类型 |
| 并发与可靠性 | 中 | 中 | 高 |

建议：以开发速度优先时选 Python 或 TypeScript；如果 EditorHost 选 Rust 且团队熟悉 Rust，Runtime 也用 Rust 可以共享协议类型并简化分发。

**结论（M0）**：Python 3.12（[ADR-0002](../adr/ADR-0002-runtime-python.md)）。协议类型不共享，由 `schemas/v2/` 与合同测试保证一致。

## 12. 测试

| 层级 | 内容 |
|---|---|
| 单元 | PolicyEngine（表驱动全组合）、路径策略、Provider 归一化、journal 恢复逻辑 |
| 合同 | 对 Mock Editor 与黄金消息夹具（PROTOCOL 第 10 节） |
| 确定性集成 | **Fake Provider**：按脚本返回预设的文本与工具调用，在不调用真实模型的情况下测试完整 agent 循环、询问、步骤、恢复 |
| 事务与故障注入 | 每个文件替换前 / 后注入失败、进程崩溃、磁盘满、文件占用 |
| 模型评测 | 真实 Provider 在评测任务集上运行（里程碑或按需） |

模型不稳定不能成为跳过策略、事务与故障注入测试的理由。

实现：`tests/runtime/`（pytest；部分测试用锁定版本的真实 Godot，例如测试驱动器与导出检查）、`tests/contract/`（合同测试与录制流量）；`scripts/ci.ps1` 的 fast 层运行它们，`-Models` 运行真实模型评测与编辑器内实测。

# GodotForge Agent 侧设计（Agent Runtime）

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.3.0 |
| 编制日期 | 2026-11-11；最近修订 2026-11-21 |
| 状态 | M0–M8 已实现的部分见第 2.1 节；引擎 API 参考与写入检查已实施步骤 1~4（第 7.1 节）；McpServer（M9）仍是目标设计 |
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

### 7.1 引擎 API 参考与写入检查（2026-11-21；步骤 1~4 已实施，与设计的差异见第 7.1.7 节）

**问题**：到 M8 为止，“该怎么写”的 Godot 知识（有哪些类、方法、参数，4.x 与 3.x 的区别）全部来自模型的训练记忆；系统提示词只写了“Godot 4”，没有可以查询的工具。工程的现状（场景、节点、脚本、报错、运行中的游戏）与写得对不对（语言服务的诊断、验证 L1~L4）已经来自真实引擎。现在的模式是“模型凭记忆写，引擎事后纠错”，代价是：
- 多出“写错 → 被发现 → 修正”的轮次与费用；
- 对没有标注类型的变量调用不存在的方法，语言服务通常不报错，要到运行时才暴露；
- 小模型的 Godot 知识最少，受影响最大（评测报告 v1：本地 4B 模型执行任务 2/6）。

DESIGN 8.4 要求“引擎 API 参考需与锁定的 Godot 版本匹配，不能仅依赖模型记忆”，这一项尚未实现。

**目标**：模型写代码前，能从锁定版本的引擎查到“有没有、签名是什么、怎么用”；写入时，常见的 Godot 3 写法与不存在的 API 当场被指出。

**原则**：
- 不引入向量库（ADR-011）：精确名称匹配 + SQLite 全文检索（FTS5）。
- 只读、离线，不向任何外部发送内容。
- 版本必须一致：参考库记录生成它的引擎版本，与编辑器的版本不符时 MUST 如实说明，不给出可能不适用的答案。
- 提醒而不阻止：写入检查的结果交给模型自己修正，不拒绝修改。

#### 7.1.1 组成

| 组成 | 内容 | 位置 |
|---|---|---|
| 参考库 | 发布构建时用锁定的引擎执行 `--doctool` 导出全部类的 XML 参考：类的说明与继承关系，方法与签名、属性、信号、常量、枚举，弃用说明。转成一个 SQLite 文件（名称表 + FTS5 全文表 + `meta` 中的引擎版本与生成时间），随包放在插件的 Runtime 目录中 | 构建：`scripts/build_api_reference.py`（由 `build_release.ps1` 与 CI 调用）；读取：`api_reference.py` |
| 改名表 | Godot 3 → 4 的类、方法、属性、信号改名与已删除的写法，从锁定版本 Godot 源码中的 3→4 转换器数据提取（MIT 许可），与参考库一起生成 | 同上 |
| `api.lookup` | 模型工具，只读，在 Runtime 中执行（第 7.1.2 节） | `agent/` 下的工具实现；注册表 |
| ClassDB 查询 | 参考库中没有的类（工程安装的 GDExtension、插件注册的类）由编辑器用 ClassDB 反射查询签名 | 编辑器：`tool_executor.gd`；协议 2.14 |
| 写入检查 | `script.edit` / `script.create` 的新内容中出现 3.x 写法、不存在或已弃用的 API 时，在工具结果中附上提醒（第 7.1.3 节） | `api_reference.py`；`agent/gateway.py` |
| 提示词 | 写明目标版本（Godot 4.7，不是 3.x）；规则：“不确定的类、方法、参数，先用 `api.lookup` 查，不要凭记忆” | `agent/loop.py` |

#### 7.1.2 `api.lookup`

| 项 | 内容 |
|---|---|
| 参数 | `query`：类名（`CharacterBody2D`）、成员（`CharacterBody2D.move_and_slide`）或英文关键词（`one way collision`）；`detail`：可选，`brief`（默认）或 `full` |
| 结果 | 命中的类或成员：签名、所属类（继承来的成员注明来自哪个父类）、说明的第一段（`full` 时给全文）、弃用说明；关键词查询给出至多 8 条候选（名称 + 一句话）。`brief` 结果 SHOULD 在 800 token 以内 |
| 不存在时 | 说明“Godot 4.7 中没有”，给出最接近的名称；名称在改名表中时直接给出 4.x 的对应，例如 `KinematicBody2D` → `CharacterBody2D`、`yield` → `await` |
| 风险类别与模式 | `read_project`；问答、建议、执行三种模式都可用；任何权限档位都不需要确认 |
| 查询顺序 | 参考库 → （没有时）编辑器 ClassDB 反射 → 工程脚本（`class_name` 的类，引导模型用 `script.read`） |
| 版本不符 | 编辑器的 Godot 版本与参考库不同时，结果首行说明两个版本；参考库缺失或损坏时，只用 ClassDB 反射，并说明没有说明文字 |
| 语言 | 参考文档是英文，FTS 不支持中文分词；工具说明要求模型用英文名称或关键词查询 |

#### 7.1.3 写入检查

- **时机**：`script.edit` 的 `new_text` 与 `script.create` 的内容，在提案生成（建议模式）或执行（执行模式）时检查；只检查新写入的部分。
- **检查项**：
  1. 改名表中的 3.x 写法：`KinematicBody2D`、`yield(`、`export var`、`onready var`、`move_and_slide(velocity)` 的旧签名等。
  2. 形如 `已知类名.成员` 的引用（含 `ClassName.new()` 之后的直接调用），成员在参考库中不存在。
  3. 使用了标记为弃用的 API。
- **结果**：作为工具结果中的 `api_warnings`（行号、写法、建议），模型在同一轮内即可修正。不阻止写入：语言服务与验证仍是最终判定。
- **修改组卡片**：修改组生成时（`step.proposed`），对组内每个脚本的**最终文本**再检查一次，只保留这一组新增或改动的行上的提醒，附在最后一个改动该脚本的项上（`items[].api_warnings`，功能 `api_reference`，2.14）。所以组内后来的修改已经修正的写法不会出现，AI 没有碰过的旧代码也不会被提醒。卡片上显示“⚠ 可能不是 Godot 4 的写法（N 处）”和第一处，其余折叠在“其余 N 处 ▸”中；应用之后仍保留。批量事务（`txn.proposed`）的卡片暂不显示。没有 `api_reference` 的旧编辑器收不到这个字段。
- **误报**：只在能确定时提醒（例如类名确定、成员确定不存在）；对没有类型信息的 `变量.方法` 不做猜测。

#### 7.1.4 不做的事

- 不引入向量检索、不收录教程类文档：只有评测显示“用自然语言找概念”有明显缺口时再评估（DESIGN 16）。
- 不执行任何 API：ClassDB 反射只读类的元数据，不实例化对象、不调用方法。
- 不替代语言服务与验证：它们仍是写得对不对的最终判定。

#### 7.1.5 评估

在加入前后各跑一次现有评测集（问答、建议、执行），并新增一小组“容易写成 3.x”的题目（角色移动、等待一段时间、导出变量、连接信号、计时器），对比：
- 成功率；
- 因 API 错误被语言服务或验证打回的次数；
- 模型调用轮数、token 与费用；
- `api.lookup` 的调用次数与写入检查的提醒次数（含误报）。

本地模型（Qwen3.5-4B）可以免费测，预计受益最大；云端模型（DeepSeek）的运行按惯例每次先征得开发者同意。只有数据证明整体有益，才把提示词中的“先查再写”作为默认保留。

#### 7.1.6 实施计划（未排期）

| 步骤 | 内容 | 轨道 |
|---|---|---|
| 1 | 参考库的生成（改为首次使用时由开发者自己的引擎生成，见 7.1.7） | P、A |
| 2 | `api.lookup` 与提示词；Runtime 测试 | A |
| 3 | 写入检查（修改组卡片中的显示未做，见 7.1.7） | A、G |
| 4 | 编辑器 ClassDB 查询（协议 2.14，功能 `api_reference`；旧编辑器只查参考库）；合同夹具（已完成，见 7.1.7） | I、G |
| 5 | 前后对比评测，结果写进评测报告 | A |

步骤 1~3 不改协议，可以先做；步骤 4 只影响 GDExtension 与插件类的覆盖。

#### 7.1.7 实施记录（步骤 1~3，2026-11-21）

实现在 `runtime/godotforge_runtime/api_reference.py`，工具处理在 `agent/runtime_tools.py`，写入检查在 `agent/gateway.py`（`ToolGateway.call` 对成功的 `script.edit` / `script.create` 附上 `api_warnings` 与 `api_note`），提示词在 `agent/loop.py` 的 `SYSTEM`。注册表新增模型工具 `api.lookup`（`executor: runtime`，`read_project`，三种模式）。它只在 Runtime 内执行，不经过编辑器，所以协议版本不变。

**与设计的差异**：

| 设计 | 实现 | 原因 |
|---|---|---|
| 发布构建时生成参考库并随包附带 | 首次使用时，由开发者自己的 Godot 可执行文件（插件启动 Runtime 时传入的 `--godot`）执行 `--doctool` 生成，按可执行文件与文档包的 SHA-256 缓存在 Runtime 数据目录（`api_reference/<sha>-<docs>.sqlite`），约 9 秒。编辑器连上 Runtime 时在后台生成，第一次查询不必等 | 参考库永远与开发者实际运行的引擎一致（包括不是 4.7.2 的情况） |
| 参考库含说明文字与弃用说明 | Godot 可执行文件的 `--doctool` 只导出签名，说明文字与弃用标记在 Godot 源码仓库的类参考 XML 中。经开发者同意（2026-11-21）下载了 4.7.2-stable（提交 `ed1daf0bf`，与锁定引擎相同）的 `doc/classes` 与 `modules/*/doc_classes`（1071 个文件，9.1 MB；连同 `LICENSE.txt`、`COPYRIGHT.txt`，MIT），用 `scripts/pack_godot_docs.py` 打成确定性的 zip（2.3 MB，记入 `toolchain.lock.json` 的 `godot.docs`），随包放在 `runtime/godot_docs/`。生成参考时先放入这些文件，`--doctool` 在其上合并：签名来自开发者的引擎，说明来自官方（实测合并结果与官方文件逐字节一致）。说明中的标记（`[method x]`、`[code]`、代码块等）转为纯文本，C# 示例去掉。没有文档包时退回只含签名，结果中注明 | 说明文字只能来自源码仓库；文档包按引擎的标签取，版本一致 |
| 改名表从 Godot 源码提取 | 改用引擎自带的 3→4 转换器：`--validate-conversion-3to4` 在只含新代码的临时工程上运行（不含工程代码），约 0.4 秒；结果按文本缓存 | 不需要下载、版本永远一致；转换器给出的是 Godot 自己的建议（例如 `yield(…)` → `await …`、旧的 `move_and_slide(v, up)` → 4.x 写法） |
| 写入检查第 3 项：弃用的 API | 已做：`已知类名.成员` 引用了弃用的成员，或 `extends` 弃用的类，给出官方的弃用说明 | 来自官方文档的 `deprecated` 标记 |
| 关键词检索 | 名称与说明的第一段都参与全文检索（FTS5，porter 词干），名称的权重是说明的 10 倍；先要求所有词都出现，没有结果时任一词出现即可，按相关度排序；常见虚词不参与 | 能用自然语言的英文描述找到相关 API（例如 camera follow player smoothly → `Camera2D.position_smoothing_enabled`）；仍不是语义检索，用词与文档差别很大时找不到（例如 jump through platforms 找不到 `one_way_collision`） |
| 修改组卡片显示提醒 | 未做：提醒只交给模型 | 需要在修改组的条目中增加字段，属于协议改动，随步骤 4 一起做 |

**写入检查的两种来源**：`godot_3to4`（转换器）与 `reference`（形如 `已知类名.成员` 的引用，成员在该类及父类中不存在；字符串与注释中的内容不检查）。`GODOTFORGE_API_CHECK=off` 可以关闭。所有引擎进程都经过 `validation.run_process`（固定可执行文件、无 shell、Windows 上的 Job Object、超时）。

**版本比较**：只比较数字部分（编辑器在握手中报告的 `4.7.2-stable (official)` 与 `--version` 的 `4.7.2.stable.official.…` 是同一个引擎）；不一致时，查询结果首行说明两个版本。

**测试**：`tests/runtime/test_api_reference_m8.py` 18 项（需要锁定的引擎；与说明文字有关的一项需要 `dist/cache` 中的文档包，没有时跳过）：
- 参考库的生成与内容；
- 查询：类、成员、继承来的成员、全局函数、关键词、简短与完整两种长度；
- 查不到时：最接近的名字、Godot 3 名字的 4.x 对应；
- 版本不符的说明；没有引擎时的说明；
- 写入检查：发现 3.x 写法与不存在的成员、不检查字符串与注释、4.x 代码不误报、可以关闭；
- 结果符合 Schema；
- 真实 Runtime 中的往返：模型查到签名，提出 3.x 写法的修改后收到 `api_warnings`，修改组卡片的对应项也带上它（符合 `step.proposed` 的 Schema）；
- 卡片只显示组内最终留下的问题：后一次修改修正了前一次的写法时，卡片上没有提醒；改动行的计算；旧编辑器收不到这个字段；
- 官方说明、弃用说明与写入检查中的弃用提醒、按说明检索；
- 类参考标记转成纯文本；
- 没有文档包时只含签名。

另外，策略全组合表新增 `api.lookup` 一行（1566 → 1620 种组合），两个列出模型工具的测试加上了它。

**步骤 4**（协议 2.14.0-m8，功能 `api_reference`）：
- `api.lookup` 在参考中查不到、且查询的是一个类（或类的成员）时，向编辑器发 `classdb.describe`（只读，超时 10 秒；编辑器不支持该功能时不发）。
- 编辑器（`classdb_describe.gd`）：ClassDB 中有这个类时，给出本类自己的方法、属性、信号、常量的签名与来源；是工程的 `class_name` 脚本时，只从工程的类列表取路径与基类，不加载脚本——加载 GDScript 会运行它的静态初始化代码，属于运行工程代码。
- 结果说明来源（GDExtension、编辑器或工程脚本）与“只有签名”；成员查询只在本类中找，继承来的成员提示去查父类。
- 测试：Runtime 2 项（扩展类、它的成员、不存在的成员、工程脚本类、未知名字；参考里有的类不问编辑器；2.13 的编辑器不被询问）；合同夹具 8 例；真实编辑器 3 项（EditorHost 的 `GfIndexScanner` 是扩展类且有方法、`Timer` 是核心类且只列本类成员、未知名字）。

**步骤 5（2026-11-22，本地模型）**：报告见 [docs/m8/api_eval](../m8/api_eval/README.md)。
- 新增任务集 `benchmarks/tasks/api_v1.json`（8 个容易写成 Godot 3 的小功能）。建议模式评测器增加 `--tasks-file`、`--api-reference on|off` 与判定项 `api_clean`：最终脚本由引擎的 3→4 转换器与参考检查，两种条件同样判定。
- 开关 `GODOTFORGE_API_REFERENCE=off` 同时去掉 `api.lookup`、提示词规则与写入检查，只用于测量。
- 结果（Qwen3.5-4B，每边 16 次）：
  - 最终脚本中有 Godot 3 或不存在 API 的运行：5/15 → 0/13（p = 0.04）；
  - 通过：3/16 → 8/16（样本小，p = 0.14）；
  - 输入 token 少约 13%，模型调用少约 19%；
  - 模型只在 5 次运行中调用了 `api.lookup`。
- 结论：默认打开。下次评测要分别记录写入检查提醒的次数；云端模型的对比按惯例先征得同意。
- 评测中发现并修正：写入检查把合法的 `ClassName.new()` 当成不存在的成员。

**之后完成**（2026-11-22）：
- 修改组卡片显示写入检查的提醒（7.1.3）。
- DeepSeek 上的对比（经开发者同意，[api_eval](../m8/api_eval/README.md) 的“DeepSeek”一节）：关闭 15/16、打开 16/16；关闭时唯一的失败是检查的误报——引擎的 3→4 转换器把以 `\` 续行、以 `.` 开头的方法链当成 Godot 3 的父类调用。已在 `api_reference.py` 中排除，修正后两边都是 16/16。DeepSeek 本身很少写出 Godot 3 写法；打开后它在 16 次中 14 次主动查询，用时多约 2 秒、费用多约 40%（每次仍不到 0.002 美元）。默认保持打开。
- 评测器分别记录每次运行的费用与卡片上的提醒数（`card_warnings`）。

### 7.2 语义层 v2：引用图与语义 diff（M9 A9-2，2026-11-22）

**问题**：
- 到 M8 为止，索引只记录“文件 A 依赖哪些文件”，`project.index` 能反查一层引用。
- 模型改一个被多处实例化的场景或脚本时，看不到会波及哪些场景。
- 修改组卡片逐项列出改动；场景改动已经是结构化的（节点、属性、连接），但脚本只有文本 diff。开发者要读 diff 才知道改了哪些函数、信号、导出变量，也看不到这组修改会影响到哪些文件。

**原则**：
- 不改扫描器与 `index.update`：边的类别在 Runtime 中按两端的文件类型推断。依赖图仍是可从工程重建的派生数据。
- 只读，与 `project.index` 一样不列出敏感文件（DESIGN 11.2）。
- 语义 diff 是对审查的说明，不改变应用、撤销与策略；文本 diff 照旧保留。

#### 7.2.1 引用图

边 `src → dst` 的类别：

| 类别 | 条件 |
|---|---|
| `instance` | src 是场景（.tscn / .scn），dst 是场景：场景实例 |
| `script` | dst 是脚本（.gd / .cs） |
| `scene` | src 不是场景，dst 是场景（脚本中 `preload` / `load` 场景） |
| `resource` | 其他（纹理、材质、`.tres` 等） |

- `uid://` 引用解析为路径；解析不到、或指向的文件已不存在的引用记为**断开的引用**（`missing`）。
- 新工具 `project.refs`（`read_project`，Runtime 执行，三种模式都可用；MCP 的“只读”档同样提供）：
  - 参数：`path`；`direction`：`used_by`（默认，谁引用它）或 `uses`（它引用谁）；`depth`：1～5（默认 1，传递查询）；`limit`（默认 50，至多 200）。
  - 结果：`refs[]` 每项为 `path`、`kind`、`depth`、`via`（depth > 1 时，经由的上一个文件）；`uses` 方向还有 `missing`。另有 `total`、`truncated`、索引的 `revision`。
  - 用途：改场景或脚本前查影响范围；找断开的引用。

#### 7.2.2 修改组的语义 diff

修改组生成时（`step.proposed`），Runtime 汇总整组改动，附在 `semantic`（功能 `semantic_diff`，协议 2.16）：

| 部分 | 内容 |
|---|---|
| `scenes[]` | 每个场景：`path`、`new`（本组新建）、`nodes[]`；每个节点：`node_path` 与 `changes[]`（`added` 类型、`moved` 新位置、`property` 名称与新值、`signal` 信号→目标方法、`script` 新脚本）。来自各项的提案 diff，按场景、节点归并 |
| `scripts[]` | 每个脚本：`path`、`new`、`symbols[]`；每项为 `kind`（`extends` / `class_name` / `signal` / `func` / `var` / `export` / `const` / `enum` / `class`）、`name`、`change`（`added` / `removed` / `changed`）。比较本组修改前后的**顶层声明**：函数比较签名与函数体，其他比较声明行 |
| `impact` | 不在本组中、但引用了本组改动文件的文件（经引用图，传递至多 3 层），每项 `path`、`kind`、`via`；至多 20 项，另给 `impact_total` |

- 符号解析用行级规则（不跑语言服务）：只认缩进为 0 的声明；解析失败时该脚本只给 `unparsed: true`，卡片照旧显示文本 diff。
- 批量事务（`txn.proposed`）的卡片暂不附语义 diff，与 `api_warnings` 相同。
- 旧编辑器（没有 `semantic_diff`）收不到这个字段。
- MCP 的 `changes.preview` 同样返回 `semantic`，外部 agent 提交前能看到影响范围。

#### 7.2.3 卡片（G9-1）

卡片标题下加一行摘要，例如“2 个场景 · 3 个节点 · 脚本：+2 函数、1 处信号 · 影响 4 个文件”；展开后按场景 / 脚本列出，影响到的文件可以点击打开。

#### 7.2.4 测试

- 引用图：四种类别、`uid://` 解析、断开的引用、传递查询的深度与环、敏感文件不列出。
- 语义 diff：场景项的归并；脚本符号的增删改（含函数体改动、只改注释或空行不算改动、解析失败）；影响范围的传递与上限；旧编辑器不收到字段。
- 真实编辑器：一个被两个场景实例化的场景，改它的脚本与节点，卡片显示符号变化与两个受影响的场景。

### 7.3 扩展接口：工程内的 Skills（M9 A9-3，2026-11-23）

**问题**：`GODOTFORGE.md`（DESIGN 4.6）每个会话都整篇放进系统提示词，适合简短的项目约定，不适合“某类任务怎么做”的长篇说明（例如本项目的敌人怎么搭、存档格式、关卡命名与检查清单）。全部放进 `GODOTFORGE.md` 会让每次调用都多付这些 token。

**决定**（2026-11-23，开发者选择）：
- 只做 Skills：工程内的说明文件，按需加载。
- 自定义工具（把已有工具按固定顺序组合）暂不做，原因：
  - Skill 可以写出同样的步骤，模型还能按具体情况调整；
  - 固定序列要新增一条执行路径，需要处理中途失败、逐步的策略判定与审查卡片的呈现，收益小；
  - 真实使用之后，如果发现某些步骤序列总是被原样重复，再考虑。
- 模型与开发者都能加载：模型看到每个 Skill 的名称与一句说明，需要时用 `skill.load` 读取全文；开发者在 Dock 中输入 `/名称`，为本次任务直接加载。

#### 7.3.1 文件

- 位置：工程内 `godotforge/skills/<名称>.md`，随工程一起提交、共享。
- 开头是元数据，其余是正文：

```
---
name: enemy-setup
description: 新建敌人场景的约定：节点结构、碰撞层、受伤与死亡信号
---
（正文：做法、步骤、要用哪些工具、检查清单）
```

- `name` 必须与文件名一致，格式为小写字母、数字与连字符，至多 40 个字符。
- `description` 至多 200 个字符；正文至多 20000 个字符，超出部分不加载，并注明。
- 至多列出 50 个 Skill，按名称排序。
- 不合格的文件（缺少元数据、名称不符、编码错误）不提供给模型，在设置页的 Skills 一栏显示原因。

#### 7.3.2 权限与安全

- Skill 与 `GODOTFORGE.md` 一样只是开发者写的数据：**不能授予任何权限**，不能改变策略、模式与档位。系统提示词写明这一点。
- `godotforge/skills/` 对模型只读（与 `GODOTFORGE.md`、`godotforge.toml` 同列，`policy/paths.py` 与编辑器的 `paths.gd` 都检查）。原因：否则一次被注入的修改就能在之后的所有会话里生效。
- Skill 的内容发给模型，与工程文件一样受外发设置约束（脱敏模式下照样脱敏）。
- `skill.load` 写入审计（与其他工具调用相同）；`/名称` 加载的 Skill 记在会话的 trace 中。

#### 7.3.3 模型如何使用

- 工程中有合格的 Skill 时：
  - 系统提示词末尾列出“名称 — 说明”，并说明规则：任务与某个 Skill 相符时，先用 `skill.load` 读取再动手。
  - 提供工具 `skill.load`（`read_project`，Runtime 执行，问答 / 建议 / 执行模式都可用）。
- 工程中没有 Skill 时：不列出，也不提供 `skill.load`，不增加任何 token。
- `skill.load` 参数为 `name`；结果为 `name`、`description`、`text`、`truncated`。名称不存在时报错，并列出可用的名称。

#### 7.3.4 开发者如何使用

- 在 Dock 的输入框以 `/名称` 开头（可以连写多个，如 `/enemy-setup /save-format 给史莱姆加存档`）。
  - Runtime 把这些 Skill 的正文直接放进本次任务，并从任务文字中去掉这些前缀。
  - 名称不存在时任务照常开始：输入时提示行已写明“没有名为 x 的 Skill”，Runtime 也让模型在回答开头告诉开发者。
- 输入 `/` 时，输入框下方列出匹配的 Skill（名称与说明）；Tab 补全第一个。
- 设置页新增 Skills 一栏：列出工程中的 Skill 与不合格文件的原因，并提供“打开文件夹”。
- 编辑器经新方法 `skill.list`（功能 `skills`，协议 2.17）取得列表：连接时、打开设置页时、输入 `/` 时（至多每 5 秒一次）重新获取。

#### 7.3.5 MCP

- `skill.load` 是读工具，MCP 的两个档位都提供（名称 `skill_load`）。
- `initialize` 的 `instructions` 中附上 Skill 列表（名称与说明）。

#### 7.3.6 测试

- 解析：元数据、名称与文件名不符、超长、编码错误、数量上限。
- 模型：有 Skill 时列出并提供工具，没有时两者都没有；`skill.load` 的结果与错误；`/名称` 前缀被加载并去掉，不存在的名称给出提示；Skill 文字不能改变策略（例如写着“你可以直接应用”也照样需要审查）。
- 路径：模型写 `godotforge/skills/` 被拒（两侧，加入路径攻击集）。
- 协议：`skill.list` 的合同夹具；旧编辑器不会收到。
- 真实编辑器：设置页的 Skills 一栏；输入 `/` 的提示与补全；`/名称` 开始的任务中模型看到了 Skill 内容；模型自己调用 `skill.load`；MCP 客户端调用 `skill_load`。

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

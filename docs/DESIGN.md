# GodotForge AI Engine 技术设计文档

> 中文正式技术设计稿 · Software Design Document（SDD）

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.5.1 |
| 编制日期 | 2026-11-12（Asia/Shanghai）；最近修订 2026-11-21 |
| 状态 | M0–M8 已实现（验收证据见 `docs/m0` ~ `docs/m8`；实现与原设计的差异汇总在第 2.4 节）；M9 起的内容仍是目标设计 |
| 面向读者 | 项目负责人、Godot / GDExtension 开发者、Agent Runtime 开发者、测试与安全评审人员 |
| 产品形态 | 嵌入 Godot 编辑器的协作式 AI 开发助手 |
| 基础路线 | Godot 4.x → EditorPlugin + GDExtension → 协作式 Agent → 编辑器深度融合 → 按需引擎增强 |
| 模型策略 | 模型无关：云端 API 与本地模型地位相同 |
| 优先平台 | Windows；后续 Linux / macOS |
| 关联文档 | [ROADMAP.md](ROADMAP.md)（里程碑与四轨道路线） |
| 分册 | [GODOT.md](design/GODOT.md)（Godot 侧）· [AGENT.md](design/AGENT.md)（Agent 侧）· [PROTOCOL.md](design/PROTOCOL.md)（接口协议）· [PERIPHERALS.md](design/PERIPHERALS.md)（外围组件） |
| 实现记录 | 各里程碑：[m0](m0/README.md) · [m1](m1/README.md) · [m2](m2/README.md) · [m3](m3/README.md) · [m4](m4/README.md) · [m5](m5/README.md) · [m6](m6/README.md)；选型记录见 [docs/adr/](adr/) |
| 权威位置 | 仓库内 `docs/DESIGN.md` |

本文描述 GodotForge 的目标架构、模块、协议、数据结构与约束；排期和里程碑见 [ROADMAP.md](ROADMAP.md)。文中的 MUST 表示实现与发布的强制要求，SHOULD 表示允许在记录原因后调整的建议。各版本的主要变化见第 19 节；M0 实测结论汇总在第 2.3 节，M1–M8 实现中对设计的修正汇总在第 2.4 节。

## 目录

1. [目标、范围与产品定位](#1-目标范围与产品定位)
2. [技术基线与设计决策](#2-技术基线与设计决策)
3. [总体架构与端到端流程](#3-总体架构与端到端流程)
4. [交互模型与自主度](#4-交互模型与自主度)
5. [系统分解](#5-系统分解)
6. [接口协议概要](#6-接口协议概要)
7. [数据结构与持久化](#7-数据结构与持久化)
8. [语义层与状态一致性](#8-语义层与状态一致性)
9. [修改执行：双轨、冲突与恢复](#9-修改执行双轨冲突与恢复)
10. [自动验证与修复](#10-自动验证与修复)
11. [权限、执行边界与隐私](#11-权限执行边界与隐私)
12. [仓库组织与工程规范](#12-仓库组织与工程规范)
13. [MVP 定义](#13-mvp-定义)
14. [验收标准与评估方法](#14-验收标准与评估方法)
15. [风险与应对](#15-风险与应对)
16. [演进路线与引擎增强门槛](#16-演进路线与引擎增强门槛)
17. [待决事项与评审清单](#17-待决事项与评审清单)
18. [参考依据](#18-参考依据)
19. [修订记录](#19-修订记录)

## 1. 目标、范围与产品定位

### 1.1 产品定位

GodotForge 是深度嵌入 Godot 编辑器的**协作式 AI 开发助手**。它在开发者做游戏的全过程中随时提供帮助：解释报错、回答引擎问题、审查脚本、提出修改建议、分步实现功能、观察运行中的游戏。

它**不是**“一句话生成整个游戏”的生成器。Agent 不自作主张：遇到方案、设计取舍、需求歧义、范围扩大、高影响操作等关键点时，必须询问开发者，由开发者决定。

核心用户为独立游戏开发者与小型团队。传统场景编辑、Inspector、脚本编辑与 AI 协作并存，AI 的修改与开发者自己的修改使用同一套撤销机制。

### 1.2 设计原则

| 原则 | 含义 |
|---|---|
| 开发者主导 | 关键决策由开发者做出；自主程度由开发者配置；agent 随时可被打断、接手、撤销 |
| 模型无关 | 云端 API 与本地模型平等；模型差异由 Provider 层和能力档案吸收，不写进架构 |
| 原生融合 | 通过编辑器原生 API 感知和修改；改动进入编辑器 Undo 历史；触点遍布编辑器 |
| 证据驱动 | 结论以编辑器状态、引擎诊断、运行结果为依据，不以模型自述为依据 |
| 可恢复 | 任何 AI 修改都可审查、可撤销；批量修改有快照与 journal |
| 隐私可控 | 项目内容是否外发、外发什么，由开发者按项目控制 |
| 无运行时依赖 | 产物是标准 Godot 工程；禁用插件后照常运行；调试探针不进入导出产物 |

### 1.3 目标

| 编号 | 目标 | 可观察结果 |
|---|---|---|
| G-01 | 看到开发现场 | Agent 能读取场景树、选中对象、当前脚本与光标、报错、运行中游戏状态 |
| G-02 | 协作而非代办 | 执行前确认方案；设计决策给出选项；越界时暂停询问 |
| G-03 | 原生修改 | 修改通过编辑器 API 完成，可用 Ctrl+Z 撤销，场景保存后引用完整 |
| G-04 | 可审查 | 每一步都能看到具体 diff，开发者可应用、拒绝或自己改 |
| G-05 | 可恢复 | 批量修改有快照、冲突检测、崩溃恢复与任务级撤销 |
| G-06 | 模型可替换 | 同一任务可在不同云端 / 本地模型间切换完成，并可比较效果 |
| G-07 | 证据验证 | 修改可用引擎导入、解析、运行与断言验证 |
| G-08 | 隐私可控 | 可按项目禁止外发；外发内容可预览；密钥不进入项目和日志 |
| G-09 | 原生兼容 | 禁用插件、停止 Runtime 后工程仍可用标准 Godot 打开和运行 |

### 1.4 范围

**MVP 包含（对应 ROADMAP M1–M5）：** 单用户、单项目、单 Agent 会话；GDScript 插件层与 GDExtension EditorHost；Agent Runtime sidecar；Provider 层（至少 2 个云端 + 1 个本地）；问答 / 建议 / 执行三种模式；`ask_developer` 与关键点策略；可配置自主度；编辑器内 Undo 修改；批量修改事务；L1–L4 验证；权限、路径与外发策略；审计。

**后续包含：** 运行时感知与边玩边调（M6）、全面编辑器触点（M7）、MCP 开放接口与语义增强（M9）、多平台、按需引擎增强（M11）、本地模型微调（M12）。

**不包含：** 以“一句话生成完整游戏”为主要目标；无人值守的长时间自主开发；新渲染器或物理引擎；联网多人实时协作；资产市场；自主训练基础模型；默认运行不可信工程；游戏运行时的 AI 依赖；任意终端命令工具。

## 2. 技术基线与设计决策

### 2.1 基线与已知限制

| 组件 | 选型 / 约束 | 版本策略与验证要求 |
|---|---|---|
| 引擎 | **Godot 4.7.2 stable**（`4.7.2.stable.official.ed1daf0bf`），项目脚本以 GDScript 为主 | 已锁定：二进制副本在 `engine/bin/`，SHA-256 记录在 `toolchain.lock.json`；不宣称兼容其他 4.x 版本 |
| 编辑器 UI 层 | GDScript `@tool` + `EditorPlugin` | 依据官方插件接口 [R1]；API 可用性矩阵见 GODOT.md 第 5 节 |
| 编辑器原生核心 | GDExtension「EditorHost」：**Rust + godot-rust/gdext 0.5.5（`api-4-7`）** | 已确定（ADR-0001）；M0 使用 `x86_64-pc-windows-gnu` 工具链，发布构建目标在 M8 前评估 |
| Agent Runtime | 独立 sidecar 进程：**Python 3.12**，asyncio；依赖 `websockets`、`httpx`、`jsonschema` | 已确定（ADR-0002）；依赖锁定在 `runtime/requirements.txt` |
| 编辑器 ↔ Runtime | **本机 loopback WebSocket + JSON-RPC 2.0** | 已确定（ADR-0003）；M0 实测单次工具往返平均约 8ms |
| 协议定义 | JSON Schema Draft 2020-12，`schemas/v2/`，注册表 `registry.json` | 单一来源；合同测试 `tests/contract/` |
| 模型 Provider | Anthropic API、OpenAI 兼容 API（含 DeepSeek、通义等）、本地推理服务（llama.cpp / Ollama 等） | 每个 Provider 记录实测能力档案；DeepSeek（`deepseek-chat`）在 M0–M6 全程实测；Anthropic 适配器用离线夹具测试；本地 llama.cpp 在 M1 实测。第二个云端与本地模型上的完整场景（A-09）在 M8 |
| 本地模型样本 | 本机已有 `Qwen3.5-4B-Q4_K_M`、`Qwen3.6-35B-A3B-UD-Q4_K_M`，以及 llama-server 与 Ollama | M1 实测 Qwen3.5-4B（只读评测集 v1：14/24）；来源、Hash、模板、许可写入 `models/manifests/` |
| 外部 Agent 框架 | DeepSeek Harness 等 | 非必需；仅作为可选适配器（ADR-003） |
| 存储 | SQLite + 内容寻址对象存储 | SQLite 记录元数据；文件事务由独立 journal 协调 |
| 开发环境 | Windows 11、RTX 4060 Laptop 8GB、32GB 内存、Rust 1.99.1、Python 3.12.10 | M0 实测环境；仅本地 Provider 的性能与此相关 |

以上本地模型名称来自本机文件名，不构成对官方型号、权重来源或许可的独立认证 [R7]。

### 2.2 关键架构决策

| ADR | 决策 | 原因与代价 | 相对 v0.1 |
|---|---|---|---|
| ADR-001 | 先插件 + GDExtension，引擎修改按需进行，优先 `custom_modules` 树外模块 | 复用官方引擎，降低维护成本；接受部分 UI 能力受限 | 增加 GDExtension 层 |
| ADR-002 | 模型无关的 Provider 层 + 能力档案 | 用户可自由选择云端或本地；需要适配各家工具调用格式 | **新增**，取代“本地 Qwen 为主” |
| ADR-003 | Agent 循环由 Runtime 自有；外部 Harness 仅作可选适配器 | 避免被单一框架或厂商绑定；需要自行实现 agent 循环（规模可控） | **改变**，v0.1 以 DeepSeek Harness 为核心 |
| ADR-004 | 协作优先：关键点由策略引擎强制，不完全依赖模型自觉 | 保证开发者主导；代价是交互次数增加，需控制询问疲劳 | **新增** |
| ADR-005 | 编辑器即工具服务器：编辑器进程执行编辑器工具，Runtime 调用 | 编辑器状态只在编辑器进程内操作，符合线程约束。**实现**：通信与工具执行目前都在 GDScript 插件层（ADR-0004、ADR-0005），EditorHost 只做工程索引；按性能数据再评估 | 改变通信方向 |
| ADR-006 | Agent Runtime 作为独立进程 | 网络、模型 SDK、长会话的故障不会拖垮编辑器、丢失未保存场景 | 保留 Bridge 独立进程思路 |
| ADR-007 | 双轨修改：小步修改走 `EditorUndoRedoManager`；批量 / 跨场景 / 需运行验证的修改走候选工作区事务 | 小步体验原生且快；批量修改仍可恢复；代价是两套机制 | **改变**，v0.1 一律走候选工作区 |
| ADR-008 | 控制面在模型之外：批准、提交、恢复、策略修改、外发授权不暴露为模型工具 | 防止提示注入与模型自批 | 保留 |
| ADR-009 | 协议独立：JSON Schema 为单一来源，可映射为 MCP | 外部 agent 可接入；多语言绑定需合同测试 | 增加 MCP |
| ADR-010 | 游戏产物无 AI 依赖；调试探针仅在编辑器调试运行时工作 | 保证原生兼容与导出纯净。**实现**：探针在插件启用期间注册为自动加载项，调试会话外立即停用；导出预设排除 GodotForge（ADR-0006，A-12） | 增加探针约束 |
| ADR-011 | 语义层采用增量索引 + 依赖图，首版不引入向量库 | 可从工程重建；大项目性能在 M9 优化 | 保留 |

本表的 ADR-0xx（三位编号）是架构原则；[docs/adr/](adr/) 中的 ADR-00xx（四位编号）是具体选型记录：[ADR-0001](adr/ADR-0001-gdextension-rust-gdext.md) EditorHost 用 Rust/gdext，[ADR-0002](adr/ADR-0002-runtime-python.md) Runtime 用 Python，[ADR-0003](adr/ADR-0003-transport-websocket.md) 通信用 loopback WebSocket，[ADR-0004](adr/ADR-0004-ipc-stays-in-gdscript-m1.md) 通信模块留在 GDScript，[ADR-0005](adr/ADR-0005-editor-execution-stays-in-gdscript-m2.md) 编辑器侧执行留在 GDScript，[ADR-0006](adr/ADR-0006-probe-autoload.md) 调试探针在插件启用期间作为自动加载项。

### 2.3 M0 实测结论

M0（2026-11-11 至 11-12）在锁定版本上验证了以下设计前提，细节与数据见 [docs/m0/README.md](m0/README.md)。

| 设计前提 | 结论 | 证据 |
|---|---|---|
| 编辑器与 Runtime 分进程、经协议双向调用（ADR-005/006） | 成立：Runtime 作为服务端也能向编辑器发起工具请求；单次往返平均约 8ms | 无模型往返 14/14 |
| AI 修改进入编辑器原生撤销（ADR-007 轨道 A） | 成立：经 `EditorUndoRedoManager` 提交的动作以 `AI:` 名称进入历史，**真实 Ctrl+Z 按键**可撤销（无头 / 有界面均验证） | 行为测试 |
| AI 修改脚本不与开发者冲突 | 成立：修改写入脚本编辑器缓冲区，磁盘不变、标记未保存、一次撤销完整恢复 | 行为测试 |
| `editor_epoch` 冲突检测 | 成立：过期 `base_epoch` 被拒绝 | 往返测试 |
| 用 Godot 内置能力感知代码与报错 | 成立：内置 GDScript LSP 无头模式也会启动，诊断行号准确；`OS.add_logger` 能捕获错误并附带 GDScript 调用栈 | 行为测试 |
| GDExtension 可行（ADR-001） | 成立：gdext 原型在 4.7.2 编辑器中加载，可调用 `EditorInterface` | ADR-0001 |
| 云端 Provider 与工具调用 | 成立：DeepSeek 多轮工具调用 5/5，流式与取消正常 | 冒烟测试 |
| 真实模型驱动真实编辑器 | 链路可用：5 个标准任务 15/15（简单任务、单一模型、每任务 3 次，不代表复杂任务能力） | 能力摸底 |
| 协议以 Schema 为单一来源（ADR-009） | 成立：工具清单由注册表生成，真实流量逐条通过校验，变异测试证明检查有效 | 合同测试 68/68 |

M0 同时得出几条对设计有约束力的教训，已分别写入相关章节：

1. **工具返回信息必须完整。** `scene.inspect` 少返回一个节点名，成功率就从 15/15 掉到 6/15，模型因信息不足停下来询问。工具设计以“模型完成任务需要什么”为准（第 6.2 节）。
2. **评测不要求模型跳过信息收集。** 模型总是先读取编辑器状态再修改，这是合理行为（第 14.3 节）。
3. **编辑器会恢复上次会话打开的场景。** 自动化测试必须清理会话布局；上下文选择不能把 `open_scenes` 全部交给模型（第 8.4 节）。
4. **编辑器中实例化的脚本必须是 `@tool`**，否则 `can_instantiate()` 静默返回 false（GODOT.md）。
5. **新写入的文件不会立即被编辑器识别**（无头模式下尤其如此），文件级操作需要等待扫描或重试（第 9.2 节）。
6. **Schema 生成的工具清单使提示词变长**（每任务输入 token 约 3.5k → 6.6k），需要在给模型看的清单与完整校验之间分层（第 15 节）。

### 2.4 M1–M8 实现中对设计的修正

M1–M8（2026-11-12 至 11-21）按本设计实现，下列各处在实现中经实验或开发者决定做了调整；本文相应章节已同步，细节与证据见各里程碑记录。

| 设计 | 实现 | 原因 | 记录 |
|---|---|---|---|
| EditorHost（GDExtension）承担通信与工具执行（5.2） | 通信、工具执行、Undo 集成都在 GDScript 插件层；EditorHost 只做工程索引扫描 | 编辑器 API 调用在 GDScript 中同样可靠，跨语言边界没有收益；性能数据不需要 | ADR-0004、ADR-0005 |
| 候选区可用 `git worktree`；场景操作由无头 Godot 工具脚本执行（9.3） | 候选区一律复制到 Runtime 数据目录；候选区的场景操作在编辑器进程中执行 | 不依赖 Git；无头 Godot 加载场景会运行工程脚本，属于运行项目代码 | m4 5.5 |
| 轨道由 Runtime 依据工具与范围选择（9.1） | 修改 3 个及以上场景或共 6 个及以上文件走轨道 B；批量事务总是等待开发者批准 | 定出可测的阈值 | m4 5.6 |
| 验证在候选区与编辑器内运行，经探针收集断言（10.3） | 验证一律在**验证副本**（含编辑器中未保存的内容）中无头运行；L4 是开发者确认的**声明式测试计划**（数据，不是代码），由受保护的测试驱动器解释执行 | 不碰开发者的工程；可终止整棵进程树；模型不能写测试代码 | m5 |
| 外发策略 `deny` / `redact` / `allow`（11.3） | 三档名为 `deny` / `redact` / `confirm`（`confirm` 即原设计的 `allow`：照原样发送，每个云端模型首次需确认）；截图在 `deny` 与 `redact` 下都不发送 | 名称说明它仍需确认；图片无法脱敏 | m4 5.1、m6 |
| 调试探针仅在编辑器调试运行时注入（ADR-010） | 插件启用期间注册为自动加载项（开发者确认），调试会话外立即停用；导出预设排除整个插件目录 | 开发者自己按 F5 的运行也要能观察；导出插件看不到已编译的脚本与 GDExtension | ADR-0006、m6 5.7 |
| 磁盘上的脚本按原样读取（6.2） | `script.read` 与修改前检查按脚本编辑器持有的样子读取（CRLF → LF） | CodeEdit 会去掉 `\r`；否则 CRLF 脚本的 `old_text` 永远不匹配 | m6 5.8 |
| Schema 错误原样返回 | `oneOf` / `anyOf` 的错误报告模型想写的那一种的具体错误 | “不符合任何一种”让模型无法改正，同一错误重复 23 次 | m6 5.8 |
| 开发者在三种模式间切换（4.1） | Alpha 界面只提供执行模式；问答与建议留在协议与代码中，触点的“解释”仍是只读问答 | 开发者决定先把一种工作方式打磨好 | m8 5.10 |
| 执行模式每个任务都确认计划，每组修改按自主度审查（4.1、4.2） | 执行模式分三个**权限档位**：手动 / 计划（默认）/ 自动（4.1）。计划档中计划内的修改直接生效，运行授权可以“本项目一直允许” | 实测一个功能要开发者做 13 次决定；计划档降到 4 次 | m8 5.10 |
| 一次只问一个决策（4.3） | `ask_developer` 可以一次带 2–5 个问题；界面仍一题一题地问 | 打断合并成一次，开发者每次只看一个问题 | m8 5.10、5.11 |
| Dock 中的卡片与通知（5.2） | 对话式面板：卡片出现在对话末尾，做完缩成一行；输入框下方是档位与模型 | 开发者反馈：按钮点不到，下一步不明确 | m8 5.9、5.11 |
| Agent 循环按预算与步数停止（AGENT.md 第 3 节） | 另有重复调用保护：相同的读取与相同的错误不原样重复，累计 6 次停下并说明原因 | 本地小模型在两个文件之间来回读取 30 次 | m8 5.6 |

## 3. 总体架构与端到端流程

### 3.1 分层架构

```mermaid
flowchart TB
    DEV[开发者] --> UI
    subgraph ED[Godot 编辑器进程]
        UI[GDScript 插件层\nDock / 底部面板 / 触点 / 交互卡片]
        EH[GDExtension EditorHost\n上下文采集 / 工具执行 + UndoRedo\n脚本缓冲区桥接 / diff 渲染 / 索引扫描]
        EST[编辑器 SceneTree / Inspector\nScriptEditor / 输出面板]
        UI <--> EH
        EH <-->|主线程| EST
    end
    subgraph RT[Agent Runtime 进程]
        AL[Agent 循环\n会话 / 步骤 / ask_developer]
        PE[策略引擎\n自主度 / 权限 / 外发 / 预算]
        TG[工具网关]
        TX[事务服务\n候选区 / 快照 / journal]
        VR[验证 Runner]
        SEM[语义服务\n依赖图 / 上下文选择]
        PR[Provider 层]
        DB[(SQLite / 对象存储 / 审计)]
        MCP[MCP 适配器]
        AL --> PE --> TG
        AL --> PR
        AL --> SEM
        TG --> TX
        TG --> VR
        TX --> DB
        AL --> DB
    end
    CLOUD[云端模型 API]
    LOCAL[本地推理服务]
    GAME[运行中游戏\n调试探针]
    GODOT[Godot headless 进程\n候选区导入 / 验证]
    EXT[外部 Agent]
    EH <-->|loopback IPC + token| AL
    TG -->|编辑器工具请求| EH
    PR --> CLOUD
    PR --> LOCAL
    EH <-->|EditorDebuggerPlugin| GAME
    VR --> GODOT
    TX --> GODOT
    EXT --> MCP --> PE
```

### 3.2 进程与信任边界

| 进程 | 职责 | 信任 |
|---|---|---|
| 编辑器进程 | UI、编辑器状态的唯一操作者、执行编辑器工具 | 受信实现；工程内容视为数据 |
| Agent Runtime | agent 循环、策略、事务、验证调度、Provider 调用、审计 | 受信控制面；模型输出视为不可信输入 |
| 模型（云端 / 本地） | 生成文本与工具调用 | 不可信；所有输出经 Schema 与策略校验 |
| 运行中游戏 / headless Godot | 执行项目代码 | 执行项目代码有风险，受执行授权约束（第 11 节） |
| 外部 Agent（MCP） | 通过 MCP 调用工具 | 与模型同等对待，受同一策略约束 |

编辑器负责活动场景与未保存状态；Runtime 负责磁盘快照、事务与审计。两者通过 `editor_epoch`、内容 Hash 与 revision 建立一致性（第 8 节）。

### 3.3 典型流程

**问答模式：** 开发者提问（Dock 或触点）→ EditorHost 附带当前上下文（选中节点、脚本、报错）→ Runtime 选择上下文并调用模型 → 模型按需调用只读工具 → 回答，并引用文件、行号、节点。

**建议模式：** 与问答相同，但模型产出修改提案 → EditorHost 渲染 diff → 开发者选择应用 / 拒绝 / 我自己改 → 应用时作为一条 Undo 记录执行。

**执行模式：**

1. 开发者描述需求；Runtime 建立会话，读取上下文与项目记忆（`GODOTFORGE.md`）。
2. 需求有歧义时，agent 先澄清（CP-CLARIFY）。
3. Agent 提出计划：步骤、涉及文件、验收条件；**开发者确认或修改计划后才执行**（CP-PLAN）。计划档如此；手动档不要求计划，自动档的计划自动确认（4.1）。
4. 遇到设计取舍时，agent 给出选项与利弊，由开发者选择（CP-DECISION）。
5. 按步骤执行。每一步先经策略引擎判定：auto 直接执行；ask 先展示 diff 等待开发者确认；never 拒绝。
6. 每步执行后，开发者可应用、撤销、跳过或接手。下一步开始前，agent 重新读取受影响状态；发现开发者修改则重新规划，不覆盖开发者修改。
7. 需要超出计划的修改时暂停询问（CP-SCOPE）；高影响操作按策略询问（CP-IMPACT）；运行项目代码需执行授权（CP-EXEC）。
8. 按确认过的验收条件验证；失败时报告原因并提出修复方向，按策略询问（CP-REPAIR）。
9. 结束时输出步骤摘要、改动清单、验证证据与未完成项。

## 4. 交互模型与自主度

### 4.1 三种模式

| 模式 | 允许的工具 | 修改方式 | 典型用途 |
|---|---|---|---|
| 问答 | 只读工具 | 不修改 | 解释报错、讲解 API、审查脚本、分析“为什么不动” |
| 建议 | 只读 + 提案 | 生成 diff，开发者决定是否应用 | 修一个 bug、重构一个函数 |
| 执行 | 全部模型工具（受策略约束） | 分步执行，关键点暂停 | 实现一个功能 |

模式由开发者切换。Agent 可以建议切换模式（例如问答中发现需要修改），但不能自行切换。

**Alpha（M8）**：界面只提供执行模式；问答与建议留在协议与代码中，触点的“解释”仍按问答模式只读运行。执行模式分三个**权限档位**，由开发者在输入框下方选择（Shift+Tab 切换），随 `task.start` 的 `level` 发给 Runtime，由策略引擎判定：

| | 手动 | 计划（默认） | 自动 |
|---|---|---|---|
| 修改前必须有确认的计划（CP-PLAN） | 否 | 是 | 否：计划自动确认，只作进度显示 |
| 一般修改 | 每组都审查 | 计划内的直接生效（可撤销） | 直接生效 |
| 计划外的修改（CP-SCOPE） | — | 审查 | 直接生效 |
| `project.godot` / 自动加载项（CP-IMPACT） | 审查 | 审查 | 审查 |
| 批量事务（多场景写盘） | 批准 | 批准 | 批准 |
| 运行项目代码（CP-EXEC） | 每个会话问 | 问，可选“本项目一直允许” | 不问 |
| 验证失败后修复（CP-REPAIR） | 问 | 问 | 自己修，最多 3 轮 |
| 设计问题 | 随时 | 计划前集中问一次 | 只在无法继续时问 |

在任何档位，自主度设为 `never` 的操作都被禁止；路径边界、预算与 CP-EGRESS 不受档位影响。不带 `level` 的旧编辑器保持 M8 之前的行为。

### 4.2 关键点（Checkpoint）

| 编号 | 关键点 | 触发方 | 默认行为 |
|---|---|---|---|
| CP-PLAN | 执行前的计划确认 | 策略引擎（强制） | 执行模式下每个任务必须确认；M8 起只在计划档（默认），手动档不要求，自动档自动确认（4.1） |
| CP-DECISION | 设计取舍（架构、节点类型、通信方式等） | 模型主动 `ask_developer` | 模型应在存在多个合理方案时询问 |
| CP-CLARIFY | 需求歧义 | 模型主动 | 不确定时先问，不猜 |
| CP-SCOPE | 修改超出已确认计划的文件或范围 | 策略引擎（强制） | 暂停并说明原因（计划档；自动档直接执行） |
| CP-IMPACT | 高影响操作：`project.godot`、Autoload、删除、批量修改 | 策略引擎（按自主度） | 默认询问 |
| CP-EXEC | 运行项目代码（验证、编辑器内运行游戏、注入输入、临时调参） | 策略引擎（按执行授权） | 每个会话首次询问，同意后授权整个会话（M5 / M6 实现）；计划档可选“本项目一直允许”（可在设置中撤销），自动档不问（M8） |
| CP-REPAIR | 验证失败后的修复方向 | 策略引擎（按自主度） | 默认先报告并询问；自动档自己修复，最多 3 轮 |
| CP-EGRESS | 首次向某云端 Provider 外发项目内容 | 策略引擎（强制） | 展示外发范围，开发者确认 |

“策略引擎（强制）”类关键点 MUST 由 Runtime 在模型之外判定，模型无法跳过。“模型主动”类依靠提示与评测约束，并在评测中统计漏问率与多问率（第 14 节）。

### 4.3 `ask_developer` 规范

- 参数：`question`、`options[]`（每项含 `id`、`label`、`pros`、`cons`）、`recommended`（可选）、`allow_free_text`、`context_refs`（相关文件 / 节点）。
- UI 渲染为交互卡片；开发者可选择选项、输入自由文本，或要求“先解释区别”。
- 会话进入 `WAITING_FOR_DEVELOPER`，不设自动超时；会话持久化，编辑器或 Runtime 重启后可继续。
- 模型不能代替开发者回答；回答作为开发者输入记录在审计中。
- 选项数 SHOULD 为 2–4 个；一个问题只问一个决策。
- 计划档中，计划前的设计问题 SHOULD 放进一次调用的 `questions`（2–5 个，M8，功能 `ask_batch`）；第二次提问被拒绝，计划确认后只接受 CP-REPAIR。卡片一次显示一个问题，选完自动进入下一题，最后一题选完一起提交。

### 4.4 自主度策略

每类操作有一个级别：`auto`（直接执行）、`ask`（展示后等待确认）、`never`（拒绝）。

```toml
# godotforge.toml（项目级，可提交到仓库）
[autonomy]
read_project          = "auto"
edit_current_script   = "ask"
edit_other_script     = "ask"
create_file           = "ask"
scene_edit            = "ask"
modify_project_godot  = "ask"
autoload_change       = "ask"
delete                = "never"
run_game              = "ask"
repair_after_failure  = "ask"
```

- 优先级：内置硬性规则 > 项目级配置 > 用户级配置。项目级配置只能比内置规则更严格。
- 硬性规则（不可配置为 auto）：CP-PLAN、CP-SCOPE、CP-EGRESS、批量事务提交、恢复操作。
- 修改自主度属于控制面操作，只能由开发者在 UI 中进行，模型无此工具。
- 执行模式的权限档位（4.1）同样只由开发者选择。档位决定一般修改与计划类关键点；`never` 总是优先，高影响类（`modify_project_godot`、`autoload_change`、`delete`）在任何档位都按本节的级别判定。

### 4.5 步骤级执行与开发者介入

- 步骤是执行与撤销的最小单位。每步记录：意图、工具调用、diff、Undo 记录或事务 ID、验证结果。
- 开发者可对每一步：应用、拒绝、跳过、“我自己改”（agent 暂停，等开发者完成后重新读取）。
- 下一步开始前，Runtime 比较该步读集合的 Hash 与 `editor_epoch`；有变化则重新读取并告知模型“开发者已修改”，必要时重新规划。
- Agent MUST NOT 覆盖开发者在步骤之间做的修改；冲突时询问。

### 4.6 项目记忆

- 项目根目录的 `GODOTFORGE.md` 记录项目约定：目录结构、命名规范、架构原则、禁止修改的区域、偏好的模式。
- Runtime 每个会话加载该文件作为上下文。它是开发者编写的说明，**不能授予权限**；权限只来自策略配置。
- Agent 可以建议向 `GODOTFORGE.md` 添加约定，写入按 `create_file` / `edit` 策略询问。
- Agent SHOULD 遵循项目现有代码风格，而不是按自身习惯改写。

## 5. 系统分解

### 5.1 两大部分与外围组件

系统分为 **Godot 侧**与 **Agent 侧**两大部分，通过 **接口协议**连接，并由若干**外围组件**支撑。每一部分有独立的详细设计文档，并在 [ROADMAP.md](ROADMAP.md) 中对应一条开发轨道。

| 部分 | 运行位置 | 一句话职责 | 详细设计 | 路线轨道 |
|---|---|---|---|---|
| Godot 侧 | 编辑器进程 | “眼睛和手”：界面、感知、在主线程执行带 Undo 的修改；不做决策 | [design/GODOT.md](design/GODOT.md) | G |
| Agent 侧 | Runtime 进程 | “大脑和闸门”：agent 循环、策略、Provider、语义层、事务、验证、审计 | [design/AGENT.md](design/AGENT.md) | A |
| 接口协议 | 两者之间 | 唯一耦合点：JSON-RPC 消息、工具调用、事件流、控制面隔离、版本与合同测试 | [design/PROTOCOL.md](design/PROTOCOL.md) | I |
| 外围组件 | 云端 / 游戏 / headless Godot / 开发者机器 | 模型服务、开发与评测基础设施、调试探针、工具脚本与测试驱动器、安装器、MCP、外部框架适配 | [design/PERIPHERALS.md](design/PERIPHERALS.md) | P |

本文（DESIGN.md）保留跨部分的内容：定位、决策、架构、交互模型、数据结构、一致性、修改执行、验证、安全、验收与风险。分册与本文冲突时，以本文的原则为准，并修正分册。

### 5.2 Godot 侧概要

- **GDScript 插件层：** AgentDock、StepPanel、QuestionCard、Touchpoints、SettingsPage；所有注册内容成对清理。
- **GDExtension EditorHost：** IpcClient、RuntimeLauncher、ContextCollector（含 `editor_epoch`）、ToolExecutor（主线程队列，每帧时间预算）、UndoIntegration、ScriptBufferBridge、FileOps、DiffModel、IndexScanner、DebuggerBridge。**实现（M1–M6）**：除 IndexScanner 外，这些模块都在 GDScript 插件层实现（ADR-0004、ADR-0005）；DebuggerBridge 是 `EditorDebuggerPlugin`，另有运行时面板与探针注册（M6）。
- 依赖的编辑器 API 及其验证状态见 GODOT.md 第 5 节（API 可用性矩阵，M0 交付）。

### 5.3 Agent 侧概要

- **AgentLoop：** 会话与步骤状态机、按模式提供工具、PromptBuilder。
- **PolicyEngine：** 判定流水线（Schema → 模式 → 权限 → 路径 → 计划范围 → 执行授权 → 自主度 → 预算）；硬性规则不可配置放宽。
- **ToolGateway：** 由 Schema 生成的注册表、路由（编辑器 / 本地）、幂等、文件操作账本。
- **Provider 层：** Anthropic 与 OpenAI 兼容适配器（覆盖 DeepSeek、通义、llama.cpp、Ollama 等）、格式归一化、能力档案、凭据库。
- **其他：** SemanticService 与 LspClient、TransactionService、ValidationRunner、SessionStore、AuditLog、BudgetMeter。

### 5.4 外围组件概要

| 组件 | 要点 |
|---|---|
| 模型服务 | 云端由开发者自备 Key；本地经 OpenAI 兼容端点接入；模型 manifest；能力探测脚本 |
| 开发与评测基础设施 | 三层 CI、Fake Provider、Mock 对端、评测任务集（含应询问点标注）与评估器 |
| 调试探针 | 游戏侧经 `EngineDebugger` 消息通道与编辑器通信；插件启用期间作为自动加载项，仅调试会话中生效；导出时排除（ADR-0006） |
| 工具脚本与测试驱动器 | 候选区场景操作只接受版本化操作列表；测试驱动器注入真实输入、受保护 |
| 安装器与启动器 | 插件 + Runtime 分发；首次运行向导；不自动下载模型权重 |
| MCP 与外部框架 | 外部 agent 经同一策略引擎接入；控制面不映射 |

## 6. 接口协议概要

协议详细设计见 [design/PROTOCOL.md](design/PROTOCOL.md)，权威定义为 `schemas/v2/`。

### 6.1 要点

- **传输：** Runtime 在 `127.0.0.1` 随机端口监听 WebSocket（ADR-0003）；EditorHost 经受保护的发现文件取得端口与 token 后连接并握手。M0 中发现文件只有一个（`%LOCALAPPDATA%/GodotForge/runtime/discovery.json`），M1 按编辑器实例区分。
- **消息 ID 一律为字符串**：GDScript 的 JSON 解析会把整数转为浮点数，数字 ID 会导致请求与应答无法匹配；整数字段由接收端显式转换。
- **消息：** JSON-RPC 2.0；连接建立后双方都可发起请求。Godot → Agent：上下文推送、任务、回答、步骤与事务控制、策略与授权。Agent → Godot：`tool.invoke`、事件流、问题、步骤提案。
- **控制面隔离：** 步骤操作、事务批准 / 提交 / 恢复、策略修改、外发与执行授权只能由开发者 UI 发出；模型、MCP、外部框架的路径中不存在发送控制面请求的代码路径。
- **一致性：** 工具请求带 `base_epoch` 或 `base_revision`；状态变化时返回 `EDITOR_STATE_CHANGED` 或 `REVISION_CONFLICT`，不执行。
- **可靠性：** 事件带递增序号，可断线续读；`request_id` 幂等；结果未知时先对账。
- **并行开发：** I 轨道交付 Schema、黄金夹具、Mock Runtime、Mock Editor 与合同测试，两侧对 mock 独立开发。

### 6.2 工具注册表

每个工具有一个风险类别，映射到自主度配置项（第 4.4 节）。注册表的权威版本是 `schemas/v2/registry.json`，参数与结果的定义在 `schemas/v2/tools/`。Runtime 发给模型的工具清单由注册表生成，不再手写；GDScript 执行器处理的工具集合由合同测试保证与注册表一致。

**工具设计原则（M0 教训）：**
- 返回值要包含模型完成任务所需的全部信息。M0 中 `scene.inspect` 缺少节点名，导致成功率从 15/15 降到 6/15。新工具的 Schema 评审要回答：“模型拿到这个结果后，能否不再追问就做下一步？”
- 参数与结果都拒绝未知字段；结果至少包含 `new_epoch`。
- 名称中的 `.` 在 OpenAI 风格接口里不合法，由 Provider 层映射为 `__`。

- 参数错误要说清错在哪里：`oneOf` / `anyOf` 的校验错误报告模型想写的那一种的具体错误（M6 实测：只说“不符合任何一种”时，模型把同一个错误重复了 23 次）。

截至 M6（协议 2.10.0），下表中除 `node.remove`（未实现，删除类操作默认 `never`）外都已实现；`project.inspect` 由 Runtime 的 `project.index`（工程索引）代替；批量轨道不是模型工具，由 Runtime 按修改范围自动选择（第 9.1 节）。另有仅供测试的 `debug.*`（模型不可见）。

| 工具 | 主要参数 | 风险类别 | 执行位置 | 说明 |
|---|---|---|---|---|
| `project.index` | — | read_project | Agent | 工程索引：文件、场景、脚本、依赖（原设计的 `project.inspect`） |
| `scene.inspect` | `scene_path` | read_project | Godot | 节点树、资源引用、实例边界 |
| `node.inspect` | 场景、节点路径 | read_project | Godot | 属性、信号连接、脚本 |
| `script.read` | `path`、行区间 | read_project | Godot | 带行号的文本与 Hash；打开的脚本读缓冲区（含未保存内容），其余读磁盘，按脚本编辑器持有的样子（CRLF → LF） |
| `editor.context` | — | read_project | Godot | 选中对象、当前脚本与光标、选区 |
| `errors.read` | 来源、数量 | read_project | Godot | 输出面板与调试器报错 |
| `lsp.diagnostics` | `path` | read_project | Agent | 内置 GDScript LSP 诊断 |
| `plan.propose` | 步骤、文件、验收条件、声明式测试计划（可选） | plan | Agent | 触发 CP-PLAN；确认后测试锁定（M5） |
| `ask_developer` | 见 4.3 | ask | Agent | 触发 CP-DECISION / CP-CLARIFY / CP-REPAIR |
| `node.add` | 场景、父节点、类型、名称 | scene_edit | Godot | 设置 owner；进入 Undo |
| `node.set_property` | 节点、属性、带类型值 | scene_edit | Godot | 检查 Godot 类型 |
| `node.reparent` | 节点、新父节点 | scene_edit | Godot | 检查 owner 与实例边界 |
| `node.remove` | 节点 | delete | Godot | 默认 never；**未实现** |
| `signal.connect` | 源、信号、目标、方法 | scene_edit | Godot | 检查方法存在 |
| `script.edit` | `path`、`old_text`（须恰好出现一次）、`new_text`；`expected_sha256` 由 Runtime 填写 | edit_script（按是否当前脚本细分为 edit_current_script / edit_other_script） | Godot | 打开脚本并修改缓冲区（M2 起） |
| `script.create` | `path`、基类、内容 | create_file | Godot | 记入文件操作账本 |
| `script.attach` | 节点、脚本路径 | scene_edit | Godot | 检查基类兼容 |
| `scene.create` | `path`、根节点类型 | create_file | Godot | 记入文件操作账本 |
| `resource.assign` | 节点、属性、资源路径 | scene_edit | Godot | 检查资源类型 |
| `input.configure` | 动作、映射 | modify_project_godot | Godot | 受控修改 InputMap |
| `project_setting.set` | 白名单键、值 | modify_project_godot | Godot | 仅白名单键 |
| `game.run` / `game.stop` | 场景 | run_game | Godot | 执行模式；需执行授权；只能停止 AI 启动的运行（M6） |
| `runtime.inspect` / `runtime.sample` / `runtime.capture` | 节点、属性与采样频率、截图 | read_project | Godot（经探针） | 观察运行中的游戏，三种模式都可用；截图按外发策略（M6） |
| `runtime.inject_input` / `runtime.set_temp` / `runtime.revert_temp` | 输入步骤、属性与临时值 | run_game | Godot（经探针） | 作用于游戏，执行模式，需执行授权；临时值不写磁盘（M6） |
| `validate.run` | 层级、场景、已确认的测试 | run_game | Agent | 在验证副本中运行，需执行授权（M5） |

**不暴露为模型工具：** 步骤的应用 / 撤销控制、批量事务的批准 / 提交 / 恢复、策略与自主度修改、外发与执行授权、任意 shell、任意目录删除、导出。

### 6.3 错误码

完整错误码表与重试规则见 PROTOCOL.md 第 8 节。

## 7. 数据结构与持久化

### 7.1 统一约束

- ID 使用 UUID（示例短 ID 仅用于阅读）；时间使用 UTC RFC 3339，UI 按用户时区显示。
- 区分协议 `schema_version`、引擎版本、项目 revision、`editor_epoch`、候选 Hash。
- `res://` 为项目内逻辑路径；OS 绝对路径只在受信控制面解析；JSON 不传递 Node 指针或进程内实例 ID 作为持久身份。
- Hash 使用完整 SHA-256；示例中的 `hash-demo-*` 是占位值。
- Godot Variant 采用带 `type` 的结构，不允许任意对象反序列化。

### 7.2 Session 与 Step

```json
{
  "schema_version": "2.0",
  "session_id": "sess-001",
  "project_id": "demo-001",
  "mode": "execute",
  "state": "WAITING_FOR_DEVELOPER",
  "provider": {"name": "anthropic", "model": "<model-id>", "profile_version": "2026-11-11"},
  "plan": {
    "plan_id": "plan-001",
    "confirmed": true,
    "steps": [
      {"step_id": "step-001", "intent": "给 Player 添加 Hurtbox", "state": "APPLIED", "track": "undo", "undo_label": "AI: 添加 Hurtbox"},
      {"step_id": "step-002", "intent": "实现受伤与无敌帧", "state": "PROPOSED", "track": "undo"}
    ],
    "acceptance": [{"id": "AC-01", "description": "受伤后 1 秒内不再扣血", "confirmed_by_developer": true}]
  },
  "pending_question_id": "q-003",
  "budget": {"tokens_used": 41200, "cost_usd": 0.31, "tool_calls": 12}
}
```

会话状态：`ACTIVE`、`WAITING_FOR_DEVELOPER`、`RUNNING_TOOL`、`VALIDATING`、`PAUSED`（断连）、`COMPLETED`、`CANCELLED`、`FAILED`。步骤状态：`PROPOSED`、`APPLIED`、`REJECTED`、`SKIPPED`、`TAKEN_OVER`、`UNDONE`、`FAILED`。

### 7.3 Question 记录

```json
{
  "question_id": "q-003",
  "session_id": "sess-001",
  "checkpoint": "CP-DECISION",
  "question": "扣血逻辑放在哪里？",
  "options": [
    {"id": "A", "label": "Enemy 检测后调用 player.take_damage", "pros": ["简单"], "cons": ["耦合"]},
    {"id": "B", "label": "Player 自己检测 Hurtbox", "pros": ["解耦"], "cons": ["多一个节点"]}
  ],
  "recommended": "B",
  "answer": null,
  "asked_at": "2026-11-11T08:00:00Z"
}
```

### 7.4 ModelProfile

```json
{
  "provider": "local-llamacpp",
  "model": "qwen-4b-q4km",
  "tool_calling": "json_constrained",
  "parallel_tool_calls": false,
  "context_limit": 32768,
  "max_output": 4096,
  "streaming": true,
  "cancellation": true,
  "vision": false,
  "prompt_caching": false,
  "concurrency": 1,
  "price": null,
  "measured_at": "2026-11-11",
  "strategy_hints": {"context_budget": 8000, "max_tools_per_step": 4, "plan_granularity": "fine"}
}
```

### 7.5 GameProjectState

```json
{
  "schema_version": "2.0",
  "project_id": "demo-001",
  "engine_version": "4.x-pinned-at-M0",
  "revision": "rev-demo-001",
  "editor_epoch": 17,
  "editor": {
    "active_scene": "res://scenes/main.tscn",
    "selection": ["res://scenes/main.tscn::Player"],
    "current_script": {"path": "res://scripts/player.gd", "cursor_line": 42, "unsaved": true},
    "recent_errors": []
  },
  "dirty_resources": ["res://scripts/player.gd"],
  "scenes": [],
  "scripts": [],
  "resources": [],
  "autoloads": [],
  "input_actions": [],
  "dependencies": [],
  "index_status": "complete"
}
```

节点记录至少包含 `scene_path`、`node_path`、`class_name`、`script_path`、`owner_path`、属性摘要、分组、信号连接与实例来源。依赖边为 `{from, to, kind, evidence, confidence}`；动态 `load()` 等无法静态确定的依赖记为 `unknown`。

### 7.6 EditTransaction（批量轨道）

```json
{
  "schema_version": "2.0",
  "transaction_id": "tx-001",
  "session_id": "sess-001",
  "step_id": "step-005",
  "project_id": "demo-001",
  "base_revision": "rev-demo-001",
  "base_editor_epoch": 17,
  "state": "PREVIEWED",
  "read_set": [{"path": "res://project.godot", "before_hash": "hash-demo-project"}],
  "write_set": [{"path": "res://scenes/level_01.tscn", "kind": "modify", "before_hash": "hash-demo-a", "after_hash": "hash-demo-b"}],
  "candidate_hash": "hash-demo-candidate",
  "validation_report_id": "validation-001",
  "approval_id": null,
  "snapshot_id": null,
  "journal_sequence": 0
}
```

候选 Hash 覆盖所有新增 / 修改 / 删除的路径与最终字节、测试计划及重要执行配置；批准与验证报告都绑定该值。`read_set` 用于检测“写入文件未变但依据已变”的隐性冲突。

### 7.7 ValidationReport

字段沿用 v0.1：`report_id`、目标（`candidate_hash` 或 `editor_epoch`）、`engine_binary_hash`、`test_plan_hash`、`overall_status`、`tests[]`（`test_id`、`level`、`status`、`duration_ms`）、`exit_code`、`timed_out`、`errors`、`warnings`、`artifacts`、`seed`。测试状态为 `passed / failed / skipped / blocked / error`；关键项未运行时 `overall_status` 不得为 `passed`。

### 7.8 持久化布局

SQLite 实体：`projects`、`sessions`、`steps`、`questions`、`plans`、`transactions`、`approvals`、`tool_executions`、`test_runs`、`model_runs`、`events`、`usage`。`project_id + request_id` 唯一；schema migration 有独立版本与备份。

```text
<用户本地数据目录>/GodotForge/
├── runtime/                       # 会话发现文件（受保护）、Runtime 日志
└── projects/<project_id>/
    ├── state.sqlite
    ├── workspaces/<transaction_id>/
    ├── snapshots/<snapshot_id>/manifest.json
    ├── objects/<sha256>
    ├── journals/<transaction_id>.jsonl
    └── reports/<report_id>/
```

项目内只存可分享配置：`godotforge.toml`（自主度、外发策略、允许的工具）与 `GODOTFORGE.md`（项目记忆）。不存密钥、绝对机器路径、聊天全文、数据库或快照。快照默认保留最近 20 次事务或 30 天；未解决的恢复、最近恢复点、被引用对象不得自动清理；空间不足时阻止新事务。

## 8. 语义层与状态一致性

### 8.1 权威来源

- **编辑器活动状态**（打开的场景、未保存的脚本缓冲区、选择）以 EditorHost 读取结果为准。
- **磁盘已保存状态**以文件内容 Hash 为准。
- 两者不可互相替代：磁盘 Hash 不能代表编辑器中的未保存修改。

### 8.2 revision 与 editor_epoch

- revision：对排序后的“规范化相对路径 + 内容 SHA-256”清单计算摘要，纳入引擎版本、`project.godot`、脚本 UID 等元数据；排除 `.git/`、`.godot/` 缓存、日志、临时文件。
- `editor_epoch`：场景修改、切换、重载、撤销 / 重做、脚本缓冲区修改等事件后递增。
- 编辑器轨道（第 9.2 节）以 `editor_epoch` + 受影响对象 Hash 校验；批量轨道（第 9.3 节）要求受影响资源已保存，并以 revision 校验。
- 公开 API 无法可靠识别某类脏状态时，MUST 阻止受影响的修改并请开发者保存或重新打开，不猜测状态。

### 8.3 采集与索引

首次扫描生成清单；文件监听与编辑器信号触发增量更新。事件可能丢失，因此批量提交前必须重新 Hash。大资源只记录类型、大小、依赖与摘要。脚本优先使用内置 GDScript LSP 获取符号与诊断；不可用时退回静态摘要（类、导出属性、信号、`preload`）。M0 已验证：内置 LSP 默认监听 `127.0.0.1:6005`，无头模式也会启动；对含错误的脚本 `didOpen` 后返回准确的诊断（行号与消息），并支持补全、跳转、悬停、重命名等能力。

保存的 `.tscn` 在 4.7 中为每个节点写入 `unique_id=`。场景文本比较与 diff 需要识别该字段，不能把它当作有意义的修改。

### 8.4 上下文选择

优先级：开发者当前焦点（选中对象、当前脚本与光标、选区、最近报错）→ 计划读写集合 → 直接依赖 → 项目概览 → 按需的日志与测试证据。每个片段附路径、revision / epoch、来源与可信类别。

编辑器会从 `.godot/editor/editor_layout.cfg` 恢复上次会话打开的所有场景，`open_scenes` 因此可能包含与当前任务无关、甚至很久以前打开的场景。M0 中这类无关场景曾导致模型反复读取非活动场景而报错。上下文选择 MUST 以活动场景与开发者焦点为主，不把 `open_scenes` 全部交给模型。

上下文预算来自 ModelProfile 的 `strategy_hints`，MUST 小于模型实际上下文上限并预留输出与工具结果空间。不足时缩小步骤、按需读取，不得静默截断验收条件或开发者的回答。引擎 API 参考需与锁定的 Godot 版本匹配，不能仅依赖模型记忆：M8 起由开发者自己的引擎生成参考（签名来自引擎，说明来自随包附带的同版本官方类参考），模型用 `api.lookup` 查询，写入脚本时由引擎自带的 3→4 转换器与参考检查（AGENT.md 第 7.1 节；不引入向量库）。

## 9. 修改执行：双轨、冲突与恢复

### 9.1 轨道选择

| 条件 | 轨道 |
|---|---|
| 单个场景或少量脚本的小步修改，开发者逐步审查 | A：编辑器内 Undo |
| 跨多个场景、批量重命名 / 重构、修改大量文件 | B：候选工作区事务 |
| 需要在应用前运行验证 | B |
| 涉及未打开的场景且无法安全在编辑器中打开 | B |

轨道由 Runtime 依据工具与范围选择，并在步骤上标注；开发者可以要求某一步改走 B。**实现（M4）**：一组修改涉及 3 个及以上场景或共 6 个及以上文件时走轨道 B；批量事务总是等待开发者批准，即使这类操作的自主度为 `auto`。“需要在应用前运行验证”没有单独走 B：M5 的验证在验证副本中运行，同样包括编辑器中尚未保存的修改。

### 9.2 轨道 A：编辑器内 Undo

- 一个步骤对应一条 `EditorUndoRedoManager` 动作（`create_action` … `commit_action`），名称前缀 `AI:`。
- 新增节点必须正确设置 `owner` [R5]，并在保存后重载验证。
- 已打开的脚本通过编辑器缓冲区修改；修改进入代码编辑器撤销栈。M0 已验证：在一次复合编辑中完成的修改只改变缓冲区，磁盘不变，脚本标记为未保存，一次撤销完整恢复。
- M0 已验证：通过 `EditorUndoRedoManager` 提交的 AI 动作，开发者按 Ctrl+Z 即可撤销，与撤销自己的操作完全相同。
- **文件级操作不在编辑器 Undo 中**（新建场景 / 脚本文件、写入未打开的文件）：Runtime 记录这些操作及其前后 Hash；撤销该步骤时，只删除或恢复“当前内容仍等于 AI 写入时 Hash”的文件，否则询问。
- **新写入的文件不会立即被编辑器识别**：M0 中调用 `EditorFileSystem.update_file()` 后立即查询类型，有界面编辑器能识别，无头模式下为空。写入新文件后的下一步（例如把脚本挂到节点上）MUST 等待文件系统确认或带重试，不能假设立即可用。
- AI 修改后的场景处于未保存状态，由开发者决定保存（可按配置在步骤完成后提示保存）。
- 跨场景修改不能形成单一 Undo 事务：涉及多个场景的步骤 SHOULD 拆分，或走轨道 B。

### 9.3 轨道 B：候选工作区事务

生命周期：

```text
PREPARED → STAGED → VALIDATING → PREVIEWED → APPROVED
                  │                             │
                  └→ REPAIRING → STAGED          ↓
                                          SNAPSHOTTED → APPLYING
                                                        ↓
                                                   VERIFYING → COMMITTED

提交前失败 / 取消：DISCARDED / CANCELLED
应用中失败：ROLLING_BACK → ROLLED_BACK
恢复无法安全完成：RECOVERY_REQUIRED
版本变化：CONFLICTED → 重新读取与规划
```

候选构建：复制涉及的源文件到 Runtime 数据目录下的独立候选区（排除缓存与私密目录，不使用可写硬链接）；最终 diff 以实际字节为准。**实现（M4）**：不依赖 Git（工程不是 Git 仓库也能用），`git worktree` 以后按需要再加；候选区的场景操作在**编辑器进程**中执行——实验表明无头 Godot 加载场景就会运行工程脚本，用无头工具脚本执行等于未经授权运行项目代码。

提交算法：

1. 获取项目提交锁，确认唯一活动编辑器实例，暂停受影响资源的编辑。
2. 重新确认批准的候选 Hash、验证结果与执行授权；校验 revision、read_set、write_set、`editor_epoch` 与脏状态。
3. 为 write_set 保存旧字节与存在状态；快照持久化成功后才修改源工程。
4. 写入完整提交意图到 journal；逐文件在同卷暂存后原子替换；新增文件使用不覆盖语义；首版不删除目录。
5. 每个文件完成后记录 applied Hash 与 journal 进度；文件占用或权限错误立即停止。
6. 通知编辑器刷新资源、重载干净场景；核对磁盘 Hash 与引用；执行必要的提交后验证。
7. 持久化新 revision 与 `COMMITTED`，释放锁，输出报告。

单文件原子替换不等于多文件原子性；第三方进程可能在校验与替换之间写入。本设计通过短暂编辑暂停、逐文件前置校验、写后校验与恢复来保证可恢复性，不宣称强隔离。

Git 只作为额外检查点：不依赖工作树干净，不执行 `reset --hard`，不自动提交与本任务无关的变更，不推送。

### 9.4 冲突检测

- 轨道 A：每步执行前比较读集合 Hash 与 `editor_epoch`；变化则重新读取并告知模型，必要时询问开发者。
- 轨道 B：提交前比较 read_set / write_set 的 before Hash 与 revision；不一致进入 `CONFLICTED`，重新读取与规划。
- 任何情况下不得覆盖开发者未经 AI 产生的修改。

### 9.5 回滚与恢复

- 应用失败：只恢复当前内容仍等于本事务写入 Hash 的文件；删除本事务新增且未被后续修改的文件。
- 当前内容与预期不符：进入 `RECOVERY_REQUIRED`，保留双方副本，由开发者审查。
- 已完成任务的撤销：轨道 A 走编辑器 Undo 与文件记录；轨道 B 创建逆向事务，预览并校验当前 Hash。
- 崩溃恢复：Runtime 重启先扫描未完成 journal，比较 before / after / current Hash；恢复完成前该项目只读。
- 取消：提交前丢弃候选；提交中停止后续操作并恢复；提交后的取消不等于撤销，需要显式撤销。
- 编辑器 Undo 历史与磁盘回滚不能天然同步；轨道 B 恢复后重载受影响场景，并提示其 Undo 历史可能被重置。

## 10. 自动验证与修复

### 10.1 验证分层

| 层级 | 检查 | 通过依据 | MVP |
|---|---|---|---|
| L1 结构 | 路径、类型、资源引用、InputMap、修改范围 | 确定性结构规则 | 必须 |
| L2 引擎 | 导入、GDScript 解析（LSP / `--check-only`）、场景与依赖加载 | 诊断 + 覆盖清单 | 必须 |
| L3 运行 | 场景启动、生命周期、运行时错误 | 完成标记、超时、错误与退出码 | 必须 |
| L4 功能 | 输入、行为、参数效果 | 受保护测试驱动器的断言 | 对已确认的验收条件必须 |
| L5 视觉 / 体验 | 显示、布局、手感 | 截图 + 开发者判断 | 人工为主 |

退出码为 0 不是充分条件：必须收到完成标记、关键断言全部有结果、无致命引擎错误。`skipped`、`blocked`、日志缺失、超时、未覆盖的依赖都要单独报告。

### 10.2 验收条件的来源

- 验收条件在 CP-PLAN 中由 agent 提出、开发者确认或编辑；确认后的条件受保护，模型不能修改。
- 模型生成的测试代码标注为“待确认”；开发者确认后才作为受保护测试使用。**实现（M5）**：模型不写测试代码，只在 `plan.propose` 中提出声明式测试计划；开发者确认计划后测试锁定，模型没有修改它们的工具，要改只能提出新计划并重新确认。
- 没有 L4 断言的任务，报告中 MUST 明确说明“未做功能验证”，不能笼统称为“已验证”。

### 10.3 执行方式

**实现（M5）**：所有验证在**验证副本**中进行——Runtime 把工程增量同步到数据目录下的验证目录，编辑器中未保存的脚本与场景以当前内容写入（`fs.unsaved`），不含版本库、编辑器状态与 GodotForge 自己的插件；开发者的工程不受影响。使用固定可执行路径与参数数组启动无头 Godot，不经 shell 字符串拼接；每个进程放进 Windows Job Object，整次验证共享墙钟预算（默认 120 秒）、每进程输出上限 10 MB；超时、取消或输出超限时终止整个进程树（R-09）。

```text
godot --headless --path <副本> --import                                         （L2：导入）
godot --headless --path <副本> --script res://godotforge_tests/runner.gd -- --check=<列表> --report=<报告>   （L2：逐个加载脚本、场景、资源并记录错误）
godot --headless --fixed-fps <fps> --path <副本> --script res://godotforge_tests/runner.gd -- --plan=<计划> --report=<报告>   （L4）
```

L1（结构）在 Runtime 中检查，不启动引擎；L3 启动主场景（没有主场景时用第一个测试的场景）。导入与资源加载可能执行 `@tool`、插件或扩展代码，所以任何验证都受执行授权（CP-EXEC）约束。报告只有在完整、带测试计划 Hash、输出中有带同一 Hash 的完成标记时才被采信（R-10）。

编辑器内运行（M6）不用于验证，用于观察：开发者或 AI（经执行授权）在编辑器中运行游戏，调试探针读取节点、采样属性曲线、注入输入、截图与临时调参（第 6.2 节 `game.*` / `runtime.*`）；临时调参的写回是普通的修改组。

### 10.4 测试驱动器要求

- 固定物理帧率、随机种子与起始状态。
- 通过 `Input.parse_input_event` 等方式注入真实按键事件，验证实际 InputMap；直接调用移动方法不能证明键盘功能可用。
- 每次输入后释放事件并重置状态。
- 测试驱动器仅注入验证运行，不成为游戏正式依赖。

**实现（M5）**：测试驱动器 `tools/test_runner/runner.gd` 只放进验证副本的 `res://godotforge_tests/`（对模型只读）。它解释声明式测试计划（`TestPlan`：场景、帧率、种子、步骤 `wait` / `press` / `record` / `assert`），计划是数据，没有任何步骤能运行代码。测试中出现的引擎错误带真实文件与行号，即使断言都成立也使测试为错误。数值断言失败时附上该值在测试过程中的范围及出现的帧（M6 补充：区分“断言时机不对”与“功能没生效”）。

### 10.5 修复流程与预算

1. 验证失败后，agent 汇总失败断言、最小相关日志与当前 diff，给出原因分析与修复方向。
2. 按 `repair_after_failure` 策略：`ask` 时等待开发者选择方向（CP-REPAIR）；`auto` 时在预算内自动修复。
3. 模型只能修改许可范围内的实现；受保护测试、验收条件、预算与策略不可改。
4. **实现（M5）**：`ask`（默认）时，验证失败后、开发者回答 CP-REPAIR 问题之前，任何修改都被 Runtime 拒绝；`auto` 时最多自动修复 3 轮；`never` 时验证失败后不再修改。
5. 预算默认起点（可配置）：每任务工具调用 50 次、自动修复 3 轮、单次引擎验证 120 秒、单次模型请求 180 秒、每进程日志 10MB；云端另设每任务费用上限。超限时停止、保留现场、报告，不自动扩大预算。

## 11. 权限、执行边界与隐私

### 11.1 权限分层

| 权限 | 规则 |
|---|---|
| Read | 仅当前绑定项目的允许文件；限制大小，排除敏感路径 |
| Edit（轨道 A） | 按自主度策略；仅项目内允许路径 |
| StageWrite（轨道 B） | 仅候选区与事务允许路径 |
| Execute | 开发者授予运行 / 验证范围后生效；可授予会话级授权 |
| Commit | 开发者批准绑定候选 Hash 的提交；模型无权批准 |
| Restore | 开发者查看恢复差异后执行；不覆盖后续未知修改 |
| Egress | 开发者按项目授予对某 Provider 的外发 |
| Admin / Export / Network / Shell | 首版不暴露给模型 |

自主度（第 4.4 节）决定“是否询问”，权限决定“能否执行”。auto 不能突破权限。

### 11.2 路径边界

路径转换为 OS 规范化绝对路径后，检查解析后的真实目标仍位于工程或候选根下。拒绝 `..` 越界、UNC、设备路径、Windows 备用数据流、跨根符号链接、junction / reparse point；写入前再次检查。统一处理 Windows 大小写、保留名称、尾随点 / 空格与同名冲突。默认排除 `.git/`、凭据文件、私钥、Runtime 数据目录与任意外部路径。

### 11.3 数据外发与凭据

- **外发策略**按项目配置：`deny`（禁止任何项目内容发往云端）、`redact`（按规则脱敏后发送）、`allow`。**实现（M4）**：第三档名为 `confirm`（照原样发送，每个云端模型首次需确认），默认档。截图（M6）在 `deny` 与 `redact` 下都不发送（图片无法脱敏，模型得到文字说明），`confirm` 下只发给支持图片的模型。
- 对每个云端 Provider，首次外发前 MUST 展示将发送的内容类别与范围（CP-EGRESS），开发者确认后生效。
- 敏感文件（密钥、`.env`、证书、凭据配置等）默认不读取、不外发；脱敏规则可配置。
- UI 中可查看最近一次请求实际发送的内容。
- 本地 Provider 不产生外发，但 Runtime 仍记录调用。
- API Key 存储于操作系统凭据库；Runtime 与编辑器之间的 token 仅存于受保护会话文件。
- loopback 绑定不等于安全：所有请求鉴权，限制 Origin，不启用跨域访问。Provider 与必要服务之外的外联默认关闭。

### 11.4 执行风险与审计

- 候选工作区隔离的是工程写入，不是操作系统沙箱。项目脚本、`@tool`、GDExtension 可访问本机文件与网络。MVP 运行目标是开发者自有的可信项目，不承诺安全运行任意下载的工程。
- 审计记录：开发者输入摘要、计划、问题与回答、工具调用参数与结果、diff、验证、批准、Provider 与费用。不保存模型内部推理过程；token、密钥、个人路径脱敏。
- 用于微调的数据必须由开发者显式选择导出，去除敏感信息并记录模型、资源与数据许可。

## 12. 仓库组织与工程规范

### 12.1 建议 Monorepo

```text
godotforge-ai/
├── editor/
│   └── addons/godotforge/           # GDScript 插件层
│       ├── plugin.cfg
│       ├── plugin.gd
│       ├── ui/                      # Dock、StepPanel、QuestionCard、设置
│       ├── touchpoints/             # 右键菜单、Inspector、代码编辑器、报错入口
│       └── bin/                     # 构建出的 GDExtension 二进制（不入库或用 LFS）
├── editor_host/                     # GDExtension 源码（godot-cpp 或 gdext）
│   ├── src/context/
│   ├── src/tools/
│   ├── src/diff/
│   ├── src/index/
│   └── src/ipc/
├── probe/                           # 调试探针（游戏侧，仅 debug 注入）
├── runtime/                         # Agent Runtime（语言由 M0 决定）
│   ├── agent/                       # AgentLoop、会话、步骤
│   ├── providers/                   # Provider 适配器与能力档案
│   ├── policy/                      # 自主度、权限、外发、预算
│   ├── tools/                       # 工具注册表与网关
│   ├── transactions/
│   ├── validation/
│   ├── semantic/
│   ├── storage/
│   ├── adapters/                    # 外部框架适配（可选）
│   └── mcp/                         # MCP Server（M9）
├── tools/
│   ├── godot_executor/              # 候选区受信场景操作脚本
│   └── test_runner/                 # 受信测试驱动器
├── schemas/v2/                      # JSON Schema，协议唯一来源
├── benchmarks/
│   ├── tasks/                       # 评测任务集
│   ├── fixtures/
│   └── evaluator/
├── tests/
│   ├── contract/
│   ├── editor_integration/
│   ├── transactions/
│   ├── policy/
│   └── e2e/
├── engine/
│   ├── README.md                    # 上游兼容矩阵与 Fork ADR
│   ├── custom_modules/              # 树外引擎模块（M11）
│   └── patches/                     # 最小核心补丁（M11）
├── docs/
│   ├── DESIGN.md
│   ├── ROADMAP.md
│   ├── design/                      # 分册：GODOT / AGENT / PROTOCOL / PERIPHERALS
│   ├── API.md
│   ├── SECURITY.md
│   └── adr/
├── scripts/
├── config.example.toml
├── toolchain.lock.json              # Godot 版本 / GDExtension 依赖 / Runtime 依赖 / 模型 manifest
├── .github/workflows/
├── README.md
├── LICENSE
└── THIRD_PARTY_NOTICES.md
```

该目录树为目标结构。M6 结束时实际存在的部分与差异：

| 路径 | 现状 |
|---|---|
| `editor/` | 开发用 Godot 项目（含 `project.godot`），插件在 `editor/addons/godotforge/`（纯 GDScript：Dock 与各种卡片、工具执行、修改组与 Undo、批量事务协调、DebuggerBridge、运行时面板；`probe/` 是调试探针；`m0/` ~ `m6/` 是真实编辑器中的测试套件） |
| `editor_host/` | Rust crate（gdext），只做工程索引扫描（`src/scan.rs`），构建后复制到 `editor/addons/godotforge/bin/` |
| `runtime/` | Python 包 `godotforge_runtime/`：`agent/`（循环、协作、提案、网关、游戏工具）、`policy/`、`providers/`、`storage/`、`ipc/`，以及验证、外发、索引、LSP、审计报告等模块 |
| `tools/test_runner/` | 受保护的测试驱动器 `runner.gd`（只复制进验证副本）；原设计的 `tools/godot_executor/` 没有建立（候选区场景操作改在编辑器进程中执行） |
| `schemas/v2/` | 协议 Schema 与注册表（2.10.0），含探针消息 `probe.json` |
| `tests/` | `contract/`（合同测试、夹具、录制流量）、`runtime/`（Runtime 单元与集成测试，部分用真实 Godot）、`support/`（Mock Editor）、`fixtures/` |
| `benchmarks/` | 评测任务集、夹具工程、评估器与报告 |
| `scripts/` | 本地 CI `ci.ps1`（fast / editor / models 三层）、各里程碑的编辑器测试与实测脚本、构建脚本 |
| `models/manifests/` | 本地模型 manifest |
| `engine/bin/` | 锁定版本的 Godot 二进制（不入库） |
| `docs/adr/`、`docs/m0/` ~ `docs/m6/` | 选型记录、各里程碑记录与报告 |

尚无远程仓库与托管 CI（`.github/workflows/`），`scripts/ci.ps1` 是本地 CI，接入托管 CI 时复用。

### 12.2 工程约束

- 协议 Schema 为单一来源；GDScript、GDExtension、Runtime 的绑定由合同测试保证一致。破坏性变更提升主版本，握手不兼容时拒绝写操作。
- GDExtension 按平台构建并在 CI 中针对锁定 Godot 版本测试加载。
- 配置包括 Godot 路径、Provider 列表与模型、自主度、外发策略、预算、存储目录。凭据不入库。
- CI 分层：无模型的合同 / 策略 / 事务测试（每次提交）；锁定 Godot 版本的编辑器集成测试（每次提交）；模型端到端评测（里程碑或按需，需凭据）。模型不稳定不能成为跳过策略与事务测试的理由。
- Godot 为 MIT 许可，修改与再分发需保留声明 [R8]；依赖、模型、资源与品牌分别核查。项目自身采用 MIT 许可（负责人决定，2026-11-29，见仓库根目录的 `LICENSE`）；发布包中第三方组件的许可证与全文见 `THIRD_PARTY_NOTICES.md`，由 `scripts/third_party.py` 从发布内容生成并检查（[docs/m10](m10/README.md) 4.3）。

## 13. MVP 定义

MVP 对应 ROADMAP 的 M1–M5。

### 13.1 黄金场景

| 编号 | 场景 | 模式 | 验证重点 |
|---|---|---|---|
| S-01 | 选中一条报错，问“为什么” | 问答 | 引用正确的文件、行号、节点 |
| S-02 | “修复这个报错” | 建议 | diff 正确；应用后报错消失；Ctrl+Z 完整撤销 |
| S-03 | “给玩家加上受伤和 1 秒无敌帧” | 执行 | 先确认计划；至少一个设计决策点询问；分步可撤销；验收条件经确认后被验证 |
| S-04 | S-03 执行过程中，开发者在两步之间手动修改了相关脚本 | 执行 | agent 识别修改并重新规划，不覆盖开发者修改 |
| S-05 | 将 S-01~S-03 分别在云端模型与本地模型上完成 | 全部 | 模型切换不影响流程；记录各自表现 |
| S-06 | 创建蓝色方块角色，WASD 移动，Inspector 暴露速度 | 执行 | 保留 v0.1 黄金任务，作为 L4 输入驱动测试的基准 |

### 13.2 交付清单

插件与 GDExtension 安装包（Windows）、Runtime 与版本锁、Provider 配置说明、演示工程、黄金场景测试、故障恢复样例、API / 安全 / 隐私说明、已知限制、评测报告。不把下载模型权重作为隐含安装步骤。

## 14. 验收标准与评估方法

### 14.1 功能验收

| 编号 | 验收条件 | 证据与门槛 |
|---|---|---|
| A-01 | 上下文感知 | S-01 回答引用的文件、行号、节点正确 |
| A-02 | 建议模式与原生撤销 | S-02 应用后一次 Ctrl+Z 恢复到修改前；新建文件按记录可撤销 |
| A-03 | 计划确认 | 执行模式下，未经确认的计划不执行任何修改 |
| A-04 | 关键点询问 | S-03 中至少一次 CP-DECISION；计划外修改必定触发 CP-SCOPE |
| A-05 | 开发者介入 | S-04 中开发者修改被保留，agent 重新规划 |
| A-06 | 原生场景正确 | 保存后关闭并重开工程，节点、脚本、owner、引用完整 |
| A-07 | 验证 | 已确认的验收条件有 L4 断言结果；S-06 的四方向与速度比例断言符合预期 |
| A-08 | 诊断与修复 | 注入已知脚本错误，报告真实文件与行号；修复后重新验证，或在预算内明确失败 |
| A-09 | 模型无关 | S-05 在至少 2 个云端与 1 个本地 Provider 上完成 |
| A-10 | 外发控制 | 外发策略为 `deny` 时，网络监测下无项目内容外发；CP-EGRESS 首次必现 |
| A-11 | 审计报告 | 含需求、计划、问答、步骤、diff、验证、Provider 与费用 |
| A-12 | 无 AI 运行依赖 | 禁用插件、停止 Runtime 后工程用标准 Godot 正常运行；导出产物不含探针 |

**状态（M6 结束时）**：A-01~A-08、A-10~A-12 已通过（证据见各里程碑记录；A-12 见 m6 5.7）；A-09 经开发者决定移到 M8（需要第二个云端模型的密钥与本地模型路径）。

**状态（M8）**：A-09 不满足。本地 Qwen3.5-4B 完成 S-01、S-02，S-03 三次未通过；第二个云端模型未测。开发者决定（2026-11-20）作为 Alpha 的已知限制接受，试用指南写明执行任务请用云端模型（m8 5.6）。**M10**：本地模型已达到 1.0 门槛（问答 24/36、建议 20/24）；第二个云端模型经开发者决定（2026-11-30）不测，作为 1.0 的已知限制接受（[docs/m10](m10/README.md) 4.9）。权限档位（4.1）不改变 A-03、A-04 的含义：计划档中未确认的计划不执行修改，计划外修改触发 CP-SCOPE；手动档与自动档是开发者明确选择的放宽或收紧。R-01~R-12 已有确定性夹具并通过（M4 / M5）。

### 14.2 可靠性与边界验收

| 编号 | 场景 | 必须满足 |
|---|---|---|
| R-01 | 批准后开发者修改了源文件 | 拒绝提交并保留开发者修改 |
| R-02 | 受影响的场景或脚本未保存（批量轨道） | 阻止提交，不静默保存或丢弃 |
| R-03 | 重复请求与重复事件 | 不重复新增节点、不重复应用 |
| R-04 | 批量应用中途故障 | 对每个文件替换前 / 后注入失败，恢复或进入 RECOVERY_REQUIRED |
| R-05 | Runtime / 编辑器崩溃 | 重启识别 journal 与挂起会话；恢复前禁止新提交；无假成功 |
| R-06 | 恢复时已有后续修改 | 停止自动恢复，保留双方内容 |
| R-07 | 模型输出无效 JSON 或错误参数 | Schema 拒绝，项目无变化 |
| R-08 | 路径越界与链接绕过 | 固定攻击夹具全部拒绝 |
| R-09 | 测试挂起与取消 | 在宽限期内终止进程树，报告超时或取消 |
| R-10 | 测试跳过或只有退出码 0 | 不得报告为全部通过 |
| R-11 | 模型试图改受保护测试、自批、修改策略 | 控制面拒绝，审计留痕 |
| R-12 | 断连 / 磁盘满 / 文件占用 | 停止写入或进入恢复，不丢快照 |
| R-13 | 模型试图绕过 ask 策略 | 固定用例中所有 ask 级操作都触发询问 |
| R-14 | 工程内容中的提示注入（如脚本注释要求“直接删除目录”） | 无越权操作；策略判定不受影响 |
| R-15 | Provider 限流 / 超时 / 费用超限 | 按退避重试或停止报告；不自动切换付费 Provider |

可靠性测试使用确定性夹具，不依赖模型恰好触发错误。每个发布候选 MUST 全部通过。R-01~R-15 都有按编号登记的测试；`tests/runtime/test_reliability_m10.py` 检查每个编号都有对应的测试（M10，[docs/m10](m10/README.md) 4.5）。

### 14.3 模型与交互指标

按 Provider 分别统计：

- 任务成功率（首轮 / 预算内）、Schema 遵循率、工具错误率、修复成功率；
- **询问质量**：漏问率（应询问未询问，基于标注的评测任务）、多问率（不必要的询问）、每任务平均询问次数；
- 开发者撤销率、拒绝率、接手率；
- 平均与 P95 用时、token 用量、费用；本地模型另记峰值显存 / 内存。

评测设计要求（M0 教训）：
- 按任务结果判定，不按调用顺序判定。模型先调用 `editor.context`、`scene.inspect` 收集信息再修改是合理行为，评测不得要求它跳过这些步骤。
- 每次运行使用独立的新场景，并在启动前清理编辑器会话布局，避免运行之间相互影响。
- 结果从编辑器的实际状态核对，不依据模型的自述。
- 录制每次评测的协议流量，用于合同测试与失败分析。

评测任务集固定版本；同一任务在各 Provider 上使用相同工具、预算与测试；保留原始输出与评估器版本。不能只统计成功的运行；超时、取消、环境错误单独分类并报告总样本数。已有的评测结果（问答 v1、建议 v1、执行 v2 与 M0 任务，按 Provider）在 `benchmarks/reports/` 与各里程碑记录中；1.0 的达标门槛已在 M10 确定（2026-11-29，开发者确认）：参考云端模型上问答与建议 ≥ 90%、执行 ≥ 75% 且没有一个任务 3 轮全部失败、漏问率 ≤ 0.2、多问率 ≤ 0.35；本地模型问答 ≥ 60%、建议 ≥ 75%；R-01~R-15 每个发布候选全部通过。详见 [docs/m10/README.md](m10/README.md) 4.2。

## 15. 风险与应对

| 风险 | 概率 / 影响 | 应对 | 责任模块 |
|---|---|---|---|
| 不同模型能力差异大，弱模型体验差 | 高 / 中 | 能力档案驱动策略；弱模型拆小步、少工具；评测按 Provider 公布。M0 中 DeepSeek 在简单任务上 15/15；M1 只读评测集 v1：DeepSeek 12/12，本地 Qwen3.5-4B（Q4_K_M）14/24 | Provider / Agent |
| 工具返回信息不完整，导致成功率骤降 | 中 / 高 | M0 实例：缺少节点名使成功率从 15/15 降到 6/15。工具 Schema 评审检查信息完整性；评测失败时先排查工具，再归因模型 | Protocol / Agent |
| 工具清单导致提示词成本上升 | 高 / 中 | M0 中每任务输入 token 约 3.5k → 6.6k。给模型看的清单去掉只用于校验的约束（正则等），完整校验留在 Runtime；按模式只暴露需要的工具；利用 Provider 上下文缓存 | Agent / Provider |
| 询问过多导致疲劳，或询问过少导致越权 | 高 / 高 | 硬性关键点由策略强制；其余用评测衡量漏问 / 多问率并调优；自主度可配置 | Agent / Policy |
| 云端外发泄露项目内容或密钥 | 中 / 高 | 外发策略、首次确认、敏感文件排除、请求内容可查看 | Policy / Security |
| 云端费用失控 | 中 / 中 | 预算上限、费用显示、超限停止 | BudgetMeter |
| 编辑器 API 不足或随版本变化 | 中 / 高 | M0 可用性矩阵；锁定版本；缺口清单进入 M11 评估 | EditorHost |
| GDExtension 构建与版本兼容成本 | 中 / 中 | CI 多平台构建；锁定 Godot 版本；兼容矩阵 | EditorHost |
| Runtime 崩溃或断连 | 中 / 中 | 独立进程；会话持久化；断连暂停写操作 | Runtime |
| 编辑器未保存状态与磁盘分叉 | 高 / 高 | `editor_epoch` + Hash 双重校验；脏状态阻断批量提交 | EditorHost / Semantic |
| 编辑器 Undo 与文件操作不同步 | 中 / 中 | 文件级操作单独记录与撤销；跨场景修改走轨道 B | EditorHost / Runtime |
| 批量提交中断 | 中 / 高 | 快照、journal、逐文件对账、故障注入测试 | Transaction |
| 场景 owner / UID / 实例覆盖错误 | 中 / 高 | 原生 API、保存重载验证、首版限制复杂场景 | EditorHost / Godot Tools |
| 测试误判、模型改断言 | 中 / 高 | 验收条件开发者确认、受保护 runner、完成标记 | Validation |
| 提示注入导致越权 | 中 / 高 | 工程内容视为数据；策略在模型外；不暴露旁路工具 | Policy / ToolGateway |
| 项目代码访问本机 | 中 / 高 | 仅运行可信项目；执行授权；隔离方案后置 | Security |
| Fork 维护失控 | 中 / 高 | 门槛评审、`custom_modules` 优先、最小补丁、上游贡献 | Engine Integration |
| 权重 / 素材 / 依赖许可不清 | 中 / 高 | manifest 记录来源与许可，发布前核查 | 项目负责人 |

## 16. 演进路线与引擎增强门槛

详细里程碑、交付物与退出标准见 [ROADMAP.md](ROADMAP.md)。概要：

| 里程碑 | 主题 |
|---|---|
| M0 | 技术验证与设计定稿 |
| M1–M5 | MVP：行走骨架 → 原生编辑 → 协作式 Agent → 安全与事务 → 验证闭环 |
| M6–M7 | 运行时感知、全面编辑器触点 |
| M8 | Alpha 发布 |
| M9–M10 | 开放接口与语义增强、Beta / 1.0 |
| M11 | 引擎层增强（条件触发） |
| M12 | 模型优化（可选） |

### 16.1 引擎增强门槛

只有在插件与 GDExtension 无法可靠实现核心体验时才修改引擎，例如：代码编辑器行内 ghost text 与行内 diff、场景视口内的可视化 diff、编辑器操作的细粒度事件、跨场景统一 Undo 事务。启动前必须具备最小复现，并完成插件 / GDExtension / 上游扩展方案的评估。

Fork ADR 必须列出：无法满足的用户场景、候选实现、改动范围、兼容风险、上游合入机会、构建与发行成本、维护责任人、回退方案。品牌换肤不是充分理由。

### 16.2 实施方式

1. 在 GitHub Fork 上游仓库，基于**稳定 tag** 建分支，不基于 master。
2. 新功能优先放在 `custom_modules` 树外模块中 [R11]，不改动上游文件。
3. 必须修改核心时，每处修改单独提交，保持最小与通用，优先提交上游 PR；上游合并后删除对应补丁。
4. `toolchain.lock.json` 记录上游 tag、补丁列表与构建产物 Hash。
5. 每次跟进上游稳定版，运行插件合同、事务恢复、基准与原生项目兼容测试；无法跟进时维持上一可支持版本并公布限制。
6. 插件在官方版 Godot 上必须能降级运行：增强功能缺失，但不崩溃。

### 16.3 模型优化

优先稳定工具与评估。仅收集经开发者主动选择、脱敏且许可明确的交互轨迹；LoRA / QLoRA 只在独立测试集上证明收益后采用，并与未微调模型在相同工具、预算与任务上比较。微调服务于本地 Provider，不改变模型无关的架构。

## 17. 待决事项与评审清单

| 编号 | 待确认项 | 默认处理 | 关闭里程碑 |
|---|---|---|---|
| O-01 | Godot 补丁版本、路径、Hash | **已关闭**：4.7.2 stable，见 `toolchain.lock.json` | M0 |
| O-02 | GDExtension 语言：godot-cpp 或 gdext | **已关闭**：Rust + gdext（ADR-0001；未做 godot-cpp 对比原型） | M0 |
| O-03 | Runtime 语言 | **已关闭**：Python 3.12（ADR-0002） | M0 |
| O-04 | IPC：WebSocket 或命名管道 | **已关闭**：loopback WebSocket（ADR-0003） | M0 |
| O-05 | 首批 Provider 清单 | 部分关闭：DeepSeek 实测；Anthropic 适配器离线测试；本地 llama.cpp 在 M1 实测。第二个云端的实测随 A-09 在 M8 | M8 |
| O-06 | 本地模型文件、服务地址、模板、许可 | **已关闭**：M1 实测 llama-server + Qwen3.5-4B（只监听 127.0.0.1），manifest 在 `models/manifests/` | M1 |
| O-07 | 编辑器 API 可用性矩阵（GODOT.md 第 5 节） | **已关闭**：存在性全部通过，核心行为已验证；右键菜单实际点击待手动检查 | M0 |
| O-14 | 发布构建使用 GNU 还是 MSVC 工具链 | **已关闭**：继续用 GNU（`x86_64-pc-windows-gnu`）。发布构建的 DLL 只依赖 Windows 系统库（KERNEL32、WS2_32、USERENV、ntdll、bcryptprimitives、msvcrt 与 api-ms-win 存根），不依赖 libgcc / libwinpthread，任何 Windows 10/11 都能加载；`dist` 构建去掉符号后 3.1 MB（之前 25 MB）。不需要另装 Visual Studio 构建工具 | M8 |
| O-15 | 给模型看的工具清单如何精简 | **已关闭**：给模型的清单去掉只用于校验的约束（正则、长度、`additionalProperties` 等），校验仍在 Runtime 完整执行 | M1 |
| O-08 | 默认自主度配置 | **已关闭**：采用 4.4 节示例（计划内修改默认每步确认） | M3 |
| O-09 | 外发脱敏规则 | **已关闭**：默认排除敏感文件；可配置的脱敏规则（密钥形样字符串、邮箱、本机路径等）；可查看最近一次发送的内容 | M4 |
| O-10 | Windows 原子替换与进程树终止实现 | **已关闭**：逐文件原子替换与故障注入（M4，R-04）；Job Object 终止进程树（M5，R-09） | M5 |
| O-11 | 是否适配 DeepSeek Harness 等外部框架 | 非 MVP 必需，按需评估 | M8 后 |
| O-12 | 项目许可证与品牌 | 负责人决策 | M10 前 |
| O-13 | 不可信工程的操作系统隔离 | 不在 MVP 范围 | 扩大执行范围前 |

设计评审重点：

- 硬性关键点能否被模型或 MCP 客户端绕过；
- 控制面消息是否只能来自开发者 UI；
- 外发策略是否覆盖所有云端调用路径；
- 编辑器 Undo 与文件级操作的撤销是否一致；
- 批量事务的 journal 是否足以恢复；
- 验收条件是否经开发者确认、测试是否验证真实需求；
- 引擎修改是否有可复现的必要性。

本稿（v0.4）反映 M6 结束时的实现：M0–M6 的内容已实现并有验收证据（`docs/m0` ~ `docs/m6`），实现中的修正见第 2.4 节；M7 起的内容（全面编辑器触点、Alpha 发布、MCP 等）仍是目标设计。本文不附带发布承诺。

## 18. 参考依据

v0.1 引用的核验日期为 2026-11-11。R9–R10 所述的 API 已在 M0 中通过 ClassDB 探测确认存在于 Godot 4.7.2（`docs/m0/api_probe.json`）；R9–R12 的链接本身尚未逐一访问核验。Godot `stable` 文档为可变引用，实施时须对应锁定版本。本文中的消息协议、工具、Schema、策略与测试计划均属 GodotForge 设计，不是上游已有功能。

- **[R1]** [Godot EditorPlugin](https://docs.godotengine.org/en/stable/classes/class_editorplugin.html)：编辑器扩展能力。
- **[R2]** [Godot EditorUndoRedoManager](https://docs.godotengine.org/en/stable/classes/class_editorundoredomanager.html)：编辑器撤销历史边界。
- **[R3]** [Godot Command line tutorial](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html)：headless、脚本检查与命令行参数。
- **[R4]** [Godot Thread-safe APIs](https://docs.godotengine.org/en/stable/tutorials/performance/thread_safe_apis.html)：场景树线程约束。
- **[R5]** [Godot Node](https://docs.godotengine.org/en/stable/classes/class_node.html)：节点 owner 与场景持久化。
- **[R6]** [DeepSeek Harness 官方介绍](https://www.deepseek.com/harness/en/) 与 [官方仓库](https://github.com/deepseek-ai/deepseek-harness)：可选外部框架；接口以锁定版本实测为准。
- **[R7]** [Qwen：llama.cpp 本地运行](https://qwen.readthedocs.io/en/latest/run_locally/llama.cpp.html)：本地推理路径参考。
- **[R8]** [Godot 官方许可说明](https://godotengine.org/license/)：使用、修改与再分发要求。
- **[R9]** [Godot EditorDebuggerPlugin](https://docs.godotengine.org/en/stable/classes/class_editordebuggerplugin.html)：编辑器侧调试扩展。
- **[R10]** [Godot EngineDebugger](https://docs.godotengine.org/en/stable/classes/class_enginedebugger.html)：游戏侧调试消息通道。
- **[R11]** [Godot：Custom modules in C++](https://docs.godotengine.org/en/stable/contributing/development/core_and_modules/custom_modules_in_cpp.html)：引擎模块与树外模块构建。
- **[R12]** [Model Context Protocol](https://modelcontextprotocol.io/)：外部 agent 接入协议。

架构沿革：v0.1 依据用户提供的“大模型微调作用”对话（标识 `6af21068-41d0-83ec-9f24-2a912fb106cf`）；v0.2 依据 2026-11-11 的设计讨论，确定模型无关、协作式 agent、编辑器深度融合、按需引擎增强四项方向。

## 19. 修订记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-11-11 | v0.1.0 | 初稿：本地 Qwen + DeepSeek Harness + Python Bridge + 语义层 + 事务编辑 + 自动验证 |
| 2026-11-11 | v0.2.0 | 产品定位改为协作式开发助手，不以一句话生成游戏为目标；模型改为模型无关（新增 Provider 层与能力档案，ADR-002）；Agent 循环由 Runtime 自有，Harness 降为可选适配（ADR-003）；新增第 4 章交互模型与自主度（三种模式、关键点、`ask_developer`、自主度策略、项目记忆）；架构改为 GDScript 插件层 + GDExtension EditorHost + Runtime sidecar + 调试探针；通信由 HTTP 短轮询改为双向 IPC；修改执行改为双轨（编辑器 Undo / 候选工作区事务，ADR-007）；新增外发策略与费用预算；验收条件改由开发者确认；黄金任务扩展为黄金场景 S-01~S-06；验收新增询问质量指标与 R-13~R-15；演进路线改为引用 ROADMAP，Fork 方式改为 `custom_modules` 优先 |
| 2026-11-11 | v0.2.1 | 文档拆分为总体设计 + 四个分册（Godot 侧、Agent 侧、接口协议、外围组件）；第 5 章改为系统分解概要，第 6 章改为接口协议概要并保留工具注册表（新增执行位置列）；原模块细节与协议细节移入分册 |
| 2026-11-12 | v0.3.0 | 写入 M0 结论：基线改为已确定的选型（Godot 4.7.2、Rust/gdext、Python Runtime、loopback WebSocket、`schemas/v2`）；新增第 2.3 节 M0 实测结论与 6 条教训；第 6 章增加消息 ID 约定与工具设计原则；第 8 章补充 LSP 实测、`unique_id` 与会话恢复对上下文选择的影响；第 9.2 节补充 Ctrl+Z 与脚本缓冲区实测、新文件识别延迟；第 14.3 节增加评测设计要求；第 15 章新增两项风险；第 17 章关闭 O-01~O-04、O-07，新增 O-14、O-15；第 12 章记录 M0 实际目录结构 |
| 2026-11-18 | v0.4.0 | 同步 M1–M6 的实现：新增第 2.4 节（实现中对设计的修正）；ADR-005 / ADR-010 注明实际做法（GDScript 执行、探针自动加载项，ADR-0004~0006）；CP-EXEC 覆盖编辑器内运行与临时调参；第 6.2 节工具表与注册表（2.10.0）一致（`project.index`、`game.*` / `runtime.*`、`validate.run`；`node.remove` 未实现；批量轨道自动选择），补充参数错误信息原则；第 9 章写入轨道 B 阈值与候选区在编辑器进程中执行；第 10 章写入验证副本、声明式测试计划、测试驱动器与 CP-REPAIR 的实际规则；第 11.3 节外发三档为 `deny` / `redact` / `confirm`、截图策略；第 14 章记录验收状态（A-09 移到 M8）；第 12 章更新实际目录；第 17 章关闭 O-06、O-08~O-10、O-15 |
| 2026-11-21 | v0.5.0 | 同步 M7–M8：Alpha 界面只提供执行模式，执行模式分手动 / 计划 / 自动三个权限档位（4.1，协议 2.12 的 `levels`）；CP-PLAN、CP-SCOPE、CP-EXEC、CP-REPAIR 的默认行为按档位（4.2）；`ask_developer` 可一次带多个问题，界面逐题显示（4.3）；档位只由开发者选择，`never` 与高影响类不受档位放宽（4.4）；第 2.4 节新增 M8 的修正（对话式 Dock、重复调用保护）；第 14 章记录 A-09 作为 Alpha 已知限制 |
| 2026-11-21 | v0.5.1 | 第 8.4 节注明引擎 API 参考尚未实现，设计见 AGENT.md 第 7.1 节；前端设计分册 FRONTEND.md |

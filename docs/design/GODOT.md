# GodotForge Godot 侧设计（插件层 + EditorHost）

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.2.0 |
| 编制日期 | 2026-11-11；最近修订 2026-11-18 |
| 状态 | M0–M7 已实现（实际模块与文件见第 2.1 节） |
| 上级文档 | [DESIGN.md](../DESIGN.md) |
| 相关文档 | [FRONTEND.md](FRONTEND.md)（界面细节） · [PROTOCOL.md](PROTOCOL.md) · [AGENT.md](AGENT.md) · [PERIPHERALS.md](PERIPHERALS.md) · [ROADMAP.md](../ROADMAP.md)（G 轨道） |

## 1. 职责边界

Godot 侧是 GodotForge 的“眼睛和手”，运行在 Godot 编辑器进程内。

| 负责 | 不负责 |
|---|---|
| 所有界面与交互 | 调用模型 |
| 读取编辑器状态（感知） | 决定做什么、是否询问（由 Agent 侧策略引擎决定） |
| 在主线程执行编辑器工具，并接入编辑器 Undo | 批量事务的快照、journal、恢复 |
| 渲染 diff、问题卡片、步骤 | 保存会话、审计、费用统计 |
| 启动并连接 Runtime | 运行 headless 验证 |
| 编辑器侧的调试器桥接 | 游戏侧探针（见 PERIPHERALS） |

原则：Godot 侧**不做决策，只做执行与呈现**。所有“是否执行”的判断都在 Agent 侧完成；Godot 侧仍做参数、路径和 epoch 校验，作为纵深防御。

## 2. 组成

```mermaid
flowchart TB
    subgraph PL[GDScript 插件层 addons/godotforge]
        PG[plugin.gd\n生命周期]
        DOCK[AgentDock]
        SP[StepPanel]
        QC[QuestionCard]
        TP[Touchpoints]
        ST[SettingsPage]
    end
    subgraph EH[GDExtension EditorHost]
        IPC[IpcClient]
        RL[RuntimeLauncher]
        CC[ContextCollector]
        TE[ToolExecutor\n主线程队列]
        UR[UndoIntegration]
        SB[ScriptBufferBridge]
        FO[FileOps]
        DR[DiffModel]
        IS[IndexScanner]
        DB[DebuggerBridge]
    end
    PL <-->|GDExtension 类与信号| EH
    IPC <-->|PROTOCOL| RT[(Agent Runtime)]
```

分工原则：GDScript 写 UI 与 hook 注册，迭代快、与编辑器风格一致；需要线程、性能或复杂逻辑的部分放进 GDExtension。

### 2.1 实现（截至 M6）

上图是目标设计。实际上，除 IndexScanner 外的 EditorHost 模块都在 GDScript 插件层实现（[ADR-0004](../adr/ADR-0004-ipc-stays-in-gdscript-m1.md) 通信、[ADR-0005](../adr/ADR-0005-editor-execution-stays-in-gdscript-m2.md) 工具执行）：编辑器 API 调用在 GDScript 中同样可靠，跨语言边界没有带来收益，性能也在预算内（每帧约 4ms）。EditorHost（Rust / gdext）只做工程索引扫描。

| 设计中的模块 | 实现（`editor/addons/godotforge/`） |
|---|---|
| `plugin.gd` | `plugin.gd`：注册与清理；请求队列（每帧预算、背压）；各卡片与面板的连接 |
| IpcClient / RuntimeLauncher | `ipc_client.gd`、`runtime_launcher.gd` |
| ContextCollector | `tool_executor.gd`（`editor.context`、`editor_epoch`）、`error_capture.gd`（`OS.add_logger`） |
| ToolExecutor | `tool_executor.gd`（读取类工具）、`editing.gd`（修改组与修改类工具）、`game_tools.gd`（`game.*` / `runtime.*`） |
| UndoIntegration / ScriptBufferBridge / FileOps / DiffModel | `editing.gd`（一条 `AI:` Undo 动作、脚本缓冲区的复合编辑、新建文件、实际 diff）；`batch.gd`（批量事务的编辑器侧：`fs.status`、`fs.refresh`、候选区场景操作）；`paths.gd`（路径策略，与 Runtime 同一套规则） |
| IndexScanner | EditorHost：`editor_host/src/scan.rs` |
| DebuggerBridge | `debugger_bridge.gd`（`EditorDebuggerPlugin`）；探针本身在 `probe/godotforge_probe.gd`，注册与导出排除在 `probe_control.gd`（ADR-0006） |
| AgentDock / StepPanel / QuestionCard / SettingsPage | `dock.gd`（M8 起为对话式面板：顶栏是状态、✓ 验证、＋ 新对话、⚙ 设置；对话流里是文字与卡片，等待的卡片在末尾，做完缩成一行；输入框下方是执行档位、模型与发送 / 停止；⚙ 打开的设置页暂时代替对话区）；`ui.gd`（卡片共用的样式：编号选项列表、❯ 主选项、折叠的“详情 ▸”、按键）；Dock 内的卡片：`plan_card.gd`、`step_card.gd`（修改组）、`question_card.gd`、`exec_card.gd`（执行授权）、`validation_card.gd`、`txn_card.gd`（批量事务）；`autonomy_panel.gd`（自主度与预算）；`settings_editor.gd`（M8：Godot 编辑器设置中的 Godotforge › 设置一栏，借用 Dock 的设置页，FRONTEND.md 3.2）；底部面板：`diff_panel.gd`（完整 diff）、`runtime_panel.gd`（运行时面板，M6） |
| Touchpoints | `touchpoints.gd`（M7）：场景树、文件系统、Inspector 属性的右键菜单（`EditorContextMenuPlugin`），预设动作与“改这个…”的小输入框；任务经 `plugin.gd` 的同一个 `_start_task` 进入 Dock 的对话，通知用 `EditorToaster`；代码编辑器的选区动作与报错入口（右键处有捕获到的报错时“修复这里的报错”）；AI 写入的行在我们自己的 gutter 中标记，文本再变化即清除；编辑器快捷键 Ctrl+Alt+Q（解释当前选中的内容）/ Ctrl+Alt+A（改当前选中的内容…，可在编辑器设置中改键）；卡片等待开发者而 GodotForge 面板不在眼前时发通知 |

真实编辑器中的测试套件在 `m0/` ~ `m8/`，由 `scripts/` 下的脚本启动（第 8 节）。

## 3. 插件层（GDScript）

### 3.1 组件

| 组件 | 位置 | 职责 |
|---|---|---|
| `plugin.gd` | EditorPlugin 入口 | 加载 EditorHost；注册 / 清理 Dock、底部面板、菜单、Inspector 插件、调试器插件 |
| AgentDock | 右侧 Dock | 对话、流式输出、模型选择、模式切换、连接状态、取消、会话历史 |
| StepPanel | 底部面板 | 计划、步骤列表与状态、diff 审查、验证结果、批量事务预览 |
| QuestionCard | Dock 内 | 渲染 `ask_developer`：选项、利弊、推荐、自由输入、“先解释区别” |
| Touchpoints | 各编辑器位置 | 右键菜单、Inspector 入口、代码编辑器选区操作、报错入口（M7 完整化） |
| SettingsPage | Dock 内设置页 | Provider 与模型、自主度、外发策略、预算、执行授权 |

### 3.2 生命周期规则

- `_enter_tree` 中注册的所有内容 MUST 在 `_exit_tree` 中成对清理：Dock、面板、菜单项、Inspector 插件、调试器插件、信号连接、计时器。
- 插件禁用后编辑器界面恢复原样，不残留菜单、面板或自动加载项。调试探针的自动加载项（开发者确认后注册，ADR-0006）在插件禁用时由 `_disable_plugin` 移除。M7 起还有：四个右键菜单插件、两个编辑器快捷键、“改这个…”的小输入框、AI 写入行的 gutter，都在 `touchpoints.gd` 的 `unregister()` 中移除。`scripts/m7_lifecycle.ps1` 在真实编辑器中检查：禁用后没有任何 GodotForge 节点、菜单项、快捷键、gutter 或探针自动加载项，再次启用时每项只注册一次（检查器是一个只在测试时放进工程的独立插件，GodotForge 被禁用时它仍在运行）。
- 插件启动时在每个导出预设的排除过滤器中加入 `addons/godotforge/*`（逐行编辑 `export_presets.cfg`，保留开发者的过滤项）；Godot 自带的导出步骤先处理脚本与 GDExtension，导出插件看不到它们，只有预设的排除过滤器能把 GodotForge 挡在导出产物之外（A-12，M6 5.7）。
- EditorHost 加载失败（平台不匹配、版本不兼容）时，插件显示错误说明并保持编辑器可用，不抛出未处理异常。

### 3.3 交互规范

界面本身（Dock 布局、卡片、对话历史、设置入口）的现状与计划中的改动见 [FRONTEND.md](FRONTEND.md)。

- AI 产生的内容统一带 AI 标识；AI 的 Undo 记录统一以 `AI:` 开头。
- 不弹出模态对话框打断开发者；需要决策时通过 Dock 中的卡片与非打断式通知提示。
- 所有控制面操作（应用、批准、授权等）都来自开发者明确的操作，不能由键盘焦点意外触发。M8 起卡片可以用数字键选择选项、Enter 选 ❯ 主选项：只作用于正在等待的那一张卡片，只在焦点在 Dock 内（输入框为空时的 Enter）生效，按键与点击走同一个按钮信号。
- 一张卡片一次只要求一个决定；多个问题逐题显示（M8）。
- 流式输出期间，开发者可以随时取消；取消后 UI 必须等收到 Runtime 的确认再显示“已取消”。

## 4. EditorHost（GDExtension）

### 4.1 模块

| 模块 | 职责 |
|---|---|
| IpcClient | 连接 Runtime、握手、鉴权、重连、事件序号与去重、请求超时；运行在工作线程 |
| RuntimeLauncher | 读取发现文件；按需启动 Runtime；监视进程退出 |
| ContextCollector | 采集编辑器状态，维护 `editor_epoch`，防抖后推送 `context.update` |
| ToolExecutor | 接收 `tool.invoke`，入主线程队列，校验后执行，回报结果 |
| UndoIntegration | 把一个步骤的操作封装为一条 `EditorUndoRedoManager` 动作 |
| ScriptBufferBridge | 修改已打开脚本的编辑器缓冲区 |
| FileOps | 执行文件级操作（新建场景 / 脚本、写入未打开的文件），回报前后 Hash |
| DiffModel | 把工具结果和提案转换成 UI 可渲染的结构化 diff |
| IndexScanner | 后台扫描工程文件、计算 Hash、提取场景 / 资源依赖摘要，供 Agent 侧语义层使用 |
| DebuggerBridge | 编辑器侧 `EditorDebuggerPlugin`：与游戏内探针收发消息（M6） |

实际实现位置见第 2.1 节：除 IndexScanner 外都在 GDScript 中，`IpcClient` 在主线程上用 `WebSocketPeer` 轮询，没有工作线程。

### 4.2 线程模型

- IpcClient 和 IndexScanner 在工作线程运行。
- 所有对 SceneTree、Resource、编辑器 UI、`EditorInterface` 的访问 MUST 在主线程进行 [DESIGN R4]。
- 工作线程收到 `tool.invoke` 后只入队；主线程在每帧的空闲阶段处理队列，**每帧处理时间上限默认 4ms**，超过的工作留到下一帧，保证编辑器不卡顿。
- 主线程执行完成后，结果交回工作线程发送。

### 4.3 `editor_epoch`

`editor_epoch` 是一个单调递增的整数，表示“编辑器中与 AI 相关的状态发生过变化”。以下事件发生时递增（具体信号名需在锁定版本上验证）：

- 场景切换、打开、关闭、重载；
- Undo 历史变化（`EditorUndoRedoManager` 的历史 / 版本变化信号）；
- 脚本编辑器中当前脚本文本变化；
- 资源保存；
- 文件系统变化（`EditorFileSystem` 信号）。

ToolExecutor 在执行前比较 `base_epoch`。AI 自己的操作也会使 epoch 增加，执行结果中返回 `new_epoch`，Runtime 据此更新基线。

公开 API 无法可靠识别某类状态变化时，按“可能已变化”处理（递增 epoch），宁可让 Runtime 多读一次，也不基于过期状态修改。

### 4.4 工具执行流程

```text
收到 tool.invoke
 → 校验 Schema 与 Godot 类型（未知字段拒绝）
 → 校验路径（res:// 内、非排除目录）
 → 比较 base_epoch，不一致 → EDITOR_STATE_CHANGED
 → 入主线程队列
 → 主线程：
     若属于 Undo 组 → 加入当前 UndoRedo 动作；final 时 commit_action
     场景修改 → 通过 UndoRedo 的 do/undo 方法与属性执行
     已打开脚本 → ScriptBufferBridge
     文件级操作 → FileOps（记录前后 Hash）
 → 生成实际 diff，递增 epoch
 → 返回 tool.result
```

M2 实现（`editing.gd`）：修改组先校验全部、再按顺序执行（每项带回滚，后面的项可以依赖前面的），最后把场景修改记录为一条 Undo 动作（`commit_action(false)`，只记录不重复执行）；请求在 `_process` 中按每帧约 4ms 的预算处理，排队超过 64 个返回 `EDITOR_BUSY`。

新增节点 MUST 设置正确的 `owner`，否则保存时不会写入场景文件；对场景修改的步骤，在开发者保存后由 Runtime 发起一次重载校验（A-06）。

继承场景、外部实例的覆盖属性、可编辑子节点等复杂结构，首版检测到后返回 `UNSUPPORTED_OPERATION`，由 agent 告知开发者手动处理，不静默展开或重写。

### 4.5 脚本修改

- **已打开的脚本：** 通过脚本编辑器取得对应的 `CodeEdit`，在一次复合编辑（`begin_complex_operation` / `end_complex_operation`）中替换指定范围文本，使其成为代码编辑器撤销栈中的一步；缓冲区保持“未保存”状态，由开发者保存。
- **未打开的脚本：** 由 FileOps 写盘（同目录临时文件 + 替换），随后通知 `EditorFileSystem` 更新该文件；回报前后 Hash。该操作不在编辑器 Undo 中，由 Agent 侧的文件操作账本负责撤销。
- 每次修改都带 `expected_hash`（针对缓冲区当前文本或磁盘内容）；不一致时拒绝。
- **换行**（M6 实测）：`CodeEdit` 会去掉 `\r`。磁盘上用 Windows 换行（CRLF）保存的脚本，`script.read` 与修改前检查都按脚本编辑器持有的样子读取（`\r\n` → `\n`），这样模型抄写的 `old_text`、Runtime 计算的 Hash 与应用修改的缓冲区三者一致。

### 4.6 diff 模型

| 类型 | 内容 |
|---|---|
| 文本 | 统一 diff（按行），带文件路径与前后 Hash |
| 节点 | 新增 / 删除 / 移动的节点路径、类型 |
| 属性 | 节点路径、属性名、旧值、新值（带类型的 Variant） |
| 信号 | 新增 / 删除的连接 |
| 项目设置 | InputMap、白名单设置项的变化 |
| 二进制 | 只显示类型、大小、Hash；首版不自动覆盖 |

`ask` 级别的步骤在执行前展示**提案 diff**（由 Agent 侧根据工具参数生成）；执行后以 EditorHost 返回的**实际 diff** 为准，两者不一致时在 UI 中标出。

### 4.7 IndexScanner

- 首次连接时扫描全工程，生成“路径 + 大小 + 修改时间 + SHA-256”清单与场景 / 资源依赖摘要（解析 `.tscn` / `.tres` 的外部资源引用）。
- 之后根据文件系统信号增量更新；大文件只算 Hash 不读内容。
- 结果以分批通知发给 Runtime，由 Agent 侧语义层建图。
- M1 实现（`editor_host/src/scan.rs`）：增量扫描不依赖文件系统信号的完整性，而是重新遍历并按“大小 + 修改时间”复用缓存的 Hash，只重算变化的文件；文件系统信号只用来触发（防抖 1 秒）。依赖摘要：`.tscn` / `.tres` 的 `ext_resource`（path 或 uid），`.gd` / `.gdshader` / `project.godot` 中的 `res://` 字符串字面量。不索引：隐藏目录、带 `.gdignore` 的目录（与 Godot 一致；M8 起，发布包随带的 Python 就在这样的目录里）、`.import` / `.uid` 元数据、符号链接与 junction、疑似凭据与私钥的文件。

## 5. 编辑器 API 可用性矩阵

本表是 M0 的交付物，M1–M7 中补充了实际使用的结果；其中的缺口汇总在 [能力缺口清单 v1](../m8/engine_gaps_v1.md)（M8，M11 的输入）。锁定版本为 Godot 4.7.2。2026-11-11 通过 ClassDB 探测，确认下列类、方法、信号全部存在（`docs/m0/api_probe.json`）；随后用行为测试在**无头和有界面两种编辑器**中验证了实际行为（`docs/m0/behavior_report*.json`，脚本 `scripts/m0_behavior.ps1`）。状态含义：**已验证**表示行为已经测试确认；**存在**表示只确认存在，行为待测；**待验证**表示尚未探测。

| API / 机制 | 用途 | 风险 | 状态 |
|---|---|---|---|
| `EditorPlugin`、`EditorInterface` | 插件入口、访问编辑器 | 低 | 已验证 |
| `EditorUndoRedoManager` | 小步修改撤销 | 跨场景不统一；文件操作不在其中 | 已验证：AI 动作以 `AI:` 名称进入历史；**真实 Ctrl+Z 按键事件**可撤销（无头 / 有界面均通过） |
| Undo 历史变化信号 | `editor_epoch` | 信号名与触发时机需确认 | 存在（`history_changed`、`version_changed`）；epoch 冲突检测已验证 |
| `EditorSelection` | 选中对象 | 低 | 存在 |
| `ScriptEditor` / `CodeEdit` | 当前脚本、光标、缓冲区修改 | 缓冲区与磁盘同步行为 | 已验证：`edit_script` 打开后取得 `CodeEdit`；`begin/end_complex_operation` 包裹的修改只改缓冲区、不写盘，标记为未保存，一次 undo 完整恢复，redo 可重做 |
| `EditorInspectorPlugin` | Inspector 触点 | 低 | 存在 |
| `EditorContextMenuPlugin` | 右键菜单触点 | 各槽位给出的参数不同，文档没有写 | 已验证（M7，真实编辑器中打开真实的右键菜单）：场景树——菜单得到相对场景根的节点路径，回调得到 Node 数组；文件系统——菜单与回调都得到 `res://` 路径的 `PackedStringArray`；Inspector 属性（`CONTEXT_SLOT_INSPECTOR_PROPERTY`）——菜单得到 `[对象实例 ID, 属性名]`，回调得到 `EditorProperty` 控件本身（不是数组），用 `get_edited_object()` / `get_edited_property()` 取目标；代码编辑器（`CONTEXT_SLOT_SCRIPT_EDITOR_CODE`）——目标从 `ScriptEditor.get_current_script()` 与当前编辑器的 `CodeEdit`（选区或光标行）取得 |
| `TextEdit.set_line_background_color` | 标记 AI 写入的行 | 高 | **不可用于此目的**（M7 实测）：脚本编辑器在文本变化约 1.5 秒后重新校验脚本时，重置所有行的背景色，标记随即消失。改用插件自己的 gutter（`add_gutter`，`GUTTER_TYPE_STRING`）：脚本编辑器不动它，标记随行移动，移除 gutter 即清除全部标记 |
| `EditorToaster` | 非打断式通知 | 低 | 已验证（M7）：`push_toast(message, severity, tooltip)`，`SEVERITY_INFO / WARNING / ERROR`；通知不能带点击回调，所以只能说明“在 GodotForge 面板中” |
| `EditorSettings.add_shortcut` / `is_shortcut` | 编辑器快捷键 | 与内置快捷键冲突 | 已验证（M7）：注册后出现在编辑器设置的快捷键列表中，可以改键；插件的 `_shortcut_input` 收到按键。Ctrl+Alt+E / Ctrl+Alt+G 已被内置快捷键占用（在外部程序中打开、对齐变换），改用 Ctrl+Alt+Q / Ctrl+Alt+A；测试用 `get_shortcut_list()` 检查不冲突 |
| 场景树节点标记 | 标出 AI 改过的节点 | 无公开 API | **缺口**（M7）：场景面板（`SceneTreeDock`）没有暴露给插件，`EditorInterface` 也没有取得它的方法；给它内部的 `Tree` 加图标属于改动编辑器内部结构，编辑器重建树时也会丢失。修改组卡片已列出改过的节点；列入引擎增强缺口清单（DESIGN 16.1、ROADMAP G11-x） |
| `EditorFileSystem` | 文件变化、刷新 | 事件可能合并或丢失 | 部分验证：有界面编辑器中 `update_file` 后立即识别新脚本；**无头模式下立即查询类型为空**（需等待扫描） |
| `EditorDebuggerPlugin` | 运行时消息通道 | 自定义消息协议 | 已验证（M6）：带前缀的消息（`godotforge:`）双向收发，大数据分块；`EngineDebugger.is_active()` 区分编辑器调试会话 |
| 播放接口（`play_main_scene` / `play_custom_scene` / `stop_playing_scene`） | 编辑器内运行 | 低 | 已验证（M6）：`game.run` / `game.stop`。M5 的验证改为无头进程，不用播放接口 |
| 内置 GDScript 语言服务器 | 诊断、符号 | 需编辑器开启；端口配置 | 已验证：默认 127.0.0.1:6005，**无头模式也会启动**；`initialize` 成功，`didOpen` 后收到 `publishDiagnostics`，行号与消息准确 |
| 日志 / 输出面板捕获 | 报错感知 | 可用接口随版本变化 | 已验证：`OS.add_logger` 捕获 print、警告、错误；错误带 GDScript 调用栈。Logger 子类须为 `@tool` 才能在编辑器中实例化 |
| `EditorExportPlugin` | 导出时排除探针 | 中 | 已验证（M6）：**不能**排除脚本与 GDExtension——Godot 自带的导出步骤先处理它们（脚本编译为 `.gdc`），导出插件看不到；改用导出预设的排除过滤器，导出插件只在导出期间拿掉探针自动加载项并检查预设 |
| `CodeEdit` 文本 | 脚本修改 | 换行 | 已验证（M6）：设置文本时去掉 `\r`；读取磁盘脚本时同样处理（第 4.5 节） |
| `EditorDock` / `add_dock` | 新式 Dock 接口 | 旧接口 `add_control_to_dock` 是否弃用 | 存在（M0 仍使用旧接口，M1 评估迁移） |
| 行内建议 / ghost text | 代码内联建议 | 预计无公开 API | 待验证（候选缺口） |
| 视口叠加绘制 | 场景可视化 diff | 能力有限 | 待验证（候选缺口） |

## 6. GDExtension 构建与分发

- **语言选型（M0）：** 已确定 Rust + godot-rust/gdext（[ADR-0001](../adr/ADR-0001-gdextension-rust-gdext.md)）。
- **首次打开时的退出崩溃（M6 发现并修复）：** 插件被禁用、但 EditorHost 的库仍在工程中时，第一次用编辑器打开或导入这个工程（还没有 `.godot` 目录），编辑器退出时崩溃。原因是 Godot 4.7.2 自身的竞争：扩展在首次扫描中途加载，编辑器在工作线程上重新生成帮助文档并延迟安排最后一步；编辑器很快退出时，这一步在文档数据释放之后才执行。EditorHost 在编辑器中加载后延迟一帧等待该线程结束（`settle_editor_docs`），使这一步在编辑器仍存在时执行。在扩展的关闭回调里做不行——那时编辑器已被销毁。`tests/runtime/test_export.py` 覆盖（M6 5.7）。
- **版本绑定：** GDExtension 绑定库版本与锁定的 Godot 版本匹配；`.gdextension` 文件声明最低兼容版本。
- **平台：** M1–M8 只构建 Windows x86_64（debug / release）。M9 起，`scripts/build_editor_host.py` 在 Linux（x86_64、arm64）与 macOS 上构建，库名见 `editor_host.gdextension`；发布包仍只有 Windows 版（M9 5.8）。
- **分发：** 二进制放在 `addons/godotforge/bin/`，不提交到主仓库（CI 产物或 Git LFS）。
- **只在编辑器中加载：** EditorHost 声明为编辑器专用，不进入游戏运行与导出产物。

## 7. 降级与容错

| 情况 | 行为 |
|---|---|
| Runtime 未启动或崩溃 | Dock 显示离线；编辑器所有原生功能正常；自动重试启动，失败时提示 |
| 协议主版本不兼容 | 只读提示，禁止任何修改 |
| GDExtension 加载失败 | 只停用工程索引（Dock 状态栏显示“工程索引不可用”），其余功能照常（工具执行在 GDScript 中，见第 2.1 节）；CI 中有专门的“无 EditorHost”降级测试 |
| 工具执行中编辑器状态变化 | 返回 `EDITOR_STATE_CHANGED`，不执行 |
| 主线程队列积压 | 超过阈值时拒绝新的工具请求（背压），提示 Runtime 稍后重试 |

## 8. 测试

| 层级 | 内容 | 工具 |
|---|---|---|
| 单元 | IndexScanner（Rust）；GDScript 静态检查（`godot --check-only`） | `cargo test`；CI 的 gdscript 步骤 |
| 合同 | 对 Mock Runtime 与黄金消息夹具；编辑器侧的真实流量录制逐条校验 | PROTOCOL 第 10 节 |
| 编辑器集成 | 在锁定版本的真实编辑器中加载插件，执行工具并检查 Undo（真实 Ctrl+Z 按键）、owner、保存后重载、卡片与面板 | 自写的 GDScript 套件 `addons/godotforge/m0/` ~ `m6/`（没有引入 GUT / gdUnit4），由 `scripts/m*_*.ps1` 启动，`scripts/ci.ps1` 的 editor 层运行 |
| 实测 | 真实模型驱动真实编辑器（S-01~S-04、S-06、M6 手感问题） | `scripts/ci.ps1 -Models` |
| 手工 | UI 交互、触点、视觉 | 每个里程碑的检查清单 |

## 9. 性能目标（M0 后确认）

| 指标 | 初始目标 |
|---|---|
| 每帧主线程预算 | ≤ 4ms |
| `context.update` 采集 | ≤ 10ms（不含 IndexScanner） |
| 单个工具执行（不含保存） | ≤ 50ms |
| 首次索引（1000 个资源以内） | ≤ 30 秒，后台进行，不阻塞编辑器 |

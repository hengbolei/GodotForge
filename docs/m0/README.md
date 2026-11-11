# M0 技术验证记录

| 项目 | 内容 |
|---|---|
| 里程碑 | M0 技术验证与设计定稿（[ROADMAP](../ROADMAP.md)） |
| 状态 | 已完成 |
| 开始日期 | 2026-11-11 |
| 完成日期 | 2026-11-12 |
| 结论汇总 | [DESIGN v0.3 第 2.3 节](../DESIGN.md#23-m0-实测结论) |
| 环境 | Windows 11、RTX 4060 Laptop 8GB、32GB 内存、Godot 4.7.2、Python 3.12.10、Rust 1.99.1（GNU） |

## 1. 工作项进度

| 编号 | 工作项 | 状态 | 结果 / 证据 |
|---|---|---|---|
| G0-1 | 锁定 Godot 版本 | 已完成 | 4.7.2 stable，副本在 `engine/bin/`，SHA-256 见 `toolchain.lock.json` |
| G0-2 | GDExtension 选型 | 已调整（只做 gdext） | [ADR-0001](../adr/ADR-0001-gdextension-rust-gdext.md)；`editor_host/` 原型加载成功 |
| G0-3 | 编辑器 API 可用性矩阵 | 已完成 | 存在性全部通过（`api_probe.json`）；行为测试 5 组在无头与有界面编辑器中均通过（第 6 节）；右键菜单的实际点击留待手动检查 |
| I0-1 | 协议草案 | 已完成 | 传输选型 [ADR-0003](../adr/ADR-0003-transport-websocket.md)；M0 子集已写成 `schemas/v2/` 并有合同测试（第 7 节） |
| I0-2 | 最小往返原型 | 已完成 | 无模型往返 14/14；含模型（DeepSeek）驱动真实编辑器 15/15（第 5 节） |
| A0-1 | Runtime 语言选型 | 已完成 | [ADR-0002](../adr/ADR-0002-runtime-python.md) |
| A0-2 | Provider 冒烟 | 已完成（仅云端） | DeepSeek：多轮工具调用 5/5、流式、取消均通过（`provider_smoke_deepseek.json`）；本地 Provider 按决定留到 M1 |
| A0-3 | 模型能力摸底 | 已调整（仅 DeepSeek，每任务 3 次） | 5 个标准任务 15/15（`eval_deepseek.json`）；本地模型与更大样本留到 M1 |
| P0-1 | 本地模型确认 | 已调整（M0 不测本地） | 已发现本机模型文件与 llama-server、Ollama，留到 M1 |
| P0-2 | 能力探测脚本 | 部分完成 | 云端冒烟脚本覆盖工具调用、流式、取消；本地与上下文长度测试待补 |

## 2. 如何复现

```powershell
# 1) Runtime 依赖
python -m venv runtime\.venv
runtime\.venv\Scripts\python.exe -m pip install -r runtime\requirements.txt

# 2) 编辑器 API 探测（写入 docs/m0/api_probe.json）
$env:GODOTFORGE_M0_PROBE="1"; $env:GODOTFORGE_M0_PROBE_QUIT="1"
engine\bin\Godot_v4.7.2-stable_win64_console.exe --headless --editor --path editor

# 3) 编辑器 ↔ Runtime 往返（写入 docs/m0/roundtrip_report.json）
powershell -ExecutionPolicy Bypass -File scripts\m0_roundtrip.ps1

# 4) 构建 EditorHost（gdext）
powershell -ExecutionPolicy Bypass -File scripts\build_editor_host.ps1

# 5) DeepSeek 冒烟（需先设置 DEEPSEEK_API_KEY）
cd runtime; .venv\Scripts\python.exe -m godotforge_runtime.smoke_provider --report ..\docs\m0\provider_smoke_deepseek.json

# 5b) 模型能力摸底：DeepSeek 驱动无头编辑器完成标准任务（写入 docs/m0/eval_deepseek.json）
powershell -ExecutionPolicy Bypass -File scripts\m0_eval.ps1 -Repeat 3

# 6) 在编辑器中手动试用：先启动 Runtime，再用编辑器打开 editor/ 项目，在右侧 GodotForge Dock 中输入需求
cd runtime; .venv\Scripts\python.exe -m godotforge_runtime --mode serve
```

## 3. 往返验证结果（2026-11-11）

`scripts/m0_roundtrip.ps1`：Python Runtime（demo 模式，无模型）驱动无头编辑器中的插件，14 项检查全部通过，平均往返 8.2ms（最小 1.1ms，最大 29.2ms，最大值为保存场景）。

| 验证点 | 结论 |
|---|---|
| 握手与鉴权 | 发现文件 + token；token 不出现在日志 |
| `tool.invoke` 双向请求 | Runtime 作为服务端也能向编辑器发起请求 |
| `EditorUndoRedoManager` | 添加节点、设置属性各形成一条 `AI:` Undo 记录；撤销后属性正确恢复 |
| `editor_epoch` 冲突检测 | 过期 `base_epoch` 被拒绝（`EDITOR_STATE_CHANGED`） |
| 参数校验 | 不存在的类型、类型不匹配的值被拒绝（`INVALID_ARGUMENT`） |
| owner 与持久化 | 保存后场景文件包含新节点与属性值 |

## 4. DeepSeek Provider 冒烟（2026-11-12）

模型 `deepseek-chat`，OpenAI 兼容接口。Key 只从环境变量读取，不写入任何文件或日志。

| 检查 | 结果 |
|---|---|
| 多轮工具调用（模拟编辑器回应） | 5/5；每次都是 `editor.context` → `scene.inspect` → `node.add`，参数格式错误 0 次，单次约 3–4 秒 |
| 流式输出 | 正常；首个 token 约 1.0–1.1 秒 |
| 取消 | 读到第 3 块后中断，连接随即关闭 |

第一版冒烟测试只检查第一轮有没有直接调用 `node.add`，结果 0/5。原因是模型总会先读编辑器状态，这本身是合理的做法。测试改为多轮后通过。**结论：评测不应要求模型跳过信息收集步骤。**

## 5. 模型能力摸底：真实模型驱动真实编辑器（2026-11-12）

`scripts/m0_eval.ps1`：Runtime 以 eval 模式运行，DeepSeek 通过插件操作无头编辑器。每次运行使用独立的新场景，结束后从编辑器状态核对结果。

| 任务 | 通过 | 平均工具调用 | 工具错误 | 平均耗时 |
|---|---|---|---|---|
| T1 添加 Area2D 子节点 | 3/3 | 3.0 | 0 | 5.3s |
| T2 添加 Sprite2D 并设置位置 | 3/3 | 3.0 | 0 | 5.5s |
| T3 两层嵌套添加节点 | 3/3 | 4.0 | 0 | 6.6s |
| T4 设置 Color 属性（modulate） | 3/3 | 2.0 | 0 | 3.6s |
| T5 只读提问（不得修改） | 3/3 | 1.0 | 0 | 2.5s |
| **合计** | **15/15** | | | 输入约 5.3 万 token，输出约 2.8 千 token |

**过程中的两次修正（都是我们这边的问题，不是模型的问题）：**

1. 第一次测试只通过 6/15。`scene.inspect` 只返回节点路径（根节点是 `.`）和类型，没有返回节点名，模型找不到“Player”，于是停下来询问“是否指根节点 CharacterBody2D？”。补上 `name` 字段后，编辑类任务全部通过。**这说明工具返回的信息是否完整，对成功率的影响远大于模型本身；同时，模型在信息不足时会先问清楚而不是猜，符合 CP-CLARIFY 的设计。**
2. 第二次测试 14/15，失败的一次在只读任务中看到了一个不该存在的 Hurtbox。诊断发现，编辑器启动时会从 `.godot/editor/editor_layout.cfg` 恢复上次会话打开的所有场景，测试之间因此不隔离。原因未能完全复现，测试脚本现在会在启动前清理会话布局。之后的干净运行全部通过。

**局限：** 只有一个云端模型；任务简单，只涉及单个场景的节点和属性；每个任务只跑了 3 次；M0 的 agent 循环没有计划确认，也没有 `ask_developer`。这些结果只能说明“链路可用、工具设计方向正确”，不能代表复杂任务上的能力。

## 6. 编辑器 API 行为验证（2026-11-12）

`scripts/m0_behavior.ps1`（加 `-Gui` 在有界面的编辑器中运行）。测试代码：`editor/addons/godotforge/m0/behavior_tests.gd`。

| 测试 | 无头 | 有界面 | 要点 |
|---|---|---|---|
| Ctrl+Z 撤销 AI 动作 | 通过 | 通过 | 通过 `EditorUndoRedoManager` 提交的动作，用真实 Ctrl+Z 按键事件即可撤销；走的是开发者实际使用的路径 |
| 脚本缓冲区修改 | 通过 | 通过 | 一次复合编辑 = 一步撤销；修改只在缓冲区，磁盘不变；版本号标记为未保存；撤销后回到“已保存”版本 |
| 日志捕获 | 通过 | 通过 | `OS.add_logger` 能拿到 print、警告、错误，错误附带 GDScript 调用栈 |
| 右键菜单插件 | 通过 | 通过 | 只验证了注册与移除；实际右键点击需手动检查 |
| 内置 LSP | 通过 | 通过 | 无头模式也会启动；对一个有错的脚本返回 4 条诊断，行号与消息准确；支持补全、跳转、悬停、重命名等能力 |

**有界面与无头的差异：** `EditorFileSystem.update_file()` 之后立即查询文件类型，有界面编辑器返回 `GDScript`，无头模式返回空。FileOps 写入新文件后不能假设编辑器立即识别，需要等扫描完成或做重试。

## 7. Schema 与合同测试（2026-11-12）

| 交付 | 内容 |
|---|---|
| `schemas/v2/` | 公共定义、JSON-RPC 信封、6 个方法、9 个工具（args / result），以及注册表 `registry.json`（风险类别、执行位置、模型是否可见） |
| Runtime 接入 | `godotforge_runtime/schemas.py`：模型可见的工具清单**由注册表生成**（不再手写）；模型给出的参数先按 Schema 校验，不合格不发给编辑器；编辑器返回结果也按 Schema 检查 |
| 流量录制 | 设置 `GODOTFORGE_RECORD` 后 Runtime 记录每一帧消息，token 与项目路径脱敏；两个测试脚本默认开启 |
| 合同测试 | `runtime\.venv\Scripts\python.exe -m pytest tests/contract -q`：**68 项全部通过** |

合同测试覆盖：
- 每个 Schema 文件合法；注册表引用的文件都存在，且没有未登记的 Schema 文件。
- 29 个夹具用例，包括数字 ID、未知字段、绝对路径、不带类型的值、非 UI 来源的 `task.start`，以及缺少节点名的 `scene.inspect` 结果（即导致 6/15 的那个缺陷）。
- Runtime 生成的工具清单与注册表一致，且不含 `$ref`（因为有的 Provider 不解析引用）。
- GDScript `tool_executor.gd` 处理的工具恰好就是注册表中的工具。
- 两份录制的真实流量（无模型往返、DeepSeek 驱动的评测）逐条符合协议：信封、方向、请求或通知类型、参数、结果、请求是否都有应答。
- 5 个变异测试：故意删除节点名、改成数字 ID、颠倒方向、删除应答、伪造非 UI 来源的 `task.start`，检查器都能发现。

真实流量中 Schema 拒绝 0 次、结果违规 0 次。

**新发现：** 由 Schema 生成的工具清单更完整（包含类型约束、正则、带类型值的各个分支），提示词变长：评测中每个任务的输入 token 从约 3.5k 增加到约 6.6k。M1 需要权衡：给模型看的清单可以去掉正则等只用于校验的约束（校验仍在 Runtime 中完整执行），同时利用 Provider 的上下文缓存。

## 8. 发现与注意事项

1. **4.7 场景格式**：保存的 `.tscn` 中每个节点带 `unique_id=`。场景文本比较与 diff 需要考虑该字段。
2. **无头模式保存场景**：会报一条 `texture_2d_get` 的 `Parameter "t" is null` 错误，是无头 dummy 渲染器生成缩略图失败所致，不影响保存结果。测试日志中应过滤这一条，不能当作失败。
3. **JSON 数字**：GDScript 的 `JSON.parse_string` 会把整数解析为浮点数。协议中的 ID 统一用字符串，整数字段在接收端显式转换。
4. **OpenAI 风格函数名不允许 `.`**：Provider 层把 `node.add` 映射为 `node__add`，返回时再映射回来。
5. **M0 调试工具**：`debug.scene_open`、`debug.scene_save`、`debug.undo` 只用于自动化验证，M1 前移除或限制在测试构建中。`debug.undo` 直接调用场景历史的 `UndoRedo.undo()`，与开发者按 Ctrl+Z 的路径不完全相同，需在有界面的编辑器中再验证一次。
6. **API 探测范围**：`api_probe.json` 只证明类、方法、信号存在。行为（脚本缓冲区修改、LSP 实际可连、日志捕获、右键菜单插件）仍需逐项验证。
7. **编辑器设置**：内置 GDScript LSP 默认 `127.0.0.1:6005`，调试端口 6007。
8. **编辑器会话恢复**：编辑器会恢复上次打开的场景。自动化测试必须先清理 `.godot/editor/editor_layout.cfg`；产品层面，`editor.context` 中的 `open_scenes` 可能包含开发者很久以前打开的场景，上下文选择时不应全部交给模型。
9. **工具返回信息要完整**：节点名、类型、路径都要返回。缺少一个字段，成功率就从 15/15 掉到 6/15。M1 设计工具 Schema 时要按“模型完成任务需要什么”来设计返回值。
10. **`EditorInterface.close_scene()`** 在 4.7.2 中可用，可以关闭当前场景；含未保存修改的场景在无头模式下也能直接关闭，不会弹出确认。在有界面的编辑器中行为可能不同，待验证。
11. **编辑器中实例化脚本必须是 `@tool`**：非 tool 脚本 `can_instantiate()` 返回 false 且不报错。插件中所有需要实例化的脚本（Logger、右键菜单、Inspector 插件等）都要加 `@tool`。
12. **LSP 可以直接给 Runtime 用**：Runtime 的 LspClient 直接连接编辑器内置 LSP 获取诊断，无需自己解析 GDScript。M0 测试是在编辑器内用 GDScript 连接的；Runtime 侧（Python）的客户端在 M1 实现。
13. **有界面编辑器会重写 `project.godot`**：补上标准注释头，内容不变。提交时会看到这个差异。

## 9. 剩余工作（完成 M0 前）

- [x] DeepSeek Provider 冒烟（A0-2）与含模型的往返（I0-2）。
- [x] 模型能力摸底（A0-3，已调整：仅 DeepSeek，每任务 3 次）。
- [x] API 行为验证（G0-3）。剩余手动项：在有界面编辑器中实际右键点击菜单。
- [x] 把 M0 协议子集写成 `schemas/v2/` 中的 JSON Schema，并建立合同测试（I0-1；I1-1、I1-3 的 M0 部分）。
- [x] 把以上结论写入 DESIGN v0.3，并在 ROADMAP 中登记 M0 完成。

**移交 M1 的事项：** 本地 Provider 实测与模型 manifest（O-05、O-06）；精简给模型看的工具清单（O-15）；Mock Runtime / Mock Editor（I1-2）；合同测试接入 CI（I1-3）；发现文件按编辑器实例区分、插件自动启动 Runtime（RuntimeLauncher）；移除或隔离 `debug.*` 工具；在有界面编辑器中手动检查右键菜单。

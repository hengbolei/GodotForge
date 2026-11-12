# M2 原生编辑：建议模式

| 项目 | 内容 |
|---|---|
| 里程碑 | M2（[ROADMAP](../ROADMAP.md)） |
| 状态 | 进行中 |
| 开始日期 | 2026-11-12 |

## 1. 目标与退出标准

目标：AI 提出的修改先以 diff 形式给开发者审查，应用后可以用编辑器原生 Undo 撤销。退出标准（摘自 ROADMAP）：

- [ ] “修复这个报错”经建议模式完成：先看到 diff，应用后报错消失（S-02）。
- [ ] 应用后一次 Ctrl+Z 完整撤销；新建文件可按账本撤销。
- [ ] 模型给出无效参数时被拒绝，项目无变化。
- [ ] 场景保存后重新打开，owner 与引用完整。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| 修改工具范围 | **核心集**：`script.edit`、`script.create`、`node.add`、`node.set_property`、`node.reparent`、`signal.connect`、`script.attach`、`scene.create`、`resource.assign`。`input.configure`、`project_setting.set` 修改 `project.godot`（CP-IMPACT），留到 M3 / M4 有策略引擎后再做 |
| 审查粒度 | **整组应用，逐项可看**：模型一次回答提出的修改组成一个“修改组”；逐项展示 diff，开发者可以去掉其中几项；“应用”后场景修改合成一条 `AI:` Undo 记录（一次 Ctrl+Z 撤销），脚本修改进入脚本编辑器的撤销栈，新建文件记入文件操作账本 |
| 审查界面 | **Dock 卡片 + 底部面板**：Dock 显示修改摘要与“应用 / 拒绝 / 我自己改”；完整 diff 在编辑器底部面板中查看（代码 diff 需要宽度） |
| 编辑器侧实现 | **继续 GDScript**（[ADR-0005](../adr/ADR-0005-editor-execution-stays-in-gdscript-m2.md)）：编辑器 API 调用留在 GDScript；提案 diff 在 Runtime 用 Python 计算；Rust 继续只做索引。M4 按性能数据再评估 |

## 3. 设计要点

**建议模式的流程**

```text
开发者提问（建议模式）
 → 模型调用修改工具：Runtime 校验参数，但不执行，记为“提案项”，并在 Runtime 侧生成提案 diff
   （脚本：读取编辑器当前缓冲区，计算统一 diff；场景：节点 / 属性 / 信号的结构化 diff）
 → 本轮回答结束：Runtime 发出 step.proposed（修改组），会话进入 WAITING_FOR_DEVELOPER
 → Dock 显示修改组卡片；底部面板显示完整 diff
 → 开发者：应用（可去掉部分项）/ 拒绝 / 我自己改
 → 应用：Runtime 通过 tool.invoke 执行各项；场景修改属于同一个 Undo 组，最后一项提交为一条 AI: 动作
 → 编辑器返回实际 diff；与提案不一致时在 UI 中标出
 → 验证：对改过的脚本取 LSP 诊断（A2-3），报告报错是否消失
 → 撤销：场景部分走编辑器 Undo；新建文件按账本删除（仅当内容仍等于 AI 写入时的 Hash，否则询问）
```

**Ctrl+Z 的边界（需要在 UI 与文档中说清楚）**：Godot 的场景修改与脚本文本修改是两套撤销历史。场景修改在场景编辑器中 Ctrl+Z 撤销；脚本修改在脚本编辑器中 Ctrl+Z 撤销。一个同时改场景和脚本的修改组，需要在两处各撤销一次；Dock 的“撤销这组修改”按钮会两处一起撤销。

**防止覆盖开发者的修改**：每个脚本修改带 `expected_hash`（提案时缓冲区的 Hash）；应用时内容已变则拒绝并重新提案。场景修改带 `base_epoch`。

## 4. 工作计划（按执行顺序）

| 顺序 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | I2-1、I2-2、I2-3 | 协议：核心集修改工具的 Schema；`step.proposed` / `step.apply` / `step.reject` / `step.takeover` / `step.undo` 与步骤事件；Undo 组；diff 载荷格式；`file_ops`；`blob.get` | 已完成（见 5.1） |
| 2 | A2-1、G2-1（部分） | ToolGateway：按注册表路由（编辑器 / Runtime）、幂等（`request_id` → 结果）、按模式过滤；`debug.*` 工具只在测试构建中可用 | 已完成（见 5.2） |
| 3 | G2-1、G2-2、G2-3 | 编辑器：ToolExecutor 主线程队列、每帧预算、背压；Undo 组；ScriptBufferBridge（已打开脚本改缓冲区）；FileOps（新建文件、写未打开的文件，回报前后 Hash，等待文件系统识别）；其余核心集工具 | 未开始 |
| 4 | A2-2 | 建议模式：提案项与提案 diff；修改组；应用 / 拒绝 / 我自己改 / 撤销；文件操作账本；提案与实际 diff 对比 | 未开始 |
| 5 | G2-4 | Dock 修改组卡片与底部 diff 面板 | 未开始 |
| 6 | A2-3、A2-4 | Runtime 侧 LSP 客户端（`lsp.diagnostics`，应用后验证）；上下文选择 v1（按能力档案裁剪上下文与工具） | 未开始 |
| 7 | P | 建议模式评测集（修复类任务，应用后以诊断判定）；云端与本地模型实测 | 未开始 |
| 8 | I | CI 更新；退出标准验收（S-02 实测、真实 Ctrl+Z、无效参数、保存重开） | 未开始 |

## 5. 记录

### 5.1 协议：修改工具、修改组、审查消息、大载荷（2026-11-12，协议 2.4.0）

**修改工具（I2-1）**：核心集 7 个新工具的参数与结果 Schema——`script.edit`、`script.create`、`scene.create`、`node.reparent`、`signal.connect`、`script.attach`、`resource.assign`；`node.add` / `node.set_property` 的结果增加可选的 `diff`。
- `script.edit` 用“旧文本 → 新文本”，旧文本必须在文件中恰好出现一次：模型数行号容易出错，旧文本既定位又自带校验。`expected_sha256` 由 Runtime 在生成提案时填写，模型不需要提供。
- 每个工具的结果必须带实际 diff，且 diff 的种类与工具对应（如 `signal.connect` 只能报告信号连接）。新建文件的结果必须带 `file_ops`（文件操作账本依赖它）——这两条都是写夹具时发现原 Schema 没有约束而补上的。
- 新工具在注册表中标为 `"available": false`：Schema 已定义，但编辑器在第 3 步实现之前，模型看不到它们，合同测试也不要求 GDScript 处理它们。

**修改组与审查（I2-2）**
- `edit.apply`（Runtime → 编辑器）：一次发送整组操作；编辑器**先校验全部、再执行全部**，任一不合法则什么也不做，并在错误的 `details` 中指出是哪一项。这取代了 PROTOCOL 中原先设想的逐条 `tool.invoke` + `undo_group`：逐条发送无法由编辑器单方面保证“全部或全不”。
- 结果中的 `undo` 记录撤销所需的一切：每个场景一条 `AI:` 动作、每个脚本的应用后 Hash、新建文件的 `file_ops`。`edit.undo` 把它原样发回，编辑器只撤销仍保持应用后状态的部分。
- `step.proposed` / `step.state`（Runtime → 编辑器）：修改组的逐项摘要、提案 diff、实际 diff、是否与提案不一致，以及应用后涉及哪些撤销机制（在 UI 中说明 Ctrl+Z 的范围）。
- `step.apply`（可去掉部分项）/ `step.reject` / `step.takeover` / `step.undo`：控制面，必须来自 UI。`step.skip` 属于执行模式，留到 M3。
- 统一的 `DiffItem`：文本（统一 diff 与前后 Hash，超过 64KB 改为 `blob_ref`）、节点新增、节点移动、属性（带类型的旧值 / 新值）、信号连接、挂载脚本、新建场景。

**大载荷（I2-3）**：`blob.get` 按内容 SHA-256 分块取回（每块最多 1MB，base64）。Runtime 侧 `blobs.py`：内存中、有总量上限、最久未用先淘汰——blob 只是可以重新计算的数据（diff）的视图，不是唯一副本。

**协议检查器**：`edit.apply` 中的每个操作按工具参数 Schema 校验，返回的每个结果按工具结果 Schema 校验，并检查结果与操作一一对应、顺序一致；带 `neg-` 标记的操作所在的组必须被拒绝（验证“全部或全不”）。

**测试**：夹具新增 39 例（每个新工具的合法 / 非法参数与结果、修改组、审查消息、diff、`blob.get`）；新增 `tests/runtime/test_protocol_m2.py` 10 项（注册表门控、控制面标记、blob 分块与淘汰、大 diff 走引用、`blob.get` 端到端、检查器识别 4 类错误的修改组）。全部 266 项通过；CI 非模型层 14 步全部通过（协议版本升到 2.4.0，真实编辑器连接正常）。

**尚未实现**：Runtime 处理 `step.*`（第 4 步）、编辑器执行 `edit.apply` / `edit.undo` 与新工具（第 3 步）。

### 5.2 ToolGateway：路由、幂等、安全重试（2026-11-12）

**ToolGateway（`agent/gateway.py`，A2-1）**：会话中所有工具调用的唯一入口，取代了 Agent 循环里分散的检查与路由。
1. **检查**：工具存在、已可用、当前模式允许、参数符合 Schema；不通过的直接回复模型，不会到达任何执行方。模型看不到的工具（`debug.*`）和尚未实现的工具（`"available": false`）对模型来说一律是“未知工具”。
2. **路由**：按注册表的 `executor`，Runtime 工具在本进程执行，编辑器工具走 `tool.invoke`。
3. **记录**：每次调用的 `request_id`、参数 Hash、状态（started / done / failed / unknown）与结果写入工程的 SQLite。`request_id` 由“会话 + 调用在历史中的位置 + 模型给的调用 id”派生：同一次调用永远是同一个 id，已完成的调用直接用记录作答。
4. **重试**：编辑器在调用中途断开时，等待重连（最多 30 秒）后用**同一个** `request_id` 重发。编辑器记住最近 64 个请求及其结果，重复的请求原样返回之前的结果，参数不同则拒绝。所以即使第一次已经执行、只是回复丢失，也不会执行两次。编辑器没有回来时记为“结果未知”，并告诉模型先重新读取。

**`debug.*` 只在测试运行中可用（G2-1 的 M1 遗留）**：编辑器只有在环境变量 `GODOTFORGE_TEST_TOOLS=1` 时执行 `debug.*`（打开 / 保存 / 关闭场景、触发撤销），否则返回 `UNSUPPORTED_OPERATION`；只有 M0 往返与 M0 评测脚本设置它。模型侧本来就看不到这些工具。

**验证**
- 真实编辑器（M0 往返新增 4 步）：用固定的 `request_id` 修改属性后重发——返回与第一次完全相同的结果，编辑器 epoch 没有再变化（没有执行第二次）；同一 id 换参数被拒绝。Dock 测试新增一项：不设测试变量时编辑器拒绝 `debug.*`。
- Runtime：Mock Editor 执行 `node.add` 后**丢失回复并断开**，网关等到重连后重发，结果是**收到两次请求、只执行一次**，节点只有一个，模型拿到真实结果；编辑器一直不回来时干净失败并提示重新读取；同一次调用由新的网关实例处理时直接用记录作答；模型调用 `debug.*` 或未实现的工具不会到达执行方。
- 全部 271 项通过；CI 非模型层 14 步通过；DeepSeek 执行评测 5/5（现在经过网关）。

**过程中修正的问题**
1. 最初只用模型给的调用 id 派生 `request_id`。有些 OpenAI 兼容服务每一轮都从 `call_0` 编号，第二次调用会被当成第一次的重复、直接拿到旧结果。改为加入调用在历史中的位置，并加了测试（已确认旧写法会让测试失败）。
2. M1 的测试“编辑器断开时工具调用干净失败”与新行为相反：现在编辑器回来时会重试成功。拆成两个测试：回来则重试成功，不回来则干净失败。

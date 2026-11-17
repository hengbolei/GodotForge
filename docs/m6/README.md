# M6 运行时感知

| 项目 | 内容 |
|---|---|
| 里程碑 | M6（[ROADMAP](../ROADMAP.md)） |
| 状态 | 进行中 |
| 开始日期 | 2026-11-17 |

## 1. 目标与退出标准

目标：边玩边调——AI 能看到运行中的游戏，并据此解释与调整手感。退出标准（摘自 ROADMAP）：

- [ ] Agent 读取运行中游戏的属性变化曲线，并据此解释一个手感问题。
- [ ] 运行时调参经开发者确认后才写回。
- [ ] 导出产物中不含探针（A-12）。

由 M5 转入：调试探针（P5-2）、编辑器内运行（`game.run` / `game.stop`）、A-09（S-05 在至少 2 个云端与 1 个本地模型上完成）。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| 探针如何进入游戏 | **插件启用期间注册为自动加载项**：开发者确认（CP-IMPACT）后，插件用 `add_autoload_singleton` 注册探针；探针只在编辑器调试会话中工作（`EngineDebugger.is_active()`），否则立即停用；插件禁用时移除；导出时由 `EditorExportPlugin` 排除（A-12）。开发者自己按 F5 运行的游戏也能被观察——“边玩边调”需要这一点。ADR 记录与“只在 GodotForge 发起的运行中临时注入”的比较 |
| AI 能否自己运行游戏 | **观察开发者的运行，也能在授权后自己运行**：AI 可以读取、采样开发者正在运行的游戏；`game.run` / `game.stop` 由 AI 发起时需要执行授权（CP-EXEC，每个会话首次询问，与验证是同一个授权） |
| 截图外发 | **按外发策略，`redact` 下不发**：`deny` 从不发送；`redact` 下图片无法脱敏，所以不发送（模型得到文字说明）；`confirm` / `allow` 下发给支持图片的模型。本地模型不受影响 |
| A-09 | **M6 最后一步**：届时开发者配置第二个云端模型的密钥（例如 Anthropic）并提供本地模型的路径，然后完成 S-05 |

## 3. 设计要点

**通道**（DESIGN 第 5 节、GODOT.md 4.1、PERIPHERALS P3）：游戏内的探针经 `EngineDebugger` 的消息通道与编辑器内的 DebuggerBridge（`EditorDebuggerPlugin`）通信，消息名统一前缀 `godotforge:`；Runtime 不直接连接游戏，所有运行时操作经编辑器转发（同一条 IPC、同样的控制面隔离）。大数据（截图、长采样）分块。

**探针能力**：`inspect`（节点树、节点属性）、`sample`（若干属性在一段时间内按固定频率采样，得到变化曲线）、`inject_input`（真实输入事件，经工程的 InputMap）、`pause` / `step`、`capture`（截图）、`set_temp`（临时修改运行中的属性，不写磁盘）。探针只读与临时修改运行时状态，从不写磁盘，代码最小、无第三方依赖。

**写回**：临时调参的结果要写回场景或脚本时，作为普通的修改组提出（diff、开发者审查、编辑器 Undo）——不存在探针直接写文件的路径。

**风险与策略**：读取与采样开发者的运行属于读取；AI 发起运行、注入输入、临时调参属于运行项目代码（`run_game`），受 CP-EXEC 约束；写回是普通的编辑操作。截图按外发策略处理。

**导出纯净（A-12）**：导出产物中不含探针脚本与其自动加载项；禁用插件、停止 Runtime 后工程用标准 Godot 正常运行。

## 4. 工作计划（按执行顺序）

| 顺序 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | I6-1 | 协议：编辑器 ↔ 游戏探针消息（`godotforge:` 前缀）、`game.run` / `game.stop`、`runtime.*` 工具、运行状态通知；探针注入方式 ADR | 已完成（见 5.1） |
| 2 | P6-1、P5-2 | 探针：调试会话检查、inspect / sample / inject_input / pause / step / capture / set_temp；注册与移除（CP-IMPACT）；导出排除 | 未开始 |
| 3 | G6-1 | DebuggerBridge（`EditorDebuggerPlugin`）：会话、消息路由、分块；编辑器内运行与停止 | 未开始 |
| 4 | A6-1 | Runtime 的 `runtime.*` 与 `game.*` 工具、策略与执行授权、截图与外发策略、支持图片的模型档案 | 未开始 |
| 5 | G6-2 | 运行时面板：属性采样曲线、截图、临时调参列表与写回确认（修改组） | 未开始 |
| 6 | — | 手感问题的完整流程与固定夹具：采样 → 解释 → 临时调参 → 开发者确认写回；评测 | 未开始 |
| 7 | — | A-12：导出产物不含探针、禁用插件后正常运行 | 未开始 |
| 8 | I | CI 更新；退出标准验收；A-09（S-05 在第二个云端模型与本地模型上完成，需开发者配置） | 未开始 |

**需要提前说明的两项**：第 7 步的导出检查需要 Godot 4.7.2 的导出模板（目前没有安装，体积较大，需要开发者同意后从官方来源获取）；第 8 步的 A-09 需要开发者配置第二个云端模型的密钥与本地模型的路径。

## 5. 记录

### 5.1 协议：运行中的游戏、探针消息、ADR-0006（2026-11-17，协议 2.10.0）

说明见 [PROTOCOL.md](../design/PROTOCOL.md) 4、5.8；权威定义在 `schemas/v2/`；探针注入方式见 [ADR-0006](../adr/ADR-0006-probe-autoload.md)。

**新增工具**（都由编辑器执行，经探针到达游戏；注册为 `available: false`，实现之前不提供给模型）：
- 读取（`read_project`，问答 / 建议 / 执行模式）：`runtime.inspect`（一个节点的属性与子节点）、`runtime.sample`（开发者游玩时按 5~120 Hz 采样最多 8 个属性、最长 20 秒，得到变化曲线与最小 / 最大 / 平均 / 首末值）、`runtime.capture`（截图；只有外发策略允许时才发给模型，否则 `delivered: text_only`）。
- 作用于游戏（`run_game`，只在执行模式，CP-EXEC）：`game.run` / `game.stop`（只能停止 AI 启动的运行）、`runtime.inject_input`（`wait` / `press` 步骤，可同时采样）、`runtime.set_temp`（只在这次运行中有效、不写磁盘的标量修改；工具说明告诉模型写回要用 `node.set_property` / `script.edit` 提出修改）、`runtime.revert_temp`。

**新增定义**（`common.json`）：`RunId`、`GameTarget`（节点路径 + 属性 + 可选分量）、`SampleSeries`、`GameInputStep`。**新增通知** `game.state`（编辑器 → Runtime）：运行开始 / 停止 / 崩溃，包括开发者自己的运行；带运行 ID、由谁启动（`developer` / `ai`）、探针状态（`connected` / `absent` / `disabled`）、仍在生效的临时修改数。

**探针消息**（`schemas/v2/probe.json`）：经 `EngineDebugger`，消息名 `godotforge:<名字>`，每条带一个字典。编辑器 → 游戏：`inspect`、`sample`、`inject_input`、`capture`、`set_temp`、`revert_temp`、`pause`、`step`（请求都带 `id`）；游戏 → 编辑器：`hello`、`reply`（同一个 `id`）、`chunk`（截图等大数据，先于 `reply`）。

**策略**：读取运行中的游戏与读取工程同属 `read_project`（`read_project = never` 时拒绝）；作用于游戏的工具属于 `run_game`，与验证共用每个会话一次的执行授权，`run_game = never` 时拒绝，问答与建议模式没有权限。**顺带修正**：路径策略此前没有检查 `scene` 参数——`validate.run`（M5）已经有这个参数；现在 `scene` 和其他路径参数一样检查（例如 `res://.git/…` 被拒绝）。策略组合表增加 8 行（29 个工具 × 3 模式 × 3 级别 × 3 种计划 × 2 = 1566 种组合）。

**测试**：夹具新增 32 例（共 257 例），包括无效例：注入步骤夹带代码、临时调参新建资源、采样频率或数量超限、工程外的场景、未知的启动者与探针状态、探针回复缺少 `ok`。新增 `tests/runtime/test_protocol_m6.py` 7 项：版本一致；新工具已注册但实现前不提供给模型，读取与作用的风险类和模式；`game.state` 的方向；读取在三种模式中允许、作用要 CP-EXEC 且只在执行模式；`scene` 参数经过路径策略；参数中不能夹带代码或新建资源；探针消息定义齐全。

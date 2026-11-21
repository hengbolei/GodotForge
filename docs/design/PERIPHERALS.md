# GodotForge 外围组件设计

| 项目 | 内容 |
|---|---|
| 文档版本 | v0.2.0 |
| 编制日期 | 2026-11-11；最近修订 2026-11-18 |
| 状态 | P1–P4 已实现到 M6（各节“实现”段落）；P5–P7 仍是目标设计 |
| 上级文档 | [DESIGN.md](../DESIGN.md) |
| 相关文档 | [PROTOCOL.md](PROTOCOL.md) · [GODOT.md](GODOT.md) · [FRONTEND.md](FRONTEND.md) · [AGENT.md](AGENT.md) · [ROADMAP.md](../ROADMAP.md)（P 轨道） |

外围组件不属于 Godot 侧（编辑器进程）或 Agent 侧（Runtime 进程）的核心，但两侧依赖它们才能完成完整功能。

| 编号 | 组件 | 运行位置 | 服务对象 | 首次需要 |
|---|---|---|---|---|
| P1 | 模型服务 | 云端 / 本机推理进程 | Agent 侧 Provider 层 | M0 |
| P2 | 开发与评测基础设施 | CI / 开发机 | 两侧 | M1 |
| P3 | 调试探针（游戏侧） | 运行中的游戏 | Godot 侧 DebuggerBridge | M6（M5 的验证改为无头进程，不需要探针） |
| P4 | 测试驱动器（原设计还有候选区工具脚本，未采用） | 验证副本中的无头 Godot | Agent 侧验证 | M5 |
| P5 | 安装器与启动器 | 开发者机器 | 最终用户 | M8 |
| P6 | MCP Server 与外部 Agent 接入 | Runtime 内的独立入口 | 外部 Agent | M9 |
| P7 | 外部 Agent 框架适配 | Runtime 插件 | 可选 | 按需 |

## P1 模型服务

### 职责

为 Provider 层提供可用的模型端点。本项目**不托管**模型服务，只规定接入条件与本地部署建议。

### 云端

| 项 | 要求 |
|---|---|
| 账户与 Key | 由开发者自行申请；Key 存入系统凭据库 |
| 端点 | 官方端点或开发者指定的兼容端点；不允许指向来源不明的代理 |
| 限流 | Provider 记录限流响应，按退避重试 |
| 数据政策 | 设置页展示该 Provider 的数据使用说明链接，供开发者决定外发策略 |

### 本地

- 推荐通过 llama.cpp server 或 Ollama 提供 OpenAI 兼容端点，由 OpenAICompatProvider 接入。
- 本地服务由开发者自行启动；GodotForge 不自动下载模型权重，不重装已有环境。
- 每个本地模型维护一份 **manifest**（`models/manifests/<name>.json`）：

```json
{
  "name": "qwen-4b-q4km",
  "file": "<本机路径，不提交>",
  "sha256": "<待确认>",
  "source": "<下载来源 URL>",
  "license": "<许可名称与链接>",
  "chat_template": "<模板名或文件>",
  "quantization": "Q4_K_M",
  "recommended_context": 32768,
  "verified_at": null
}
```

**实现（M1）**：本机 llama-server + Qwen3.5-4B（Q4_K_M）经 OpenAI 兼容端点接入；测试脚本按需启动，只监听 127.0.0.1，测完关闭；模型路径只经进程环境变量传入，不写进仓库。manifest：`models/manifests/qwen3.5-4b-q4km.json`。

### 能力探测脚本

一个独立脚本（`models/probe/`），对任意 Provider 运行一组固定测试：工具调用稳定性、JSON 遵循率、实际可用上下文、流式与取消、并发、延迟。输出写入能力档案（DESIGN 第 7.4 节）。

**实现**：没有单独建立 `models/probe/`。能力档案（`runtime/godotforge_runtime/providers/profiles.py`）由厂商声明、实测与开发者覆盖三层合成；实测数据来自评测任务集（P2）与各里程碑的实测记录。

## P2 开发与评测基础设施

| 组成 | 内容 |
|---|---|
| 仓库与 CI | Monorepo；CI 分三层：无模型测试（合同 / 策略 / 事务）每次提交；锁定 Godot 版本的编辑器集成测试每次提交；模型评测按里程碑或手动触发 |
| `toolchain.lock.json` | Godot 版本与 Hash、GDExtension 绑定版本、Runtime 依赖锁、模型 manifest 列表 |
| Fake Provider | 按脚本回放文本与工具调用，用于确定性测试 |
| Mock Runtime / Mock Editor | PROTOCOL 第 10 节；由 I 轨道交付，归入本基础设施维护 |
| 评测任务集 | `benchmarks/tasks/`：每个任务包含起始工程夹具、开发者输入脚本（含对 `ask_developer` 的模拟回答）、期望的询问点标注、验收检查 |
| 评估器 | `benchmarks/evaluator/`：运行任务、收集指标（成功率、漏问率 / 多问率、撤销率、用时、费用），生成报告 |

评测任务中的“模拟开发者”按预设规则回答问题，并记录 agent 是否在标注的关键点询问，用于计算漏问率与多问率。

**实现（截至 M6）**：
- **CI**：尚无远程仓库，本地脚本 `scripts/ci.ps1` 作为 CI（接入托管 CI 时复用）：fast 层（Python 单元与合同测试、Rust 单元测试、GDScript 静态检查、密钥扫描）、editor 层（锁定版本的真实编辑器中的各里程碑套件、合同录制）、`-Models`（真实模型评测与编辑器内实测，需要 Key，会产生少量费用）。
- **评测任务集**：`benchmarks/tasks/` 中有 `ask_v1`、`suggest_v1`、`execute_v2`（脚本化开发者）、`m5_validation`（S-06 / A-08，无模型）；报告在 `benchmarks/reports/`。
- **Fake Provider** 与 **Mock Editor**：`runtime/godotforge_runtime/providers/fake.py`、`tests/support/mock_editor.py`；Fake Provider 也用于真实编辑器中的完整流程（例如 M6 手感问题）。

## P3 调试探针（游戏侧）

### 职责

在从编辑器调试运行的游戏中，与 Godot 侧 DebuggerBridge 收发消息，实现运行时感知与操作（编辑器侧见 GODOT.md 第 4.1 节 DebuggerBridge）。

### 注入方式（M0 / M6 验证）

1. 插件启用时，经开发者确认（CP-IMPACT）后，通过 `EditorPlugin.add_autoload_singleton` 注册探针自动加载项；插件禁用时移除。
2. 探针脚本在启动时检查是否处于编辑器调试会话（如 `EngineDebugger.is_active()`）；否则立即停用，不做任何事。
3. 通过 `EditorExportPlugin` 在导出时排除探针脚本及其自动加载项，保证导出产物不含探针（A-12）。

备选方案（如自动加载项被认为侵入性过强）：只在 GodotForge 发起的运行中，通过启动参数传入探针脚本。M6 前比较两者并写 ADR。

**决定与实现（M6，[ADR-0006](../adr/ADR-0006-probe-autoload.md)）**：采用第 1 种（开发者自己按 F5 的运行也要能观察）。第 3 条的做法改了：Godot 自带的导出步骤先处理脚本（编译为 `.gdc`）与 GDExtension，`EditorExportPlugin` 看不到它们，跳过文件不起作用；改为插件启动时在每个导出预设的排除过滤器中加入 `addons/godotforge/*`，导出插件只在导出期间拿掉探针自动加载项，并在预设缺少排除项时报错。`tests/runtime/test_export.py` 验证导出包中没有任何 GodotForge 文件、扩展与自动加载项，导出的游戏与禁用插件后的工程都正常运行（A-12）。探针脚本：`editor/addons/godotforge/probe/godotforge_probe.gd`，不依赖插件的其他文件。

### 消息

- 使用 `EngineDebugger` 的消息捕获机制，消息名统一前缀 `godotforge:`。
- 编辑器 → 游戏：`inspect`（节点路径、属性列表）、`sample`（属性、频率、时长）、`inject_input`（输入事件序列）、`pause` / `step`、`capture`（截图）、`set_temp`（临时调参）。
- 游戏 → 编辑器：`snapshot`、`samples`、`error`、`assert_result`、`frame`。
- 大数据（截图、长采样）分块发送。

**实现（M6，`schemas/v2/probe.json`）**：请求-应答形式。编辑器 → 游戏：`inspect`、`sample`、`inject_input`、`capture`、`set_temp`、`revert_temp`、`pause`、`step`，每个带 `id`；游戏 → 编辑器只有 `hello`（探针在调试会话中启动）、`reply`（`{id, ok, result | error}`）与 `chunk`（大数据先分块发送）。断言结果不经探针：L4 测试在验证副本中由测试驱动器运行（P4）。同一时间只处理一个任务；无头运行时截图立即失败。

### 约束

- 探针只读取和临时修改运行时状态，不写磁盘。
- 临时调参写回场景或脚本必须经开发者确认，并走 Godot 侧的正常修改路径。
- 探针代码保持最小，不引入任何第三方依赖。

## P4 Godot 工具脚本与测试驱动器

### 工具脚本（`tools/godot_executor/`）

**未采用（M4）**：实验表明无头 Godot 加载场景就会运行工程脚本，用它在候选区执行场景操作等于未经授权运行项目代码；候选区的场景操作改在编辑器进程中执行（GODOT.md 2.1 的 `batch.gd`）。以下为原设计，保留备查：

- 供轨道 B（候选工作区）使用：Runtime 启动 headless Godot，执行该脚本，对候选区工程应用操作列表。
- 只接受版本化的操作列表（JSON）与受控输入文件；**不执行模型提供的任意 GDScript**。
- 使用 `PackedScene`、`ResourceSaver` 等原生接口构建场景；设置 `owner`；保存后重新加载校验。
- 遇到继承场景、外部实例覆盖等首版不支持的结构时返回 `UNSUPPORTED_OPERATION`。

### 测试驱动器（`tools/test_runner/`）

- `runner.gd`：项目级测试入口，加载目标场景与依赖，执行测试计划，写出断言报告与完成标记。
- 固定物理帧率、随机种子与起始状态。
- 通过 `Input.parse_input_event` 注入真实按键事件，验证实际 InputMap。
- 只在验证副本或调试运行中注入，不复制到源工程，不进入导出产物。
- 受保护：模型不能修改 runner 与已确认的测试；测试计划文件的 Hash 纳入候选 Hash 与验证报告。

**实现（M5）**：`tools/test_runner/runner.gd` 只复制进验证副本的 `res://godotforge_tests/`（对模型只读），不进入源工程与导出产物。两种模式：
- `--plan`：运行声明式测试计划（`TestPlan`，PROTOCOL 5.7）。按物理帧计时，与机器快慢无关；按键是带 keycode、physical_keycode 与 key_label 的 `InputEventKey`；每个测试前后释放全部动作；测试中出现的引擎错误带真实文件与行号，使该测试为错误；没运行到的断言报告为 `blocked`。数值断言失败时附上该值在测试过程中的范围与出现的帧（M6：区分“断言太晚”与“功能没生效”）。
- `--check`：L2 中逐个加载列出的脚本、场景与资源，记录各自的引擎错误，不实例化。

报告先写临时文件、最后改名，带 `complete: true` 与测试计划 Hash，之后打印完成标记；缺任何一项都视为没有完成（R-10）。测试：`tests/runtime/test_runner_gd.py`（真实 Godot）。

## P5 安装器与启动器

| 项 | 设计 |
|---|---|
| 分发内容 | `addons/godotforge/`（GDScript + GDExtension 二进制）；Runtime（打包为独立可执行文件或嵌入式运行时） |
| 安装方式 | 复制插件到项目 `addons/`（或 Godot 资源库方式）；Runtime 安装到用户目录，多个项目共用 |
| 首次运行向导 | 选择 Provider 并录入 Key（存入凭据库）；或配置本地端点；设置默认外发策略与自主度；可选运行能力探测 |
| 更新 | Runtime 与插件分别带版本；握手时检查协议兼容，不兼容时提示更新 |
| 卸载 | 删除插件后项目中只剩开发者选择保留的 `godotforge.toml` 与 `GODOTFORGE.md`；用户数据目录可选清理 |
| 不做 | 不自动下载模型权重；不修改系统设置；不安装全局服务 |

## P6 MCP Server 与外部 Agent 接入

- Runtime 内的独立入口（默认关闭，开发者在设置中开启）。
- 传输：stdio（供本机 agent 以子进程方式启动）或本机 HTTP；本机 HTTP 需要 token。
- 工具映射：把 ToolGateway 注册表中允许的工具暴露为 MCP 工具；只读工具与编辑工具分别可开关。
- **控制面不映射**：批准、提交、恢复、策略修改、授权都不可通过 MCP 调用。
- 所有调用经过同一个 PolicyEngine；ask 级操作同样在编辑器中弹出卡片，由开发者确认。
- 审计中标记调用来源为 `mcp:<client_name>`。

## P7 外部 Agent 框架适配（可选）

- DeepSeek Harness 等框架可以实现为 `AgentAdapter`，替代内置 AgentLoop 驱动工具调用。
- 框架自带的 shell、任意文件编辑、浏览器等能力 MUST 禁用。
- 工具调用必须经过 PolicyEngine 与 ToolGateway；适配器不持有任何控制面能力。
- 具体接入方式以锁定版本的框架 API 实测为准；非 MVP 必需，M8 后按需评估（DESIGN O-11）。

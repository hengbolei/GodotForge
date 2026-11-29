# GodotForge AI Engine 设计交付包

版本：DESIGN v0.5.1 · ROADMAP v0.2.15 · 日期：2026-11-21

GodotForge 是深度嵌入 Godot 编辑器的协作式 AI 开发助手：模型无关（云端 API 与本地模型均可），在开发过程中随时提供帮助，并在关键点询问开发者，而不是自作主张生成整个游戏。

系统分为 **Godot 侧**与 **Agent 侧**两大部分，通过**接口协议**连接，并由**外围组件**支撑；开发按对应的四条轨道（G / A / I / P）推进。

| 文档 | 内容 |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | 总体设计：定位、决策、架构、交互模型与自主度、系统分解、数据结构、一致性、双轨修改与恢复、验证、安全与隐私、验收、风险 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 技术路线：四轨道工作项、里程碑 M0–M12 的集成目标与退出标准、进度记录 |
| [docs/design/GODOT.md](docs/design/GODOT.md) | Godot 侧：GDScript 插件层与 GDExtension EditorHost |
| [docs/design/FRONTEND.md](docs/design/FRONTEND.md) | 前端：Dock、对话与卡片、对话历史、设置入口（现状与计划中的改动） |
| [docs/design/AGENT.md](docs/design/AGENT.md) | Agent 侧：Runtime、AgentLoop、PolicyEngine、Provider、事务、验证 |
| [docs/design/PROTOCOL.md](docs/design/PROTOCOL.md) | 接口协议：连接、消息、工具调用、事件流、控制面隔离、合同测试 |
| [docs/design/PERIPHERALS.md](docs/design/PERIPHERALS.md) | 外围组件：模型服务、基础设施、调试探针、工具脚本、安装器、MCP |

文档使用 UTF-8 编码；架构图使用 Mermaid，不支持 Mermaid 的编辑器中仍可读取图中的文字结构。

## 当前进度：M8 已完成，下一个是 M9

M0–M8 已完成（各里程碑的验收证据在 `docs/m0` ~ `docs/m8` 的 README 中，进度汇总见 [ROADMAP 第 6 节](docs/ROADMAP.md#6-里程碑记录)）：

- **问答、建议与执行**（M1–M3）：Dock 中提问、解释报错；建议模式提出修改组，开发者审查后应用、一次 Undo；执行模式先问设计问题、确认计划、逐步审查。
- **安全与一致性**（M4）：外发策略（`deny` / 脱敏 / 确认）、费用预算、候选区与跨场景事务、控制面隔离。
- **验证闭环**（M5）：在验证副本中做 L1~L4 验证（结构、导入、启动、声明式测试计划，真实按键），执行授权，失败后由开发者决定修复方向，审计报告。
- **运行时感知**（M6）：调试探针、编辑器内运行、运行时工具（读取节点、采样属性曲线、注入输入、截图、临时调参）、运行时面板与写回确认；导出产物不含 GodotForge。
- **全面编辑器触点**（M7）：场景树、文件系统、Inspector、代码编辑器的右键菜单（解释 / 修复 / 改这个…），报错入口，快捷键 Ctrl+Alt+Q / A；任务进入 Dock 的对话、照常审查与撤销；AI 写入的代码行有标记；禁用插件后编辑器恢复原样。
- **Alpha 发布**（M8）：
  - 发布 zip 附带嵌入式 Python 与 Runtime，复制插件目录即可使用。
  - 首次运行向导。
  - 协议 2.12 的兼容承诺与功能协商；2.13 过去的对话（🕘）；2.14 引擎 API 参考（`api.lookup` 与写入检查，提醒显示在修改组卡片上）。
  - Alpha 界面只提供执行模式，分三个权限档位：
    - 手动：每组修改先审查。
    - 计划（默认）：设计问题集中问一次、确认计划，之后计划内的修改直接生效。
    - 自动：只有高影响操作会问。
  - Dock 改为对话式面板：需要决定时，对话里出现一张小卡片，一次一个问题；输入框下方是档位与模型。
  - 试用文档在 `docs/alpha/`。

模型：云端 DeepSeek（实测）与 Anthropic（适配器离线测试），本地 llama.cpp。A-09（S-05 在第二个云端模型与本地模型上完成）不满足：本地 4B 模型完不成执行任务，第二个云端模型未测。开发者决定作为 Alpha 的已知限制接受（见 [docs/m8/README.md](docs/m8/README.md) 5.6）。M6 中发现的插件禁用时首次打开工程退出崩溃已修复（Godot 4.7.2 自身的竞争，见 [docs/m6/README.md](docs/m6/README.md) 5.7）。

| 目录 | 内容 |
|---|---|
| `editor/` | 开发用 Godot 项目，含 `addons/godotforge` 插件（Dock、上下文采集、工具执行、Runtime 启动） |
| `editor_host/` | GDExtension EditorHost（Rust / gdext）：工程索引扫描 |
| `runtime/` | Agent Runtime（Python）：会话、Agent 循环、Provider 层、外发策略、工程索引 |
| `engine/` | 锁定版本的 Godot 二进制（不入库，见 `toolchain.lock.json`） |
| `schemas/v2/` | 协议 Schema 与注册表（单一来源，当前 2.14.0） |
| `tools/test_runner/` | 验证用的测试驱动器（只存在于验证副本中） |
| `tests/` | 合同测试与录制流量、Runtime 测试、Mock Editor |
| `benchmarks/` | 评测任务集、fixture 工程、评估器与报告 |
| `models/manifests/` | 本地模型 manifest |
| `scripts/` | 本地 CI（`ci.ps1`）、编辑器集成测试、评测与构建脚本、发布构建（`build_release.ps1`） |
| `docs/alpha/` | 给试用者的文档：安装、试用指南、反馈模板、卸载（随发布 zip 分发） |

运行全部测试：`powershell -ExecutionPolicy Bypass -File scripts/ci.ps1`（加 `-Models` 运行真实模型评测与编辑器内实测，需要 Key 或本地模型，会产生少量费用）。不包含模型权重。

许可：GodotForge 采用 [MIT 许可](LICENSE)。发布包中第三方组件（Python、依赖库、godot-rust 等）的许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，由 `scripts/third_party.py` 从发布内容生成。

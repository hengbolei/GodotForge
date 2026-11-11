# GodotForge AI Engine 设计交付包

版本：DESIGN v0.3.0 · ROADMAP v0.2.1 · 日期：2026-11-12

GodotForge 是深度嵌入 Godot 编辑器的协作式 AI 开发助手：模型无关（云端 API 与本地模型均可），在开发过程中随时提供帮助，并在关键点询问开发者，而不是自作主张生成整个游戏。

系统分为 **Godot 侧**与 **Agent 侧**两大部分，通过**接口协议**连接，并由**外围组件**支撑；开发按对应的四条轨道（G / A / I / P）推进。

| 文档 | 内容 |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | 总体设计：定位、决策、架构、交互模型与自主度、系统分解、数据结构、一致性、双轨修改与恢复、验证、安全与隐私、验收、风险 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 技术路线：四轨道工作项、里程碑 M0–M12 的集成目标与退出标准、进度记录 |
| [docs/design/GODOT.md](docs/design/GODOT.md) | Godot 侧：GDScript 插件层与 GDExtension EditorHost |
| [docs/design/AGENT.md](docs/design/AGENT.md) | Agent 侧：Runtime、AgentLoop、PolicyEngine、Provider、事务、验证 |
| [docs/design/PROTOCOL.md](docs/design/PROTOCOL.md) | 接口协议：连接、消息、工具调用、事件流、控制面隔离、合同测试 |
| [docs/design/PERIPHERALS.md](docs/design/PERIPHERALS.md) | 外围组件：模型服务、基础设施、调试探针、工具脚本、安装器、MCP |

文档使用 UTF-8 编码；架构图使用 Mermaid，不支持 Mermaid 的编辑器中仍可读取图中的文字结构。

## 当前进度：M0 已完成，下一步 M1

已锁定 Godot 4.7.2，并确定 EditorHost 用 Rust（gdext）、Runtime 用 Python、通信用 loopback WebSocket（[docs/adr/](docs/adr/)）。编辑器与 Runtime 往返、DeepSeek 驱动编辑器（15/15）、编辑器 API 行为验证、协议 Schema 与合同测试（68/68）均已完成。结论汇总在 [DESIGN 第 2.3 节](docs/DESIGN.md#23-m0-实测结论)，复现步骤与数据见 [docs/m0/README.md](docs/m0/README.md)。

| 目录 | 内容 |
|---|---|
| `editor/` | 开发用 Godot 项目，含 `addons/godotforge` 插件（M0 原型） |
| `editor_host/` | GDExtension EditorHost（Rust / gdext） |
| `runtime/` | Agent Runtime（Python） |
| `engine/` | 锁定版本的 Godot 二进制（不入库，见 `toolchain.lock.json`） |
| `schemas/v2/` | 协议 Schema 与注册表（单一来源） |
| `tests/contract/` | 合同测试与录制流量 |
| `scripts/` | M0 往返、评测、行为测试、EditorHost 构建脚本 |

M0 代码是验证用的原型，不包含 M3 的策略引擎、计划确认与 `ask_developer`；未包含模型权重。

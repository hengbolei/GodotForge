# GodotForge AI Engine 设计交付包

版本：DESIGN v0.3.0 · ROADMAP v0.2.2 · 日期：2026-11-12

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

## 当前进度：M1 已完成，下一步 M2

M1“行走骨架：只读问答”已端到端跑通：在 Godot 编辑器的 Dock 中选中一条报错并问“为什么”，Agent 读取代码、报错与工程索引，引用正确的文件与行号作答；可在云端模型（DeepSeek；Anthropic 适配器已离线测试）与本地模型（llama.cpp + Qwen3.5-4B）之间切换；首次向云端发送工程内容前需要开发者确认。评测集 v1：DeepSeek 12/12，本地 4B 模型 14/24。验收证据见 [docs/m1/README.md](docs/m1/README.md)；M1 遗留项（LSP 客户端、上下文选择 v1、`blob.get`、`debug.*` 限制）已转入 M2，M0 结论见 [DESIGN 第 2.3 节](docs/DESIGN.md#23-m0-实测结论)。

| 目录 | 内容 |
|---|---|
| `editor/` | 开发用 Godot 项目，含 `addons/godotforge` 插件（Dock、上下文采集、工具执行、Runtime 启动） |
| `editor_host/` | GDExtension EditorHost（Rust / gdext）：工程索引扫描 |
| `runtime/` | Agent Runtime（Python）：会话、Agent 循环、Provider 层、外发策略、工程索引 |
| `engine/` | 锁定版本的 Godot 二进制（不入库，见 `toolchain.lock.json`） |
| `schemas/v2/` | 协议 Schema 与注册表（单一来源，当前 2.3.0） |
| `tests/` | 合同测试与录制流量、Runtime 测试、Mock Editor |
| `benchmarks/` | 评测任务集、fixture 工程、评估器与报告 |
| `models/manifests/` | 本地模型 manifest |
| `scripts/` | 本地 CI（`ci.ps1`）、编辑器集成测试、评测与构建脚本 |

运行全部测试：`powershell -ExecutionPolicy Bypass -File scripts/ci.ps1`（加 `-Models` 运行真实模型评测，需要 Key 或本地模型）。尚未包含 M2 的建议模式、M3 的策略引擎与 `ask_developer`；不包含模型权重。

# GodotForge

GodotForge 是嵌在 Godot 编辑器里的 AI 开发助手。它回答关于工程的问题，提出修改让你审查，或者按你确认的计划一步一步实现功能。它在关键的地方先问你，不会自作主张生成整个游戏；每一处修改都先给你看，都可以撤销。

- **模型无关**：云端 API（DeepSeek、Anthropic）或本机运行的本地模型（llama.cpp 等 OpenAI 兼容服务）。
- **三个权限档位**：手动（每组修改先审查）、计划（默认：设计问题集中问一次，确认计划后计划内的修改直接生效）、自动（只有高影响操作会问）。
- **嵌入编辑器**：Dock 面板里对话；场景树、文件系统、Inspector、代码编辑器的右键菜单（解释 / 修复 / 改这个…）；报错一键修复。
- **可验证、可撤销**：修改经编辑器的撤销系统应用；在工程副本里做 L1~L4 验证（结构、加载、启动、功能测试）；跨场景的批量修改一次写入、失败则恢复原样。
- **隐私**：外发前可以确认或脱敏，也可以禁止向云端发送本工程内容；API Key 存在 Windows 凭据管理器，不进工程。
- **开放接口**：MCP Server，Claude Code、Cursor 等外部 agent 可以经 GodotForge 读取工程、提出修改（同样由你审查）。

## 状态

**0.2.0-beta（预发布）**。

| | |
|---|---|
| 系统 | Windows 10 / 11（64 位）。Linux / macOS 的代码已跨平台，但还没有在真机上验证，没有发布包 |
| Godot | 4.7.2 稳定版（标准版，不是 .NET 版） |
| 实测的模型 | DeepSeek（`deepseek-chat`）；本地 Qwen3.5-4B（问答与建议可用，执行任务太难）。Anthropic 适配器只做过离线测试 |
| 协议 | 2.17.0 已冻结，之后的版本只做兼容的增加 |

开发进度：里程碑 M0–M9 已完成，M10（Beta / 1.0）进行中。详见 [docs/ROADMAP.md](docs/ROADMAP.md) 与 [docs/m10/README.md](docs/m10/README.md)。

## 安装（使用者）

1. 从 [Releases](../../releases) 下载 `godotforge-<版本>.zip` 并解压。不需要安装 Python：发布包自带运行环境。
2. 先关闭要装入的工程，然后把工程文件夹（`project.godot` 所在的文件夹）拖到 `install.cmd` 上。
3. 用 Godot 4.7.2 打开工程，右上方出现 GodotForge 面板；点“打开设置”选择模型服务、保存 API Key。

完整步骤与常见问题见 [docs/alpha/INSTALL.md](docs/alpha/INSTALL.md)。试用指南见 [TESTING.md](docs/alpha/TESTING.md)（附带一个示例工程），卸载见 [UNINSTALL.md](docs/alpha/UNINSTALL.md)，反馈模板见 [FEEDBACK.md](docs/alpha/FEEDBACK.md)。

## 从源码开发

需要：

| 工具 | 版本 | 用途 |
|---|---|---|
| Godot | 4.7.2 稳定版，放在 `engine/bin/`（文件名与校验和见 [toolchain.lock.json](toolchain.lock.json)；Linux / macOS 可以用 `python scripts/fetch_godot.py` 下载） | 开发工程与编辑器集成测试 |
| Python | 3.12 | Runtime |
| Rust | stable，Windows 上为 `x86_64-pc-windows-gnu` | GDExtension EditorHost |

```powershell
# 1. Runtime 的虚拟环境
python -m venv runtime\.venv
runtime\.venv\Scripts\python.exe -m pip install -r runtime\requirements-dev.txt

# 2. 构建 EditorHost 并复制到开发工程
powershell -ExecutionPolicy Bypass -File scripts\build_editor_host.ps1

# 3. 用 Godot 打开开发工程 editor/（插件已启用，会自己启动 Runtime）
engine\bin\Godot_v4.7.2-stable_win64.exe --editor --path editor
```

测试与发布：

- `scripts\ci.ps1 -Core`：本地 CI，不用模型（Rust 与 Python 单元测试、合同测试、无界面编辑器里的集成测试），约 5 分钟。
- `scripts\ci.ps1 -Models`：另外跑真实模型的评测与编辑器内实测，需要 API Key 或本地模型，会产生少量费用。
- `scripts\build_release.ps1`：构建发布包 `dist\godotforge-<版本>.zip`（带嵌入式 Python），并在一个全新的示例工程里检查安装、启动与卸载。需要 `dist\cache\` 里的 Python 嵌入包与 Godot 文档包，见 [docs/m8/README.md](docs/m8/README.md) 5.3。

## 结构

系统分为 Godot 侧（GDScript 插件 + Rust GDExtension）与 Agent 侧（Python Runtime），两者通过本机回环地址上的 WebSocket 与 JSON-RPC 协议连接。

| 目录 | 内容 |
|---|---|
| `editor/` | 开发用 Godot 工程，含插件 `addons/godotforge`（Dock、卡片、上下文采集、工具执行、Runtime 启动） |
| `editor_host/` | GDExtension EditorHost（Rust / gdext）：工程索引与语义层 |
| `runtime/` | Agent Runtime（Python）：会话、Agent 循环、策略、Provider、事务、验证、MCP Server |
| `schemas/` | 协议 Schema 与注册表（`v2/` 当前，`frozen/` 已冻结的版本） |
| `tests/` | 合同测试与录制流量、Runtime 测试、Mock Editor |
| `benchmarks/` | 评测任务、fixture 工程、评估器与报告 |
| `tools/` | 验证用的测试驱动器、原型 |
| `scripts/` | 本地 CI、编辑器集成测试、评测、构建与发布脚本 |
| `models/manifests/` | 本地模型 manifest（不含权重） |
| `docs/` | 设计、路线图、各里程碑的验收记录、试用文档 |

## 文档

| 文档 | 内容 |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | 总体设计：定位、架构、交互模型与自主度、一致性、修改与恢复、验证、安全与隐私 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 路线图：四条轨道的工作项、里程碑与退出标准、进度记录 |
| [docs/design/GODOT.md](docs/design/GODOT.md) | Godot 侧：GDScript 插件层与 EditorHost |
| [docs/design/FRONTEND.md](docs/design/FRONTEND.md) | 前端：Dock、对话与卡片、设置、界面规范 |
| [docs/design/AGENT.md](docs/design/AGENT.md) | Agent 侧：Runtime、Agent 循环、策略、Provider、事务、验证 |
| [docs/design/PROTOCOL.md](docs/design/PROTOCOL.md) | 接口协议：连接、消息、工具调用、事件流、合同测试 |
| [docs/design/PERIPHERALS.md](docs/design/PERIPHERALS.md) | 外围组件：模型服务、调试探针、安装器、MCP |
| [docs/adr/](docs/adr/) | 架构决策记录 |

文档用中文写成，UTF-8 编码；架构图使用 Mermaid。

## 许可

GodotForge 采用 [MIT 许可](LICENSE)。发布包中的第三方组件（Python、依赖库、godot-rust 等）及其许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

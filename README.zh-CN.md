<div align="center">

# ⚒️ GodotForge

**🤖 嵌在 Godot 编辑器里的 AI 开发助手。**<br>
动手之前先问你，每一处修改都可以审查、可以撤销。<br>
<sub>💬 先问再动手 &nbsp;·&nbsp; 📋 和你一起定计划 &nbsp;·&nbsp; 🧪 自己验证 &nbsp;·&nbsp; ↩️ 随时撤销</sub>

[![Release](https://img.shields.io/github/v/release/hengbolei/GodotForge?include_prereleases&label=release)](https://github.com/hengbolei/GodotForge/releases)
[![Godot 4.7.2](https://img.shields.io/badge/Godot-4.7.2-478cbf?logo=godotengine&logoColor=white)](https://godotengine.org/download)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078d4)](#-系统要求)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[English](README.md) · 简体中文

<br>

<img src="docs/readme/zh/hero.png" width="900" alt="Godot 编辑器右侧的 GodotForge 面板，正在请开发者确认二段跳的计划">

</div>

### 🎬 一个任务，从头到尾

不是效果图：在示例工程里用 DeepSeek 真实运行一次。任务是 🦘 *“给玩家加一个二段跳：在空中可以再跳一次，落地后恢复”*，权限档位为“计划”。

<table>
<tr>
<td width="50%" valign="top"><b>1. 💬 先问清楚。</b>设计问题附带选项、推荐答案和各自的利弊。<br><br><img src="docs/readme/zh/1_ask.png" alt="问题卡片：二段跳的力度，附带几个选项"></td>
<td width="50%" valign="top"><b>2. 📋 由你确认计划。</b>包括步骤、要改的文件，以及用来检查结果的测试。<br><br><img src="docs/readme/zh/2_plan.png" alt="计划卡片：确认计划、要求调整、拒绝"></td>
</tr>
<tr>
<td width="50%" valign="top"><b>3. ✋ 计划之外的修改先等你决定。</b>这里它想加一块计划里没有的地面。<br><br><img src="docs/readme/zh/3_review.png" alt="标出“超出已确认的计划”的修改卡片：应用、拒绝、我自己改"></td>
<td width="50%" valign="top"><b>4. 🖍️ 它写的每一行都有标记。</b>标记在代码编辑器里，每组修改都可以撤销。<br><br><img src="docs/readme/zh/4_code.png" alt="代码编辑器里的 player.gd，AI 写的行在行号旁有标记"></td>
</tr>
</table>

> [!NOTE]
> 🚧 **0.3.0-beta，预发布版本。** 目前只支持 Windows。界面语言跟随编辑器（中文或英文）。

## ✨ 能做什么

问它关于工程的问题，让它修一个报错，或者描述一个功能，让它一步一步实现。它不会自作主张生成整个游戏：在关键的地方，它会停下来问你。把它当成一位谨慎的搭档，而不是自动驾驶。🧑‍💻🤝🤖

- 🎚️ **三个权限档位**
  - ✋ **手动**：每组修改都先给你审查，再应用。
  - 🗺️ **计划**（默认）：设计问题集中问一次，然后提出计划。你确认计划之后，计划内的修改直接生效。
  - 🚀 **自动**：只有高影响的操作（比如修改 `project.godot`、自动加载项）才会问你。
- 🧩 **嵌在编辑器里**：在 Dock 面板里对话。场景树、文件系统、Inspector、代码编辑器都有右键菜单（解释 / 修复 / 改这个…），引擎报错可以一键修复。
- ↩️ **可以审查、可以撤销**
  - 修改经编辑器自己的撤销系统应用。
  - AI 写的代码行在代码编辑器里有标记。
  - 跨多个场景的修改一次性写入，任何一步失败都恢复原样。
- 🧪 **在副本里验证**：在工程的副本里做四级检查：结构、加载、启动主场景、带真实按键的功能测试。检查失败时，由你决定怎么修。
- 🎮 **运行时感知**：通过调试探针，在游戏运行时读取节点、采样属性曲线、注入输入、截图。导出的游戏里不包含这些。
- 🧠 **任意模型**：云端 API（DeepSeek、Anthropic），或本机的 OpenAI 兼容服务（如 llama.cpp）。
- 🔒 **隐私**
  - 可以选择工程内容发往云端模型之前先确认、先脱敏，或者禁止发送。
  - API Key 存在 Windows 凭据管理器里，不会写进工程。
- 🔌 **MCP Server**：Claude Code、Cursor 等外部 agent 可以经 GodotForge 读取工程、提出修改，修改同样由你审查。

## 📋 系统要求

| | |
|---|---|
| 💻 系统 | Windows 10 或 11，64 位。代码已经跨平台，但 Linux / macOS 还没有验证 |
| 🎮 Godot | 4.7.2 稳定版，标准版（不是 .NET 版） |
| 🧠 模型 | 三选一：DeepSeek 的 API Key、Anthropic 的 API Key、本机的 OpenAI 兼容服务 |

🐍 不需要安装 Python：发布包自带运行环境。GodotForge 不改注册表、不写系统环境变量，也不需要管理员权限。

## 📦 安装

1. ⬇️ 从 [Releases](https://github.com/hengbolei/GodotForge/releases) 下载 `godotforge-<版本>.zip` 并解压。
2. 🖱️ 先在 Godot 里关闭这个工程，然后把工程文件夹（`project.godot` 所在的文件夹）拖到 `install.cmd` 上。
3. ⚙️ 用 Godot 4.7.2 打开工程，在右上方的 GodotForge 面板里点 **打开设置**，选择模型服务。然后告诉它你想做什么就行。🎉

完整步骤与常见问题见 [docs/alpha/INSTALL.md](docs/alpha/INSTALL.md)。压缩包里附带一个小示例工程，[TESTING.md](docs/alpha/TESTING.md) 带你在上面试一遍三个权限档位。要从工程里移除，把工程文件夹拖到 `remove.cmd` 上（见 [UNINSTALL.md](docs/alpha/UNINSTALL.md)）。

## 🚦 状态

| | |
|---|---|
| 版本 | 0.3.0-beta（预发布） |
| 实测的模型 | DeepSeek（`deepseek-chat`）达到评测门槛。本地 Qwen3.5-4B 可以做问答与建议，做不了多步任务。Anthropic 适配器只做过离线测试 |
| 协议 | 2.18.0。2.17.0 已冻结，之后每个版本都只做兼容的增加 |
| 里程碑 | M0–M9 已完成，M10（Beta 到 1.0）进行中。见 [ROADMAP](docs/ROADMAP.md) 与 [M10](docs/m10/README.md) |

## 🛠️ 从源码构建

<details>
<summary>工具、环境、测试与发布构建</summary>

### 工具

| 工具 | 版本 | 用途 |
|---|---|---|
| Godot | 4.7.2 稳定版，放在 `engine/bin/` | 开发工程与编辑器集成测试。文件名与校验和见 [`toolchain.lock.json`](toolchain.lock.json)；Linux / macOS 上可以用 `python scripts/fetch_godot.py` 下载 |
| Python | 3.12 | Runtime |
| Rust | stable；Windows 上为 `x86_64-pc-windows-gnu` | GDExtension EditorHost |

### 环境

```powershell
# 1. Runtime 的虚拟环境
python -m venv runtime\.venv
runtime\.venv\Scripts\python.exe -m pip install -r runtime\requirements-dev.txt

# 2. 构建 EditorHost 并复制到开发工程
powershell -ExecutionPolicy Bypass -File scripts\build_editor_host.ps1

# 3. 打开开发工程；插件已启用，会自己启动 Runtime
engine\bin\Godot_v4.7.2-stable_win64.exe --editor --path editor
```

### 测试与发布

| 命令 | 做什么 |
|---|---|
| `scripts\ci.ps1 -Core` | 本地 CI，不用模型：Rust 与 Python 单元测试、合同测试、无界面编辑器里的集成测试。约 5 分钟 |
| `scripts\ci.ps1 -Models` | 另外用真实模型跑评测与编辑器内实测。需要 API Key 或本地模型，会产生少量费用 |
| `scripts\build_release.ps1` | 构建带嵌入式 Python 的 `dist\godotforge-<版本>.zip`，然后在一个全新的示例工程里安装、启动、再移除。需要 `dist\cache\` 里的 Python 嵌入包与 Godot 文档包（见 [docs/m8](docs/m8/README.md) 5.3） |

</details>

## 🏗️ 架构

```mermaid
flowchart LR
    subgraph Godot["Godot 编辑器"]
        Plugin["GDScript 插件<br>Dock、卡片、编辑器触点、工具执行"]
        Host["EditorHost（Rust GDExtension）<br>工程索引、语义层"]
        Plugin --- Host
    end
    subgraph Agent["Runtime（Python）"]
        Loop["Agent 循环、策略、<br>事务、验证"]
        Providers["Provider<br>DeepSeek、Anthropic、本地"]
        MCP["MCP Server"]
        Loop --- Providers
        Loop --- MCP
    end
    Plugin <-->|"JSON-RPC over WebSocket<br>（只用本机回环地址）"| Loop
    Providers -->|HTTPS| Models[("模型服务")]
    Agents["外部 agent<br>（Claude Code、Cursor…）"] -->|MCP| MCP
```

| 目录 | 内容 |
|---|---|
| `editor/` | 开发用 Godot 工程，插件在 `addons/godotforge` |
| `editor_host/` | GDExtension EditorHost（Rust，godot-rust/gdext） |
| `runtime/` | Agent Runtime（Python） |
| `schemas/` | 协议 Schema 与注册表：`v2/` 是当前版本，`frozen/` 是已冻结的版本 |
| `tests/` | 合同测试与录制流量、Runtime 测试、Mock Editor |
| `benchmarks/` | 评测任务、fixture 工程、评估器与报告 |
| `scripts/` | 本地 CI、编辑器集成测试、评测、构建与发布 |
| `docs/` | 设计、路线图、各里程碑的验收记录、试用文档 |

## 📚 文档

| 文档 | 内容 |
|---|---|
| [DESIGN](docs/DESIGN.md) | 总体设计：架构、交互模型与自主度、一致性、修改与恢复、验证、安全与隐私 |
| [ROADMAP](docs/ROADMAP.md) | 工作项、里程碑与退出标准、进度记录 |
| [GODOT](docs/design/GODOT.md) · [FRONTEND](docs/design/FRONTEND.md) | Godot 侧：插件、EditorHost、Dock 与界面规范 |
| [AGENT](docs/design/AGENT.md) · [PROTOCOL](docs/design/PROTOCOL.md) | Runtime，以及编辑器与 Runtime 之间的协议 |
| [PERIPHERALS](docs/design/PERIPHERALS.md) | 模型服务、调试探针、安装器、MCP |
| [ADR](docs/adr/) | 架构决策记录 |

## 💬 反馈

欢迎在 [Issues](https://github.com/hengbolei/GodotForge/issues) 报告问题或提建议。[FEEDBACK.md](docs/alpha/FEEDBACK.md) 列出了报告里最有用的信息。

⭐ 如果 GodotForge 帮你省了时间，给仓库点个 Star，能让更多 Godot 开发者看到它。

## 📄 许可

GodotForge 采用 [MIT 许可](LICENSE)。发布包中的第三方组件（Python、依赖库、godot-rust 等）及其许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

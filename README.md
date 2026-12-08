<div align="center">

# ⚒️ GodotForge

**🤖 An AI development assistant that lives inside the Godot editor.**<br>
It asks before it acts, and every change it makes can be reviewed and undone.<br>
<sub>💬 asks first &nbsp;·&nbsp; 📋 plans with you &nbsp;·&nbsp; 🧪 tests its own work &nbsp;·&nbsp; ↩️ undo anything</sub>

[![Release](https://img.shields.io/github/v/release/hengbolei/GodotForge?include_prereleases&label=release)](https://github.com/hengbolei/GodotForge/releases)
[![Godot 4.7.2](https://img.shields.io/badge/Godot-4.7.2-478cbf?logo=godotengine&logoColor=white)](https://godotengine.org/download)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078d4)](#-requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

English · [简体中文](README.zh-CN.md)

<br>

<img src="docs/readme/en/hero.png" width="900" alt="The Godot editor with the GodotForge panel on the right, asking the developer to confirm a plan for a double jump">

</div>

### 🎬 One task, start to finish

No mock-ups: a real run on DeepSeek in the sample project. The task: 🦘 *"Add a double jump to the player: one more jump in the air, reset on landing"*, in the Plan level.

<table>
<tr>
<td width="50%" valign="top"><b>1. 💬 It asks first.</b> Design questions come with options, a recommended answer and their pros and cons.<br><br><img src="docs/readme/en/1_ask.png" alt="A question card: how strong the mid-air jump should be, with three options"></td>
<td width="50%" valign="top"><b>2. 📋 You confirm a plan.</b> The steps, the files they touch and the tests that will check the result.<br><br><img src="docs/readme/en/2_plan.png" alt="A plan card with Confirm the plan, Request changes and Deny"></td>
</tr>
<tr>
<td width="50%" valign="top"><b>3. ✋ Anything outside the plan waits for you.</b> Here it wants to add a floor the plan did not mention.<br><br><img src="docs/readme/en/3_review.png" alt="A change card flagged as outside the confirmed plan, with Apply, Deny and I'll do it"></td>
<td width="50%" valign="top"><b>4. 🖍️ Every line it wrote is marked.</b> In the code editor, and each change group can be undone.<br><br><img src="docs/readme/en/4_code.png" alt="player.gd in the script editor with the AI's lines marked in the gutter"></td>
</tr>
</table>

> [!NOTE]
> 🚧 **0.3.0-beta, a pre-release.** Windows only for now. The interface follows the editor language (English or Chinese); the design documents are in Chinese.

## ✨ What it does

Ask GodotForge about your project, have it fix an error, or describe a feature and let it build it step by step. It does not generate a whole game on its own: at the points that matter, it stops and asks you. Think of it as a careful co-developer, not an autopilot. 🧑‍💻🤝🤖

- 🎚️ **Three permission levels.**
  - ✋ **Manual**: you review every group of changes before it is applied.
  - 🗺️ **Plan** (default): it asks its design questions once and proposes a plan. Once you confirm the plan, changes within it are applied directly.
  - 🚀 **Auto**: it only asks before high-impact operations, such as editing `project.godot` or autoloads.
- 🧩 **Built into the editor.** You chat in a Dock panel. The scene tree, FileSystem, Inspector and code editor have right-click entries (*Explain / Fix / Change this…*), and engine errors can be fixed in one click.
- ↩️ **Reviewable and undoable.**
  - Changes go through the editor's own undo system.
  - Lines the AI wrote are marked in the code editor.
  - Edits across several scenes are written in one transaction, and everything is restored if any part fails.
- 🧪 **Validated in a copy.** It checks the project at four levels in a separate copy of it: structure, loading, starting the main scene, and functional tests with real key presses. When a check fails, you decide how to fix it.
- 🎮 **Runtime awareness.** A debug probe lets it read nodes, sample properties over time, inject input and take screenshots while the game runs. Exported games contain none of it.
- 🧠 **Any model.** Cloud APIs (DeepSeek, Anthropic) or a local OpenAI-compatible server such as llama.cpp.
- 🔒 **Privacy controls.**
  - Choose whether project content may be sent to a cloud model: confirm it first, redact it, or forbid it.
  - API keys are stored in Windows Credential Manager, never in the project.
- 🔌 **MCP server.** External agents such as Claude Code or Cursor can read the project through GodotForge and propose changes, which you review the same way.

## 📋 Requirements

| | |
|---|---|
| 💻 OS | Windows 10 or 11, 64-bit. The code is cross-platform, but Linux and macOS are not verified yet. |
| 🎮 Godot | 4.7.2 stable, the standard build (not .NET) |
| 🧠 Model | One of: a DeepSeek API key, an Anthropic API key, or a local OpenAI-compatible server |

🐍 No Python install is needed: the release bundles its own runtime. GodotForge does not touch the registry or system environment variables, and needs no administrator rights.

## 📦 Install

1. ⬇️ Download `godotforge-<version>.zip` from [Releases](https://github.com/hengbolei/GodotForge/releases) and unzip it.
2. 🖱️ Close the project in Godot. Then drag the project folder (the one with `project.godot`) onto `install.cmd`.
3. ⚙️ Open the project in Godot 4.7.2. In the GodotForge panel at the top right, click **Open settings** and choose a model service. That's it: say what you want to build. 🎉

The full guide, with troubleshooting, is [docs/alpha/INSTALL.en.md](docs/alpha/INSTALL.en.md). The zip includes a small sample project; [TESTING.en.md](docs/alpha/TESTING.en.md) walks through the three permission levels on it. To remove GodotForge from a project, drag the project folder onto `remove.cmd` ([UNINSTALL.en.md](docs/alpha/UNINSTALL.en.md)).

## 🚦 Status

| | |
|---|---|
| Version | 0.3.0-beta (pre-release) |
| Tested models | DeepSeek (`deepseek-chat`) meets the evaluation thresholds. A local Qwen3.5-4B handles questions and suggestions but not multi-step tasks. The Anthropic adapter is tested offline only. |
| Protocol | 2.18.0. Frozen at 2.17.0; every release since only adds compatible changes |
| Milestones | M0–M9 done; M10 (beta to 1.0) in progress. See [ROADMAP](docs/ROADMAP.md) and [M10](docs/m10/README.md). |

## 🛠️ Building from source

<details>
<summary>Tools, setup, tests and the release build</summary>

### Tools

| Tool | Version | Used for |
|---|---|---|
| Godot | 4.7.2 stable, placed in `engine/bin/` | The development project and the editor integration tests. File names and checksums are in [`toolchain.lock.json`](toolchain.lock.json); on Linux or macOS, `python scripts/fetch_godot.py` downloads it. |
| Python | 3.12 | The Runtime |
| Rust | stable; `x86_64-pc-windows-gnu` on Windows | The GDExtension EditorHost |

### Setup

```powershell
# 1. The Runtime's virtual environment
python -m venv runtime\.venv
runtime\.venv\Scripts\python.exe -m pip install -r runtime\requirements-dev.txt

# 2. Build EditorHost and copy it into the development project
powershell -ExecutionPolicy Bypass -File scripts\build_editor_host.ps1

# 3. Open the development project; the plugin is enabled and starts the Runtime itself
engine\bin\Godot_v4.7.2-stable_win64.exe --editor --path editor
```

### Tests and releases

| Command | What it does |
|---|---|
| `scripts\ci.ps1 -Core` | Local CI without a model: Rust and Python unit tests, contract tests, and integration tests in a headless editor. About 5 minutes. |
| `scripts\ci.ps1 -Models` | Also runs evaluations with real models and checks in a live editor. Needs an API key or a local model; costs a little. |
| `scripts\build_release.ps1` | Builds `dist\godotforge-<version>.zip` with an embedded Python. Then installs it into a fresh sample project, starts it and removes it again. Needs the Python embeddable package and the Godot docs pack in `dist\cache\` ([docs/m8](docs/m8/README.md) 5.3). |

</details>

## 🏗️ How it is built

```mermaid
flowchart LR
    subgraph Godot["Godot editor"]
        Plugin["GDScript plugin<br>Dock, cards, touchpoints, tool execution"]
        Host["EditorHost (Rust GDExtension)<br>project index, semantic layer"]
        Plugin --- Host
    end
    subgraph Agent["Runtime (Python)"]
        Loop["Agent loop, policy,<br>transactions, validation"]
        Providers["Providers<br>DeepSeek, Anthropic, local"]
        MCP["MCP server"]
        Loop --- Providers
        Loop --- MCP
    end
    Plugin <-->|"JSON-RPC over WebSocket<br>(loopback only)"| Loop
    Providers -->|HTTPS| Models[("Model services")]
    Agents["External agents<br>(Claude Code, Cursor…)"] -->|MCP| MCP
```

| Folder | Contents |
|---|---|
| `editor/` | The development Godot project, with the plugin in `addons/godotforge` |
| `editor_host/` | The GDExtension EditorHost (Rust, godot-rust/gdext) |
| `runtime/` | The Agent Runtime (Python) |
| `schemas/` | Protocol schemas and registry: `v2/` is current, `frozen/` holds frozen versions |
| `tests/` | Contract tests and recorded traffic, Runtime tests, a mock editor |
| `benchmarks/` | Evaluation tasks, fixture projects, evaluators and reports |
| `scripts/` | Local CI, editor integration tests, evaluations, build and release |
| `docs/` | Design, roadmap, per-milestone acceptance records, tester documents |

## 📚 Documentation

The design documents are written in Chinese.

| Document | Contents |
|---|---|
| [DESIGN](docs/DESIGN.md) | Overall design: architecture, interaction model and autonomy, consistency, changes and recovery, validation, security and privacy |
| [ROADMAP](docs/ROADMAP.md) | Work items, milestones and exit criteria, progress log |
| [GODOT](docs/design/GODOT.md) · [FRONTEND](docs/design/FRONTEND.md) | The Godot side: the plugin, EditorHost, the Dock and its design rules |
| [AGENT](docs/design/AGENT.md) · [PROTOCOL](docs/design/PROTOCOL.md) | The Runtime, and the protocol between editor and Runtime |
| [PERIPHERALS](docs/design/PERIPHERALS.md) | Model services, the debug probe, the installer, MCP |
| [ADR](docs/adr/) | Architecture decision records |

## 💬 Feedback

Bug reports and suggestions are welcome in [Issues](https://github.com/hengbolei/GodotForge/issues). [FEEDBACK.en.md](docs/alpha/FEEDBACK.en.md) lists what helps in a report.

⭐ If GodotForge saves you some time, a star on the repository helps other Godot developers find it.

## 📄 License

GodotForge is released under the [MIT License](LICENSE). Third-party components in the release (Python, libraries, godot-rust and others) and their licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

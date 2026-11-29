# M10 Beta / 1.0

| 项目 | 内容 |
|---|---|
| 里程碑 | M10（[ROADMAP](../ROADMAP.md)） |
| 状态 | 进行中 |
| 开始日期 | 2026-11-29 |
| 完成日期 | |

## 1. 目标与退出标准

目标：从 Alpha 走到可以长期使用的 1.0。协议稳定，质量有明确的门槛，许可清楚；任何工程都能方便地装上，Linux / macOS 也能用。退出标准（摘自 ROADMAP）：

- [ ] 连续两个版本没有破坏性的协议变更。
- [ ] 评测成功率与可靠性达到 1.0 门槛（门槛在步骤 2 确定）。
- [ ] 许可证与第三方声明审查完成。
- [ ] Linux / macOS 上通过核心集成测试（由 M9 转入，`scripts/ci_core.py`）。

工作项：I10-1、P10-1 及各轨道稳定性修复；由 M9 转入：G9-2 的 Linux / macOS 真机验证与发布包；由 M8 转入：A-09 的补测。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| 先做什么 | **先做“装进任意工程”**：对试用者帮助最大。Godot 没有全局插件，每个工程都要有自己的 `addons/godotforge/`；以前每份都带着约 60 MB 的 Runtime 与 Python，并且要手动复制、手动启用 |
| Linux / macOS | 等开发者装好 WSL 或借到 Mac 再做（步骤 6），其他步骤不等它 |
| A-09 | 需要第二个云端模型的 Key（或更大的本地模型），届时征得同意；放在评测门槛确定之后 |

## 3. 工作计划（按执行顺序）

| 步骤 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | G10-1 | 装进任意工程：Runtime 每台机器只装一份、各工程共用；安装脚本一步装进工程并启用插件，也能移除 | 已完成（见 4.1） |
| 2 | P10-x | 1.0 的评测门槛：按 M8 的评测报告 v1 提出各场景的成功率与可靠性门槛，开发者确认 | 未开始 |
| 3 | P10-1 | 许可证与 THIRD_PARTY_NOTICES：自带的 Python、依赖库、Godot 类参考、EditorHost 的 crate | 未开始 |
| 4 | I10-1 | 协议 1.0 Schema 冻结；之后的版本只做兼容的增加 | 未开始 |
| 5 | A-09 | 第二个云端模型（或更大的本地模型）上的 S-05 | 未开始 |
| 6 | G9-2 | Linux / macOS 真机运行 `scripts/ci_core.py`；两个平台的发布包 | 等待环境 |
| 7 | — | 稳定性修复；按门槛跑评测；退出标准验收 | 未开始 |

## 4. 记录

### 4.1 装进任意工程（G10-1，2026-11-29）

Godot 没有全局插件：每个工程都要有自己的 `addons/godotforge/`。以前每份插件都带着 Runtime 和 Python（约 60 MB），而且要手动复制、手动启用。

**做法**：
- **Runtime 每台机器只装一份**：放在数据目录的 `app/<版本>/` 下，所有工程共用。各版本可以并存。
  - 发布包里的插件带有 `release.json`（版本与构建号），插件按它去找共用的 Runtime。仓库里的开发插件没有这个文件，仍用编辑器设置里的开发环境。
  - 插件目录里仍带着 Runtime 的旧式（M8）安装照常可用。
- **安装脚本** `install.ps1`，以及 `install.cmd` / `remove.cmd`：把工程文件夹拖到上面，或双击后选择。
  - 安装：第一次装入 Runtime（同一构建已装好时跳过），复制插件，并在 `project.godot` 中启用插件。
  - 移除：删除 `addons/godotforge/`，停用插件，并移除探针的自动加载项；共用的 Runtime 保留。
  - **保护**：
    - 工程正在 Godot 中打开时停下（Godot 关闭工程时会重写 `project.godot`）；
    - 新的构建要替换 Runtime、而 Runtime 正被打开的工程使用时停下；
    - `addons/godotforge/` 不是 GodotForge 时不做任何改动；
    - 选的文件夹里没有 `project.godot` 时不做任何改动。
  - 保留 `project.godot` 原有的行尾和其他插件。

**结果**：
- 每个工程中的插件从约 60 MB 降到 3.5 MB；Runtime 与 Python 59.4 MB，每台机器装一份。发布 zip 28.0 MB。
- 发布构建的检查改为用 `install.ps1` 安装示例工程（PATH 上没有 Python）：
  - 共用的 Runtime 由插件启动并在 7.8 秒内连上；
  - 再装一次不重复复制 Runtime，`project.godot` 中只有一条启用项；
  - `-Remove` 之后插件和启用项都没有了，共用的 Runtime 还在。
- `tests/runtime/test_install_m10.py`（假的发布包）：
  - 装入、重装、移除；
  - 其他插件与 CRLF 行尾；
  - 探针自动加载项的移除；
  - 新构建替换 Runtime；
  - 旧式插件（内含 Runtime）被替换；
  - 拒绝不属于 GodotForge 的目录和不是工程的文件夹。
- 完整 CI（`scripts/ci.ps1 -Core`）31 步全部通过，4.3 分钟。
- 试用文档（INSTALL.md、UNINSTALL.md）与新账户试用脚本 `scripts/alpha_trial.ps1` 已改为新的安装方式。

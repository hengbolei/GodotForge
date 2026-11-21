# 卸载 GodotForge 与清理数据（Alpha）

GodotForge 不安装任何系统组件，不改注册表，不写系统环境变量。插件、Runtime 和它自带的 Python 都在工程的 `addons/godotforge/` 目录里。

## 1. 从一个工程中移除

1. 在 Godot 中打开 **项目 → 项目设置 → 插件**，取消启用 GodotForge。
   - 如果装过运行时探针，禁用时会自动从 `project.godot` 移除自动加载项 `GodotForgeProbe`。
   - Runtime 随编辑器一起退出。
2. 关闭编辑器，删除工程中的 `addons/godotforge/` 目录。
3. 工程里可能还有以下文件，按需要处理：

| 文件 | 来源 | 处理 |
|---|---|---|
| `godotforge.toml` | 你在 Dock 里改过本项目的外发方式、自主度或预算 | 不用时可以删除；团队共享这些设置时保留 |
| `GODOTFORGE.md` | 你自己写的项目约定 | 你的文件，自己决定 |
| `.godot/godotforge/` | 批量修改用的临时目录 | 可以删除（`.godot/` 本来就不提交） |

GodotForge 不会在你的脚本、场景或资源里留下标记。AI 做过的修改就是普通修改，已经提交的照常保留。

## 2. 清理你自己的数据（可选）

这些数据属于你这个 Windows 账户，所有工程共用。只有不再在任何工程中使用 GodotForge 时才需要清理。

**API Key**：保存在 Windows 凭据管理器里，名称以 `GodotForge:` 开头，例如 `GodotForge:DEEPSEEK_API_KEY`。删除方法任选一种：
- 卸载前，在面板中点 ⚙ → 🔑 模型服务与 API Key…，选择对应的服务，点 **删除**。
- 打开 **控制面板 → 凭据管理器 → Windows 凭据**，在“普通凭据”中找到以 `GodotForge:` 开头的项，删除。
- 如果是通过环境变量（如 `DEEPSEEK_API_KEY`）提供的 Key，它由你自己管理，GodotForge 不会改动。

**数据目录** `%LOCALAPPDATA%\GodotForge`：在资源管理器的地址栏输入这个路径即可打开，然后整个删除。里面有：

| 子目录 / 文件 | 内容 |
|---|---|
| `projects/` | 每个工程的会话记录、审计记录、修改历史，以及外发记录（最近发往云端模型的内容） |
| `logs/` | Runtime 日志（日志中不含 API Key） |
| `runtime/` | 运行中的 Runtime 的发现文件 |
| `profiles/` | 模型能力的本地记录 |
| `settings.json` | 首次设置向导里填写的本地模型地址 |

**编辑器设置**：GodotForge 在 Godot 的编辑器设置中记录了所选模型（`godotforge/provider/selected`）和是否完成过首次设置（`godotforge/setup/done`）。这两项不影响其他插件；不用 GodotForge 后可以留着，也可以在 **编辑器 → 编辑器设置** 中打开“高级设置”后找到 `godotforge` 一节删除。

# 安装 GodotForge（Beta 0.2.0）

GodotForge 是 Godot 编辑器里的 AI 助手：回答关于工程的问题，提出修改让你审阅，或者按你确认的计划一步一步实现功能。每一处修改都先给你看，都可以撤销。

预计用时：15～30 分钟，大部分时间花在下载 Godot 和申请模型的 API Key 上。

## 1. 需要准备什么

| 项目 | 要求 |
|---|---|
| 系统 | Windows 10 或 11，64 位 |
| Godot | **4.7.2 稳定版**，标准版（不是 .NET 版）。从 godotengine.org 的下载页获取，解压即可运行 |
| 磁盘 | Runtime 约 60 MB（每台电脑只装一次，所有工程共用）；每个工程中的插件约 4 MB |
| 模型（三选一） | **DeepSeek** 的 API Key（platform.deepseek.com 注册后在“API Keys”中创建，按用量付费）<br>**Anthropic** 的 API Key（console.anthropic.com）<br>**本地模型**：本机运行的 OpenAI 兼容服务，例如 llama.cpp 的 `llama-server`（内容不离开这台电脑） |

**不需要**安装 Python 或其他任何东西：发布包自带它需要的运行环境。GodotForge 不改注册表、不写系统环境变量，也不需要管理员权限。

## 2. 安装

1. **解压** `godotforge-0.3.1-beta.zip`，得到：
   - `install.cmd` / `remove.cmd`：把插件装进工程、从工程移除。
   - `addons/godotforge/`：插件本身。
   - `runtime/`：Runtime 和它自带的 Python，由 `install.cmd` 装到你的电脑上。
   - `sample/`：一个很小的平台跳跃示例工程，用来试用（见 [TESTING.md](TESTING.md)）。
   - 本说明及其他文档；`LICENSE`（GodotForge 的 MIT 许可）与 `THIRD_PARTY_NOTICES.md`（随附的第三方组件及其许可证）。
2. **先关闭这个工程**（Godot 正打开它时，安装会停下并提示你）。
3. **装进工程**：把工程的文件夹（`project.godot` 所在的文件夹）**拖到 `install.cmd` 上**；也可以双击 `install.cmd`，在弹出的窗口里选择工程文件夹。它会：
   - 第一次运行时，把 Runtime 装到 `%LOCALAPPDATA%\GodotForge\app\0.3.1-beta\`。以后再装别的工程，这一步会跳过。
   - 把 `addons/godotforge/` 复制进工程，并在 `project.godot` 中启用插件。
   - 窗口最后显示“完成”即成功，按任意键关闭。

   要装进更多工程，对每个工程重复这一步即可；API Key 和设置所有工程共用，不用重新设置。先试示例工程的话，把 `sample` 文件夹拖到 `install.cmd` 上。
4. **用 Godot 4.7.2 打开工程**。第一次打开时 Godot 会导入资源，稍等片刻。插件已经启用，不需要再去项目设置里勾选。
5. **看右上方的 GodotForge 面板**（Dock，和“场景”“导入”在同一组标签里）。面板左上角的圆点在几秒内变成绿色；鼠标悬停在圆点上，会显示：
   `Runtime: 已连接 (0.3.1-beta) · 索引 N 个文件`
   第一次启动可能要 10 秒左右。

**界面语言**：跟随编辑器的语言——编辑器是中文时界面是中文，其他语言时是英文，模型也用同一种语言回答。想自己指定时，在 **编辑器设置 › Godotforge › Interface › Language** 中选 `zh` 或 `en`（打开“高级设置”才看得到），重启编辑器后生效。英文版说明见 [INSTALL.en.md](INSTALL.en.md)。

## 3. 首次设置

插件不会自动打开设置。还没有可以使用的模型服务时，面板顶部会显示“还没有可以使用的模型服务”和一个 **打开设置** 按钮（也可以点面板右上角的 ⚙）。

设置在 Godot 的 **编辑器设置** 里：点按钮后，编辑器设置会打开到 **Godotforge › 设置** 这一栏（GodotForge 会临时打开“高级设置”，关闭对话框后恢复原样）。编辑器设置是一个对话框，打开时不能操作 GodotForge 面板，设置完关闭即可。

在这一栏点 **🔑 模型服务与 API Key…**，出现“开始使用 GodotForge”卡片：

1. **模型服务**：选择要用的服务。
   - 云端（DeepSeek / Anthropic）：把 API Key 粘贴进输入框，点“保存”。Key 直接存进 Windows 凭据管理器（名称形如 `GodotForge:DEEPSEEK_API_KEY`），不会写入工程或任何文件，输入框会立即清空。显示“可以使用了”即成功。
     - 如果你已经用环境变量（如 `DEEPSEEK_API_KEY`）提供了 Key，这一步可以跳过，卡片会显示“已从环境变量读取”。
   - 本地：先自己启动本地服务，例如 `llama-server -m 模型文件.gguf --host 127.0.0.1 --port 8080`。然后在卡片中填写地址（如 `http://127.0.0.1:8080/v1`）与模型名，点“保存并检测”。只接受本机地址。
2. **本项目内容外发**：使用云端模型时，你的问题和相关的工程内容会发送到该服务。可以选：
   - 首次使用时确认（默认）。
   - 发送前脱敏：替换看起来像密钥的字符串、邮箱、本机路径。
   - 禁止外发：只能用本地模型。
3. **自主度**：默认每次修改都先问你。可以先不改。
4. 点 **完成**，关闭编辑器设置，回到对话。之后随时可以点面板右上角的 ⚙（或在编辑器设置中打开 Godotforge › 设置）→ **🔑 模型服务与 API Key…** 回来修改。

## 4. 确认能用

在面板底部的输入框里问一句，例如“这个工程里有哪些场景？”，按 Enter 或点“发送”（Shift+Enter 换行）。

- 使用云端模型时，第一次会在对话里出现一张带橙色边的确认卡片，问你是否允许把内容发送到该服务，点“允许并发送”（或按 1 / Enter）。
- 回答逐字出现即说明安装成功。

接下来按 [TESTING.md](TESTING.md) 试一遍三个权限档位。

## 5. 遇到问题

| 现象 | 处理 |
|---|---|
| `install.cmd` 显示“失败：…” | 按提示处理：工程正在 Godot 中打开时先关闭它；选错文件夹时重新选择 `project.godot` 所在的文件夹；Runtime 正被另一个打开的工程使用时，先关闭所有 Godot 工程 |
| 双击 `install.cmd` 后窗口一闪而过，或被安全软件拦截 | 在发布包的文件夹中右键 → 在终端中打开，运行 `powershell -ExecutionPolicy Bypass -File install.ps1 -Project "你的工程文件夹"` |
| 插件列表里没有 GodotForge | 检查目录层级：应该是 `工程/addons/godotforge/plugin.cfg`，而不是多套了一层 `addons/godotforge/addons/...` 或 `godotforge-0.3.1-beta/...`。手动复制插件的话，也要先运行一次 `install.cmd`，否则会提示找不到 Runtime |
| 面板提示“找不到 Runtime 0.3.1-beta：请运行发布包中的 install.cmd” | 这台电脑上还没有装 Runtime（例如插件是手动复制进来的）：把这个工程拖到 `install.cmd` 上运行一次 |
| 圆点一直是橙色或红色，输入框下方的提示是“启动中…”或“离线（…）” | 等 20 秒；仍不行时关闭并重新打开工程。括号中的原因与 `%LOCALAPPDATA%\GodotForge\logs\` 下最新的日志请附在反馈里 |
| 圆点是橙色，悬停显示“工程索引不可用” | 插件自带的编辑器扩展没有加载，功能可用但找文件会慢一些。请确认 Godot 是 4.7.2 标准版，并把“输出”面板中以 GodotForge 开头的信息附在反馈里 |
| 模型在列表里是灰色的 | 鼠标悬停可以看到原因，常见的是还没有 Key，或本地服务没有启动。到 ⚙ → 🔑 模型服务与 API Key… 设置 |
| 安全软件拦截 | 插件会在本机启动自带的 `python.exe`，并通过本机回环地址（127.0.0.1）与编辑器通信，不对外监听。如被拦截请允许，并在反馈中注明是哪款软件 |

## 6. 卸载

见 [UNINSTALL.md](UNINSTALL.md)：把工程拖到 `remove.cmd` 上即可从这个工程移除；Key、Runtime 和数据目录可以选择清理。

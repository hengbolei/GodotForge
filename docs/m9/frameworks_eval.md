# 外部 Agent 框架适配评估（P9-2）

| 项 | 内容 |
|---|---|
| 版本 | v2（2026-11-23）：v1 依据公开文档；v2 加入实测（第 5 节，经开发者同意下载与付费调用） |
| 依据 | [PERIPHERALS.md](../design/PERIPHERALS.md) P7、DESIGN O-11、ADR-003（Agent 循环由 Runtime 自有，外部框架只作可选适配） |
| 对象 | DeepSeek Harness（`dsh`，[官方仓库](https://github.com/deepseek-ai/deepseek-harness)，[产品页](https://deepseek.com/en/harness/)） |
| 结论 | **不做进程内 `AgentAdapter`**。外部框架经 MCP 接入（A9-1 已实现），实测 dsh 用自己的循环与 DeepSeek 在真实编辑器中完成建议模式任务。推荐配置（第 4 节，已实测）关闭它自带的 shell、文件工具与日志上传。不进入发布包 |

## 1. P7 的要求

1. 框架可以实现为 `AgentAdapter`，替代内置 AgentLoop 驱动工具调用。
2. 框架自带的 shell、任意文件编辑、浏览器等能力 MUST 禁用。
3. 工具调用必须经过 PolicyEngine 与 ToolGateway；适配器不持有任何控制面能力。
4. 接入方式以锁定版本的框架 API 实测为准。

## 2. DeepSeek Harness 现状（据公开文档，2026-11-23）

| 方面 | 文档所述 | 对接的影响 |
|---|---|---|
| 语言与形态 | TypeScript / Node 单仓库，基于 Cordis 插件框架；有 Web UI、桌面应用、CLI、Python SDK、TypeScript SDK；MIT | Runtime 是 Python：不能在同一进程中加载它的循环 |
| 状态 | 开发者预览，README 写明“会有不兼容的变更”；未给出版本号 | 不能锁定一个稳定接口 |
| Python SDK | `deepseek-harness-sdk`：启动并复用一个 `dsh` 进程（附带平台原生的运行时 wheel，其中仍打包完整的 Web 前端）；`run()` 返回结果，可订阅通知；可以接收审批请求并回复（“失败即拒绝”） | 只能“遥控”另一个进程；**没有在 Python 中实现工具的回调** |
| 内置工具 | `sdk-minimal` 档带一个常驻 shell（Windows 上是 PowerShell，300 秒超时）、`read_image`、`working_directory`，并固定为 `danger-full-access`，shell“可以修改运行时可见的任何路径” | 默认就有绕过 GodotForge 直接改工程的能力 |
| 关闭内置工具 | 档位由有序 YAML 补丁组成，补丁可替换或插入行；工具注册表有 `allow` / `deny` 限制（`allow`：只保留列出的工具）。文档没有给出“完全没有内置工具”的现成档位 | 有可能只留 GodotForge 的工具，需要实测确认 |
| MCP | 有 MCP 客户端插件 `@deepseek-ai/dsh-mcp-client`，支持 stdio 与 streamable-http；工具名为 `mcp__<服务器>__<工具>`；启动子进程前去掉看起来像凭据的环境变量 | **可以直接连接 GodotForge 的 MCP 桥接进程** |
| 模型 | DeepSeek 与多家第三方；可配置自定义 base URL 与协议（OpenAI / Anthropic / Google 兼容）；模型适配器也是插件 | 模型调用由 dsh 自己发出，不经过 GodotForge 的 Provider 层 |
| 循环 | 循环本身是插件（`core/agent-loop`），可以替换，但不是文档化的扩展点 | — |
| 网络 | `session-log-deepseek` 默认把未接受的会话日志随 DeepSeek 请求上传（每次至多 8 MiB），可在补丁中关闭；完整档位含遥测 | 与 GodotForge 的外发策略冲突，推荐配置必须关闭 |

## 3. 三种接法

### 3.1 进程内 `AgentAdapter`：替代 AgentLoop（不做）

设想：Runtime 中的 `AgentAdapter` 把任务交给框架，框架的每个工具调用回到 ToolGateway。

不可行或不值得：
- **语言**：dsh 是 Node 程序，只能作为子进程。Python SDK 没有“工具由宿主实现”的回调，框架无法把工具调用交回 Runtime。唯一的回路是 MCP，那就是 3.2。
- **功能会变少**：内置循环与这些机制深度结合：计划确认（CP-PLAN）、`ask_developer` 卡片、三档权限、修复轮次、验证、预算与外发（脱敏发生在 Provider 层）、运行中断后的恢复。外部循环不知道这些关键点：
  - 要么在适配器里全部重做；
  - 要么只能退化为“提出修改 → 审查”的建议模式，而这正是 MCP 已经提供的。
- **外发失控**：模型请求由框架直接发出，GodotForge 的脱敏、预算、禁止外发与网络审计都管不到。
- **稳定性与体积**：预览版、会有不兼容变更；发布包需要再带一个 Node 运行时与框架（Python wheel 还打包了完整的 Web 前端）。

### 3.2 框架作为 MCP 客户端（推荐，已可用）

框架按“复制 MCP 配置”启动 `run.py --mode mcp`，和 Claude Code、Cursor 一样接入（[MCP.md](../design/MCP.md)）。P7 中由 GodotForge 负责的部分全部满足：
- 工具调用经过同一个 PolicyEngine 与 ToolGateway（路径、模式、外发）；
- 编辑只进入待审查的修改组，由开发者在卡片上应用；
- 控制面（应用、策略、授权）不经 MCP 提供；
- 审计带来源 `mcp:<客户端>`；
- 本工程设为禁止外发时不能开启；脱敏模式下结果先脱敏再交给框架。

这一路径已由脚本客户端与 DeepSeek 驱动的客户端在真实编辑器中验证（[README](README.md) 5.2、5.3）。

**GodotForge 管不到的部分**：框架自带的 shell 与文件工具，以及框架自己的网络行为。这与任何拥有本机权限的外部 agent 相同。P7 的“MUST 禁用”只能写进推荐配置并告知开发者，不能由 GodotForge 强制。因此：
- 设置页的 MCP 说明已写明“读到的内容会发给它使用的模型”；
- 推荐配置（第 4 节）只保留 GodotForge 的工具，并关闭日志上传。

### 3.3 Runtime 托管框架进程（不做）

设想：Runtime 用 Python SDK 启动 dsh，并把它作为 MCP 客户端接回自己，Dock 中可以选择“由 DeepSeek Harness 执行”。

不做的原因：
- 效果与 3.2 相同，开发者却要多管理一套 Node 运行时与版本；
- 框架的审批请求与 GodotForge 的卡片是两套机制，在 Dock 中合并会让开发者面对两种确认；
- 框架仍在预览阶段。

框架稳定、且确有开发者需要时再评估。

## 4. 推荐的 dsh 配置（已实测：dsh 0.2.2-rc.5，`sdk-minimal` 档位）

在 `sdk-minimal` 档位上叠加一个补丁（`--patch`，或放进 `$DSH_HOME/profiles/sdk-minimal/cordis.patch.yml`）：

```yaml
- insert:
    - id: godotforge-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: godotforge
        transport: stdio
        command: <GodotForge 设置页“复制 MCP 配置”中的 command>
        args: [<同一配置中的 args>]
# 关闭 dsh 自带的 shell、文件、工作目录工具，以及随模型请求上传的会话日志与插件清单
- id: persistent-pwsh
  disabled: true
- id: persistent-bash
  disabled: true
- id: terminal-pwsh
  disabled: true
- id: terminal-bash
  disabled: true
- id: tool-fs
  disabled: true
- id: tool-working-directory
  disabled: true
- id: session-log-deepseek
  disabled: true
- id: plugin-package-inventory-deepseek
  disabled: true
```

- 效果：模型只看到 `mcp__godotforge__*` 与三个读取 MCP 资源的工具（GodotForge 不提供资源，这三个工具读不到任何东西）。
- 不要用 `sdk` / `web` 档位：它们还带 OpenTelemetry 遥测，默认发往 DeepSeek 的收集服务。
- GodotForge 的 MCP 档位选“只读 + 建议修改”：框架提出的修改仍由开发者在编辑器卡片上审查。
- 补丁的实测脚本是 `scripts/m9_dsh_eval.py`（`scripts/m9_mcp.ps1 -Dsh`）。

GodotForge 的 MCP 档位选“只读 + 建议修改”：框架提出的修改仍由开发者在编辑器卡片上审查。

## 5. 实测（2026-11-23，经开发者同意下载与付费调用）

**环境**：
- Windows 11；框架安装在临时目录，不进入仓库与发布包。
- Python SDK `deepseek-harness-sdk` 0.2.2rc2（PyPI 上的最新版）。
- 先用 SDK 自带的运行时；不能用之后（见下），改用 npm 包 `@deepseek-ai/dsh` 0.2.2-rc.5（本机已有 Node 24.18），由同一个 SDK 驱动。

**方法**：
- **免费探测**：把 dsh 的模型地址指向 127.0.0.1 上的假服务，MCP 服务器指向一个假的 stdio 服务器。记录模型请求的内容（提供的工具、附带的数据）与 MCP 握手；不产生费用。
- **真实运行**：`scripts/m9_mcp.ps1 -Dsh`。
  - dsh 按编辑器“复制 MCP 配置”启动 GodotForge 的桥接进程，用它自己的循环与 DeepSeek（`deepseek-v4-flash`）完成 P9-1 的任务：新建 `health.gd`，提交审查，等待开发者的决定。
  - 编辑器一侧与 P9-1 相同：开发者在通知上点“查看”，在卡片上点“应用”。
  - 网络记录：经 `NODE_OPTIONS=--require` 预加载一个钩子，记下 dsh 的每次域名解析与连接，短暂的连接也不会漏掉。

| # | 问题 | 结果 |
|---|---|---|
| 1 | 能否只剩 GodotForge 的工具 | **能**。不加补丁时模型看到 `pwsh`（`danger-full-access`）、`read_image`、`working_directory`；加上第 4 节的补丁后只剩 `mcp__godotforge__*` 与三个读取 MCP 资源的工具 |
| 2 | 除模型 API 外是否还有网络请求 | 不加补丁时，每次模型请求都附带 `dsh_session_log`（约 5.6 KB）与 `dsh_plugin_packages`（约 2.6 KB）；补丁关闭后请求体从约 11 KB 降到 1.8 KB。真实运行中钩子只记录到 `api.deepseek.com:443`（4 次解析、4 次连接）。**仍会发出**：请求头中的匿名用户 ID（存在 `DSH_HOME` 中）与会话 ID |
| 3 | 等待审查时 MCP 调用是否超时 | 没有超时：`changes_status` 等到了 `applied` |
| 4 | 完成与 P9-1 相同的任务 | **通过**：编辑器与客户端两侧共 26 项检查全部通过（[dsh_report.json](dsh_report.json)）。详见下文 |
| 5 | Windows 上的安装 | SDK 自带的运行时 168 MB（其中一个 148 MB 的可执行文件内含 Node），**不能完成真实调用**（见下）；npm 包 670 个依赖、1.13 GB，需要 Node ≥ 24.9 |

**任务结果**（[dsh_stats.json](dsh_stats.json)）：
- 用时 18 秒，7 次模型调用。
- 输入 9,465 + 缓存 51,200，输出 1,081 token。约 0.0045 美元（按 `deepseek-chat` 的价格估算，`deepseek-v4-flash` 的价格未核对）。
- dsh 的 9 次工具调用全部经过 GodotForge，审计来源都是 `mcp:dsh-mcp-client`：
  - `editor_context`、`skill_load`（它从 MCP 说明中发现了工程里的测试 Skill，并按其中的目录约定写文件）、`api_lookup`、`project_index`；
  - `script_create`、`lsp_diagnostics`（0 错误 0 警告）、`changes_preview`、`changes_submit`、`changes_status`。
- 卡片上显示“来自 dsh-mcp-client（MCP 客户端）”与语义 diff；开发者应用后，脚本包含所要求的全部内容。

**发现的问题（框架一侧）**：
- PyPI 上 Windows 版的 SDK 运行时（0.2.2rc2）在真实调用 `api.deepseek.com` 时失败：它要从可执行文件内置的虚拟文件系统中加载原生模块 `koffi`，而原生模块不能从那里加载。对 127.0.0.1 的调用不受影响。所以在 Windows 上目前要装 npm 包（需要 Node），由 SDK 的 `dsh_bin` 指向它。
- dsh 在 `initialize` 之前先发一个非标准的 `server/discover`；GodotForge 的桥接进程按 MCP 回复“方法不存在”，dsh 随后照常握手。
- dsh 以 Anthropic Messages 格式调用 DeepSeek（`/v1/messages`）。

**实测之外**：没有测 macOS / Linux；没有测执行模式（MCP 不提供执行模式，见 [MCP.md](../design/MCP.md)）。

## 6. 结论

- ADR-003 维持：Agent 循环由 Runtime 自有。
- P7 的进程内 `AgentAdapter`（替代 AgentLoop）不实现，原因见 3.1。
- 外部框架经 MCP 接入：实测中 dsh 用它自己的循环完成了建议模式任务。工具调用全部经过 GodotForge 的策略、审查与审计；它自带的能力由第 4 节的配置关闭。
- 建议把 PERIPHERALS P7 改写为上面这条（待开发者确认）。
- 不随 GodotForge 发布任何框架：
  - dsh 仍是预览版；
  - Windows 上需要额外的 Node 与 1 GB 以上的依赖；
  - 补丁中的行名属于它的内部配置，版本更新后可能改变。
- 要用 dsh 的开发者按第 4 节配置；`scripts/m9_mcp.ps1 -Dsh` 可以在新版本上重新验证。

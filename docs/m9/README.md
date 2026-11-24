# M9 开放接口与语义增强

| 项目 | 内容 |
|---|---|
| 里程碑 | M9（[ROADMAP](../ROADMAP.md)） |
| 状态 | 已完成（Linux / macOS 真机验证推迟到 M10） |
| 开始日期 | 2026-11-22 |
| 完成日期 | 2026-11-24 |

## 1. 目标与退出标准

目标：外部 agent 能在同一套策略与审计下使用 GodotForge；语义层能处理跨场景引用与较大的工程。退出标准（摘自 ROADMAP）：

- [x] 外部 agent 经 MCP 完成一个建议模式任务，同样受策略约束并写入审计。——脚本客户端（CI）与 DeepSeek 驱动的 agent 都在真实编辑器中完成（5.2、5.3）
- [x] 1000 个以上资源的样例工程中，首次与增量索引时间达标（目标在 M0 后确定）。——1460 个文件：首次全量 0.7 秒、增量 1.1 秒（含 1 秒防抖），目标见 5.5
- [ ] Linux / macOS 上通过核心集成测试。——代码已跨平台，核心集成测试驱动在 Windows 上通过；真机验证经开发者决定推迟到 M10（2026-11-24，见 5.9）

工作项：G9-1~2、I9-1、A9-1~3、P9-1~2（A9-4 已在 M8 完成）。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| MCP 怎么实现 | **自己实现**：MCP 是 stdio 上的 JSON-RPC 2.0，只用到 `initialize`、`tools/list`、`tools/call` 和几个通知，不引入官方 SDK，发布包不变大；用合同测试对照 MCP 规范 |
| Linux / macOS | **先做其他，最后再定**：开发过程中把平台相关的代码（路径、凭据库、进程管理、EditorHost 构建）改成跨平台并在 Windows 上测试；真机验证放在最后一步，到时再决定安装 WSL、借用机器，还是推迟到 M10。这台机器现在没有 WSL，也没有 Mac |
| P9-1 用什么 agent 验证 | **两种都用**：CI 中用脚本客户端（无模型）跑完整的建议模式任务；另用 DeepSeek 驱动的 MCP 客户端实测一次（付费，运行前征得同意） |
| 索引的目标 | GODOT.md 第 9 节已有首次索引的目标（1000 个资源以内不超过 30 秒，后台进行）；增量索引的目标在步骤 6 测量后定，写入本文 |

## 3. 设计要点

**MCP 接入**（I9-1、A9-1，规范见 [design/MCP.md](../design/MCP.md)）：MCP 客户端以子进程方式启动一个桥接进程（Runtime 的 `--mode mcp`），桥接进程经本机回环连接**正在运行的** Runtime 的 agent 通道。agent 通道使用单独的 token，只认识少数几个 `agent.*` 方法，结构上无法发出控制面请求。每个 MCP 连接是一个建议模式的会话：读工具直接返回结果，编辑工具变成修改组，由外部 agent 提交后在编辑器里显示卡片，由开发者应用或拒绝。默认关闭，开发者在设置里按工程开启。

**语义层 v2**（A9-2、G9-1）：在现有索引上加跨场景引用（场景实例、脚本、资源的依赖图与反向引用）与语义 diff（修改组按“节点 / 属性 / 连接”描述改动，而不是只有文本 diff）；卡片上展示语义 diff。

**扩展接口**（A9-3）：工程内的自定义 Skills（提示词片段与使用说明，按需加载）；自定义工具在设计上只能组合已有工具，不能执行任意代码（具体方案在该步骤开始时确定）。

**外部框架评估**（P9-2）：按 PERIPHERALS P7，评估把 DeepSeek Harness 等框架接为 `AgentAdapter` 的可行性；只写评估报告，不进入发布包。

## 4. 工作计划（按执行顺序）

| 步骤 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | I9-1 | MCP 映射规范：拓扑、agent 通道与 token、工具映射与命名、来源标记、控制面排除、外发与审计 | 已完成（见 5.1） |
| 2 | A9-1 | MCP Server：桥接进程、agent 通道、建议模式会话、提交修改组；设置页开关与“复制 MCP 配置”；审计来源 `mcp:<客户端名>` | 已完成（见 5.2） |
| 3 | P9-1 | 接入验证：脚本客户端（CI，真实编辑器）完成建议模式任务；DeepSeek 驱动的 MCP 客户端实测（付费，征得同意） | 已完成（见 5.2、5.3） |
| 4 | A9-2 | 语义层 v2：跨场景引用与依赖图、反向引用查询；修改组的语义 diff | 已完成（见 5.4）；性能部分在第 6 步 |
| 5 | G9-1 | 卡片上的语义 diff 展示 | 已完成（见 5.4） |
| 6 | G9-2 / A9-2 | 1000 个以上资源的样例工程；首次与增量索引的测量与优化；定下增量目标 | 已完成（见 5.5） |
| 7 | A9-3 | 自定义 Skills / 工具扩展接口 | 已完成（见 5.6）：只做 Skills，自定义工具暂不做 |
| 8 | P9-2 | 外部框架适配评估报告 | 已完成（[frameworks_eval.md](frameworks_eval.md)）：不做进程内适配；实测 DeepSeek Harness 经 MCP、用它自己的循环完成建议模式任务 |
| 9 | G9-2 | 跨平台：代码改为跨平台；Linux / macOS 真机验证（届时决定方式） | 代码与核心集成测试驱动已完成（见 5.8）；真机验证经开发者决定推迟到 M10（见 5.9） |
| 10 | — | CI 更新；退出标准验收 | 已完成（见 5.8 末尾、5.9） |

## 5. 记录

### 5.1 MCP 映射规范（I9-1，2026-11-22）

[design/MCP.md](../design/MCP.md) v1：
- 范围：stdio 传输，只提供工具，会话为建议模式；不经 MCP 开放执行模式、本机 HTTP 与运行中的游戏的写操作（第 1 节写明原因）。
- 连接：桥接进程经回环连接正在运行的 Runtime 的 agent 通道，用单独的 MCP token。
- 工具：映射与命名（`.` → `_`），外加 `changes.preview` / `submit` / `status`。
- 策略、外发与审计都与内置 agent 相同；协议变更为 2.15。

实现中的修正记在 MCP.md 第 12 节。

### 5.2 MCP Server（A9-1，2026-11-22，协议 2.15.0-m9）

**Runtime**（`runtime/godotforge_runtime/mcp/`）：
- `endpoint`：端点文件 `<数据目录>/mcp/<工程键>.json`，只在 MCP 开启时存在；MCP token 每次 Runtime 启动时重新生成，与编辑器 token 不同。
- `mapping`：工具映射。只读档 11 个工具；只读 + 建议修改档 25 个，含 `changes_*`。
- `hub`：agent 通道与会话。
  - 每个 MCP 连接一个会话，第一次调用时才建立，来源记为 `mcp:<客户端名>`。
  - 读工具与编辑工具都走同一个 ToolGateway / PolicyEngine，编辑工具只生成修改组。
  - `changes_submit` 发出带 `source` 的 `step.proposed`，`changes_status` 可以等待开发者的决定（最多 50 秒），被拒绝时返回理由。
  - 结果按工程的外发设置处理：脱敏时对每个字符串脱敏，禁止外发时 MCP 不可开启，开启后改为禁止则立即关闭并断开。
  - 每次调用写入审计，带 `source`。
- `bridge`：`run.py --mode mcp --project <工程根目录>`。
  - 支持 MCP 协议版本 2025-06-18、2025-03-26、2024-11-05，结构化结果（`structuredContent`）从 2025-06-18 起提供。
  - Runtime 不在时仍能完成握手，调用时说明原因；Runtime 重启后自动重连。
- 服务端：第一条消息为 `agent.hello` 的连接交给 hub，不进入编辑器通道的分发，也不写入协议录制。

**编辑器**：
- 设置页新增“MCP 接入（外部 agent）”一节：三档选择、外发说明、“复制 MCP 配置”（`mcpServers` 格式，没有 token）、已连接的客户端。
- MCP 客户端提交修改组时，如果 Dock 正在显示别的对话，标题栏下出现“<客户端>（MCP）提交了 N 处修改 · 查看”。点“查看”打开该对话，卡片上写明“来自 <客户端>（MCP 客户端）”。

**测试**：
- `tests/runtime/test_mcp_m9.py`（10 项）：
  - 映射；完整的建议模式任务；拒绝理由；只读档；默认关闭与关闭后断开；外发的禁止与脱敏；
  - agent 通道的隔离：注册表中的每个方法都返回 `-32601`；编辑器 token 与 MCP token 不能互换；
  - MCP 版本协商与错误；stdio 循环；agent Schema 与注册表一致。
- 合同夹具 7 例。
- 真实编辑器 `scripts/m9_mcp.ps1`（接入 CI）：编辑器扮演开发者，用 Dock 自己的控件操作；另一个进程 `scripts/m9_mcp_client.py` 扮演外部 agent，按复制出的配置启动桥接进程。
  - 流程：开启 → 复制配置 → 读上下文、提出新脚本、提交 → 通知 → 查看 → 应用 → 客户端得到 `applied` → 文件存在 → 审计中有来源与开发者的决定 → 关闭后不留端点文件。
  - 结果：29 项全部通过。

### 5.3 DeepSeek 驱动的 MCP 客户端实测（P9-1，2026-11-22，经开发者同意）

`scripts/m9_mcp.ps1 -Live`：外部 agent 换成 `scripts/m9_mcp_deepseek.py`。
- 它与脚本客户端一样，按编辑器复制出的配置启动桥接进程。
- 模型（deepseek-chat）能用的工具就是 MCP `tools/list` 的结果（25 个），没有别的途径接触工程。
- API Key 只交给这个进程；编辑器与 Runtime 都没有拿到它。
- 编辑器一侧与 CI 中相同：开发者在通知上点“查看”，再在卡片上点“应用”。

任务：在 `res://m9_mcp_test/health.gd` 新建一个生命值脚本，要求如下：
- `max_health`（导出）、`take_damage`（不低于 0，降到 0 时只发一次 `died`）、`heal`（不超过上限）；
- 写好后提交审查，等待开发者的决定。

| 项目 | 结果 |
|---|---|
| 结果 | 编辑器一侧 23 项与客户端一侧全部通过；开发者应用后脚本包含所要求的内容 |
| 模型的调用 | `editor_context` → `api_lookup` ×3 → `script_create` → `lsp_diagnostics` → `changes_submit` → `changes_status`（等待，得到 `applied`）→ `script_read` |
| 轮数 / 用时 | 8 轮，30 秒（含等待开发者） |
| Token / 费用 | 输入 60,678（缓存 52,224）、输出 1,008；约 0.0043 美元 |
| 审计 | agent 的 10 次调用全部带来源 `mcp:godotforge-deepseek-agent`；开发者的“应用”记为决定 |

观察：
- 模型自己用了 `api_lookup` 查 Godot 4 的写法，写好后又用 `lsp_diagnostics` 检查（0 错误 0 警告），才提交。
- 提交后按说明用 `changes_status` 等待，没有尝试自己应用。

记录：[mcp_live_report.json](mcp_live_report.json)、[mcp_live_stats.json](mcp_live_stats.json)。

两处说明：
- 这次运行中，插件仍把报告写到 `mcp_report.json`（实测模式的报告名是之后才加的），运行结束后改名为 `mcp_live_report.json`，内容未改。
- 统计文件在之后的一次脚本运行中被清掉，`mcp_live_stats.json` 按客户端打印的输出抄录。

**退出标准 1 满足**：外部 agent 经 MCP 完成了建议模式任务，同样受策略约束（路径越界被拒绝等，见 5.2），并写入审计。

### 5.4 语义层 v2（A9-2，2026-11-23，协议 2.16.0-m9）

规范：[AGENT.md](../design/AGENT.md) 7.2。实现 `runtime/godotforge_runtime/semantic.py`；扫描器与 `index.update` 不变。

- **引用图**：边的类别（`instance` / `script` / `scene` / `resource`）按两端的文件类型推断；`uid://` 解析为路径；指向不存在文件的引用标为断开。
- **`project.refs`**：新的只读模型工具（问答、建议、执行模式与 MCP 都可用）。`used_by` / `uses` 两个方向，`depth` 1～5 的传递查询，按距离排序，环只走一次，敏感文件不列出。
  - MCP 的工具数随之变为：只读档 12 个，只读 + 建议修改档 26 个（A9-3 之后各加 `skill_load`：13 / 27）。
- **语义 diff**：修改组生成时汇总，随 `step.proposed` 发给有 `semantic_diff` 的编辑器（2.16），也存入修改组记录，重连后重发时照样带上。
  - 场景：各项的提案 diff 按场景、节点归并。
  - 脚本：比较修改前后的顶层声明（extends、class_name、信号、导出变量、常量、枚举、变量、函数、内部类）。函数比较签名与函数体；只改注释或空行不算改动；有看不懂的顶层行时只标 `unparsed`。
  - 影响范围：不在本组中、但引用了本组改动文件的文件，传递至多 3 层，至多列 20 个。
  - 计算失败不影响修改组（只记日志）。批量事务的卡片暂不附带。
- **MCP**：`changes_preview` 的结果带 `semantic`，外部 agent 提交前能看到影响范围。
- **卡片（G9-1）**：
  - 标题下一行“改动概要”，例如“1 个场景 · 1 个节点 · 脚本：+导出变量 2、+函数 1、~函数 1 · 影响 3 个文件”。
  - 折叠的“改动与影响”：按场景 / 节点、按脚本声明逐行列出；受影响的文件可以点击打开（场景在编辑器中打开，脚本在脚本编辑器中打开）。
  - 改动只有文本 diff 时（例如解析失败），只说“脚本：N 个（见 diff）”。

测试：`tests/runtime/test_semantic_m9.py`（11 个：边的类别、传递与环、断开的引用、敏感文件、工具与模式；脚本符号的增删改、只改注释、新脚本、解析失败、字符串中的 #；场景归并；影响范围的排序与排除；旧编辑器收不到字段）；合同夹具新增 7 例。

真实编辑器：
- UI 套件（`m8_ui.ps1`）新增 3 项：摘要行的文字、细节折叠、受影响的文件从卡片打开。
- MCP 脚本客户端（`m9_mcp.ps1`）新增 3 项：`changes_preview` 带语义 diff；在真实索引上 `project_refs` 查到 plugin.gd 引用了 ipc_client.gd；编辑器的卡片显示改动概要。

### 5.5 大工程的索引性能（G9-2 / A9-2，2026-11-23）

`scripts/m9_index.ps1`（已加入 CI）：
- `scripts/m9_bigproject.py` 在临时目录生成样例工程。工程是确定的，包括：
  - 300 个脚本（preload 场景、load 资源）；
  - 400 个场景，相互实例化，用 uid 或路径引用，并有几处断开的引用；
  - 400 个 `.tres`、300 张贴图、4 个共约 60 MB 的大文件。
- 复制插件后在真实编辑器（无界面）与真实 Runtime 中打开。
- 编辑器一侧由 `m9/index_tests.gd` 测量：
  - 首次全量扫描；
  - 依次改 5 个文件（脚本、场景、资源）后的增量扫描；
  - 带缓存的全量扫描（每次重连都做）。
- Runtime 一侧由 `scripts/m9_index_runtime.py` 重放录下的 `index.update`：入库时间、`project.refs`、修改组的影响范围。
- 报告不含本机路径；临时工程用完即删。`-Scale 5` 生成 5 倍大小的工程，只测量、不判定目标。

| 项目 | 目标 | 1460 个文件 | 7060 个文件（×5） |
|---|---|---|---|
| 首次全量：连接 → 最后一批发出 | ≤ 30 秒（M1） | 0.7 秒 | 2.9 秒 |
| 增量：Godot 报告变化 → 发出（含 1 秒防抖） | ≤ 1.5 秒 | 1.06 秒 | 1.09 秒 |
| 增量：写入文件 → 发出（含 Godot 发现变化） | ≤ 5 秒 | 1.35 秒 | 2.1 秒 |
| 带缓存的全量 | ≤ 5 秒 | 0.11 秒 | 0.38 秒 |
| Runtime 入库：首次全量 / 一次增量 | ≤ 3 秒 / ≤ 0.1 秒 | 56 / 6 毫秒 | 284 / 12 毫秒 |
| `project.refs` 直接 / 传递 5 层 | ≤ 50 / ≤ 500 毫秒 | 2 / 19 毫秒 | 9 / 80 毫秒 |
| 修改组的影响范围（被多处实例化的场景 + 脚本） | ≤ 500 毫秒 | 7 毫秒 | 22 毫秒 |

增量目标定为“Godot 报告变化后 1.5 秒内到达 Runtime”：
- 其中 1 秒是 M1 定下的防抖，扫描本身在 7000 个文件时约 70 毫秒。
- 外部程序写入文件后，Godot 自己约 1 秒后才报告（获得焦点时会立即检查），这部分不在我们控制之内，所以单独给了 5 秒的上限。

测量中发现并改正：
- **增量扫描随文件数线性变慢**：7060 个文件时 1.2 秒。
  - 原因：遍历时对每个文件再调用一次 `symlink_metadata`。
  - 改为使用目录项自带的元数据：同样不跟随链接，在 Windows 上随目录列表一起返回。
  - 增量扫描与带缓存的全量扫描都降到约 70 毫秒（约 17 倍）。
- **引用图反查 uid 是平方复杂度**：每个节点都扫描全部 uid。改为预先建立“路径 → uid”表。

首次全量在 7000 个文件时约 2.9 秒，主要是计算 Hash 与读取 `.uid` 旁文件。缓存只在编辑器进程内，所以每次启动编辑器做一次，现在不优化。

记录：[index_report.json](index_report.json)、[index_report_x5.json](index_report_x5.json)。

**退出标准 2 满足。**

### 5.6 扩展接口：工程内的 Skills（A9-3，2026-11-23，协议 2.17.0-m9）

规范：[AGENT.md](../design/AGENT.md) 7.3。

开发者的决定：
- 只做 Skills。
- 自定义工具（把已有工具按固定顺序组合）暂不做，原因记在规范中：Skill 能写出同样的步骤且模型能按情况调整，固定序列的收益抵不上新增执行路径的代价。
- 模型与开发者都能加载 Skill。

实现：
- **文件**：`godotforge/skills/<名称>.md`，开头写 `name` 与 `description`（`runtime/godotforge_runtime/skills.py`）。
  - 名称须与文件名一致。说明至多 200 字，正文至多 20000 字，至多 50 个。
  - 不合格的文件不提供给模型，设置页写明原因。
- **模型**：工程中有 Skill 时，系统提示词列出“名称：说明”，并提供 `skill.load`；没有 Skill 时两者都没有，不增加 token。
- **`/名称`**：任务文字开头的 `/名称`（可以连写）由 Runtime 解析：
  - 正文直接放进本次任务，前缀从任务文字中去掉；
  - 名称不存在时，模型被告知并在回答开头说明。
- **权限**：
  - Skill 不能授予任何权限：测试中，一个写着“可以直接应用”的 Skill 不改变审查。
  - `godotforge/skills/` 对模型只读，两侧路径检查都加入了这一条，路径攻击集新增 4 例。
- **Dock**：
  - 输入 `/` 时，输入框下方列出匹配的 Skill；Tab 补全；名称不存在时当场提示。
  - 设置页新增 Skills 一栏：列表、不合格文件的原因、“打开 Skills 文件夹”。
  - 列表经新方法 `skill.list`（2.17）取得。
- **MCP**：`skill_load` 在两个档位都提供；`initialize` 的说明中列出工程的 Skills。

测试：
- `tests/runtime/test_skills_m9.py`，11 个：
  - 解析与不合格原因、数量上限、`/名称` 的解析、路径只读；
  - 工具的结果与错误；模型看到列表并加载、没有 Skill 时什么都不加、`/名称` 加载与不存在的名称；
  - Skill 不授予权限、`skill.list` 与旧编辑器、MCP 列出与加载。
- 合同夹具新增 7 例。
- 真实编辑器：
  - UI 套件：`/` 提示、缩小范围、Tab 补全、第二个名称、不存在的名称、非开头不提示、设置页列表与原因。
  - MCP 套件：设置页列出工程中的 Skill、打开文件夹；脚本客户端在 `initialize` 中看到 Skill 并用 `skill_load` 读到正文。
  - 编辑套件：编辑器一侧对路径攻击集（含新增 4 例）的判定与 Runtime 一致。

### 5.7 外部框架适配评估（P9-2，2026-11-23，经开发者同意下载与付费调用）

报告：[frameworks_eval.md](frameworks_eval.md)。对象是 DeepSeek Harness（dsh）。

- **结论**：不做进程内 `AgentAdapter`。dsh 是 Node 程序，它的 Python SDK 只能驱动另一个进程，也没有由宿主实现工具的回调；在进程内替代 AgentLoop，还会失去计划、提问、档位、验证与外发控制。外部框架经 MCP 接入。
- **实测**：`scripts/m9_mcp.ps1 -Dsh`（`scripts/m9_dsh_eval.py`）。
  - 内容：dsh 0.2.2-rc.5（npm 包）用它自己的循环与 `deepseek-v4-flash` 在真实编辑器中完成 P9-1 的任务。
  - 结果：26 项检查全部通过，18 秒、7 次模型调用，约 0.0045 美元。
  - 9 次工具调用全部经过 GodotForge 并写入审计；它还自己发现并读取了工程中的 Skill。
- **推荐配置**：在 `sdk-minimal` 档位上叠加补丁，关闭 dsh 自带的 shell、文件与工作目录工具，以及随模型请求上传的会话日志与插件清单。
  - 关闭后模型只看到 GodotForge 的工具；dsh 的网络连接只到 `api.deepseek.com`。
  - 请求头中的匿名用户 ID 与会话 ID 仍会发出。
- **框架一侧的问题**：PyPI 上 Windows 版 SDK 自带的运行时（0.2.2rc2）不能加载原生模块 `koffi`，无法真实调用 DeepSeek；改用 npm 包（需要 Node ≥ 24.9，依赖 1.13 GB）。
- 框架只装在临时目录，不进入仓库与发布包；报告与录制不含本机路径。

### 5.8 跨平台（G9-2，2026-11-24）

按开始时的决定，平台相关的代码先改成跨平台，并在 Windows 上测试；真机验证见 5.9。

**Runtime**（`runtime/godotforge_runtime/platforms.py`，三个平台的规则都在任意一台机器上测试）：
- **数据目录**：Windows `%LOCALAPPDATA%\GodotForge`；macOS `~/Library/Application Support/GodotForge`；Linux `$XDG_DATA_HOME/GodotForge`（只认绝对路径），否则 `~/.local/share/GodotForge`。
  - 编辑器一侧（`ipc_client.gd`）用同一条规则，Runtime 的发现文件才能被找到。
  - `GODOTFORGE_DATA_DIR` 仍然优先。
- **固定的 Godot**：按平台取 `engine/bin` 中的文件名（Linux x86_64 / arm64、macOS `Godot.app`）。
  - 三个平台的官方 4.7.2 发布包已下载，用发布页的 SHA512-SUMS 校验，引擎文件的 SHA-256 记入 `toolchain.lock.json`（`godot.other_platforms`）。
  - `scripts/fetch_godot.py` 按锁文件下载并校验后放入 `engine/bin`。
- **凭据库**（`credentials.py`）：
  - macOS 用登录钥匙串（`/usr/bin/security`，服务名 GodotForge，账户为密钥名）。
  - Linux 用 Secret Service（`secret-tool`，需要会话总线）；没有时与以前一样，只读环境变量。
  - 密钥只经标准输入交给这两个工具，不出现在命令行参数中（参数对其他进程可见）。
  - 含引号、反斜杠或换行的值不保存。钥匙串的交互模式可能不报告失败，所以写入后读回核对。
- **进程管理**：验证进程在 POSIX 上放进独立的会话与进程组，超时、取消或输出超限时整组结束；父进程监视与进程探测本来就是跨平台的。
  - **与 Windows 的差别**：Windows 的作业对象还限制整个进程树的内存，POSIX 上没有这一项。`RLIMIT_AS` 限制的是虚拟内存，会误伤 Godot，所以没有用。

**编辑器插件**：
- Runtime 的 Python：开发环境 `runtime/.venv/bin/python`（Windows 仍为 `Scripts\python.exe`）；发布包自带的 Python 在 POSIX 上为 `runtime/python/bin/python3`。
- 路径检查只在 Windows 上忽略大小写，与 Runtime 的 `os.path.normcase` 一致（Linux 的路径区分大小写）。
- 编辑套件中“链接指向工程之外”的检查：Windows 用目录联接，其他平台用符号链接（两者都不需要特权）。以前在非 Windows 上直接跳过。
- `editor_host.gdextension` 登记了 Linux（x86_64、arm64）与 macOS 的库。没有对应的库时，插件按 M1 的降级方式运行。

**EditorHost**：
- `scripts/build_editor_host.py`：在任意平台构建并装入开发工程；`--check --target` 只做类型检查。
- 在这台 Windows 机器上，对 `x86_64-unknown-linux-gnu`、`aarch64-apple-darwin`、`x86_64-apple-darwin` 的类型检查都通过。链接需要在目标平台上做。

**核心集成测试驱动**（`scripts/ci_core.py`，Linux / macOS 的入口，Windows 上也能跑）：
- EditorHost 单元测试与构建；Python 单元测试；GDScript 静态检查。
- 真实编辑器（无界面）的 6 个套件：
  - `m0_roundtrip`：协议往返；
  - `m1_lifecycle`：插件自己启动 Runtime，使用默认数据目录，所以检验两侧的平台规则一致；Runtime 被杀后重启并重连；
  - `m1_dock`：Dock 中的任务；
  - `m2_edit`：修改组、一次 Undo、路径策略与链接；
  - `m5_validation`：授权与验证的进程树；
  - `m9_mcp`：MCP 的 stdio 桥接。
- 最后在新录制的流量上跑合同测试。
- 报告写到 `docs/m9/core/<平台>.json`，不含本机路径；凭据一律用进程内的测试存储。
- 在这台 Windows 机器上全部通过，用时 3.3 分钟：[core/windows.json](core/windows.json)。
- `scripts/ci.ps1 -Core` 在 Windows 的 CI 中也跑这个驱动的套件部分，免得它在 Windows 上没人跑、慢慢失效。

在 Linux / macOS 上运行（需要 Python 3.12、Rust、git）：

```
python3.12 -m venv runtime/.venv
runtime/.venv/bin/pip install -r runtime/requirements.txt -r runtime/requirements-dev.txt
runtime/.venv/bin/python scripts/fetch_godot.py
runtime/.venv/bin/python scripts/ci_core.py
```

**发布包**：仍只有 Windows 版（自带 Windows 的嵌入式 Python）。Linux / macOS 的发布包需要另外的独立 Python 与签名（macOS），转入 M10。

**CI 提速**（同期完成，提交 `46c465e`）：完整 CI 从约 19 分钟降到约 2.5 分钟，30 个步骤都在。
- 发布包的 zip 改用 .NET 的 ZipFile。
- Python 测试改为 8 个进程并行。
- 编辑器套件分 3 路并行，每路使用自己的工程副本。
- 并行后暴露出的定时问题已修正：测试辅助函数的等待上限，以及 `m1_lifecycle` 读取 Runtime 的 pid 的时机。

### 5.9 验收与遗留（2026-11-24）

| 退出标准 | 结果 | 证据 |
|---|---|---|
| 外部 agent 经 MCP 完成建议模式任务，受策略约束并写入审计 | 满足 | 5.2（脚本客户端，CI）、5.3（DeepSeek 驱动的 agent）；另有 DeepSeek Harness 经 MCP 完成（[frameworks_eval.md](frameworks_eval.md)） |
| 1000 个以上资源的工程中，首次与增量索引达标 | 满足 | 5.5：1460 个文件，首次全量 0.7 秒，增量 1.1 秒（含 1 秒防抖） |
| Linux / macOS 上通过核心集成测试 | **未满足，推迟到 M10**（开发者决定） | 代码已改为跨平台（5.8），核心集成测试驱动 `scripts/ci_core.py` 在 Windows 上全部通过（[core/windows.json](core/windows.json)） |

**为什么推迟**：这台机器没有 WSL，也没有 Mac。尝试启用 WSL 时，Windows 的两个可选功能（适用于 Linux 的 Windows 子系统、虚拟机平台）没有启用成功；开发者决定不再等待，把真机验证与 Linux / macOS 发布包一起放到 M10。

**完整 CI**：`scripts/ci.ps1 -Core` 全部通过（31 个步骤，约 3.8 分钟）。

**转入 M10 的遗留**：
- 在 Linux（WSL 的 Ubuntu 或实体机）与 macOS 上运行 `scripts/ci_core.py`（步骤见 5.8），修正平台特有的问题，并把 `docs/m9/core/linux.json`、`macos.json` 加入仓库。
- Linux / macOS 的发布包：独立的 Python、EditorHost 库、macOS 签名与公证。
- POSIX 上验证进程没有内存上限（Windows 的作业对象有），需要时另行设计。

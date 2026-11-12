# M1 行走骨架：只读问答

| 项目 | 内容 |
|---|---|
| 里程碑 | M1（[ROADMAP](../ROADMAP.md)） |
| 状态 | 进行中 |
| 开始日期 | 2026-11-12 |

## 1. 目标与退出标准

目标：端到端跑通问答模式，两侧都能对 mock 独立开发。退出标准（摘自 ROADMAP）：

- [ ] 选中一条报错后问“为什么”，回答引用正确的文件、行号、节点（S-01）。
- [ ] 同一问题在云端模型与本地模型之间切换后都能完成。
- [ ] 关闭 Runtime 后编辑器不崩溃、不卡死，Dock 显示离线；重启后自动重连。
- [ ] 合同测试在 CI 中对两侧运行并通过。
- [ ] 日志与消息中不出现 token 与 API Key。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| 通信模块位置 | M1 保留在 GDScript（[ADR-0004](../adr/ADR-0004-ipc-stays-in-gdscript-m1.md)）；Rust EditorHost 只做工程扫描 |
| 第二个云端 Provider | 实现 Anthropic 适配器，用离线夹具测试；有 Key 后再实测 |
| 本地模型 | 由 Runtime 侧测试脚本启动本机 llama-server + Qwen3.5-4B（只监听 127.0.0.1，测完关闭） |
| CI | 尚无远程仓库，先用本地脚本 `scripts/ci.ps1` 作为 CI；接入托管 CI 时复用同一脚本 |

## 3. 工作计划（按执行顺序）

| 顺序 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | A1-1 | Runtime 骨架：按模块拆包；按编辑器实例区分发现文件；SQLite 会话与事件存储；日志脱敏 | 已完成 |
| 2 | I1-1、I1-2、P1-2 | 协议扩展（task.cancel、provider.*、更完整的上下文、errors / script 工具）；Fake Provider；Mock Editor | 已完成 |
| 3 | A1-2 | Provider 层 v1：OpenAI 兼容（DeepSeek、本地）、Anthropic 适配器、能力档案、系统凭据库 | 已完成（Anthropic 仅离线测试，有 Key 后实测） |
| 4 | A1-3、G1-3 | 只读工具（`script.read`、`errors.read`、`editor.context` 扩展）、上下文选择、Runtime 侧 LSP 客户端 | 进行中（只读工具与编辑器上下文已完成；LSP 客户端、上下文选择未做） |
| 5 | G1-1、G1-2、G1-4 | 插件：自动启动 Runtime、断线降级与重连、Dock 流式输出、模型选择、取消 | 已完成（Dock 流式输出、模型选择、取消见 4.4） |
| 6 | G1-5 | Rust EditorHost：工程扫描与哈希 | 已完成（见 4.5） |
| 7 | A1-4、P1-3、P0-1 | 最低外发控制；评测集 v1（只读理解类 ≥10）；本地模型实测与 manifest | 未开始 |
| 8 | P1-1、I1-3 | 本地 CI 脚本；退出标准验收 | 未开始 |

M0 移交事项一并处理：精简给模型看的工具清单（O-15）、`debug.*` 工具只在测试构建中可用。

## 4. 记录

### 4.1 Runtime 骨架与生命周期（2026-11-12）

**Runtime（A1-1）**
- 按模块拆包：`ipc/`（连接、服务、发现文件）、`agent/`、`providers/`、`storage/`、`m0/`（M0 测试工具），以及 `config.py`、`logs.py`、`procutil.py`。
- 发现文件按编辑器实例区分：`<数据目录>/runtime/<instance>.json`，原子写入，退出时只删除属于自己的文件。
- 每个项目一个 SQLite 库（`<数据目录>/projects/<项目键>/state.sqlite`）：会话、按会话递增的事件序号、对话消息。编辑器重连时带上最后看到的序号，Runtime 补发之后的事件，插件侧按序号去重。
- 日志写入 `<数据目录>/logs/runtime-<instance>.log`，所有记录先脱敏：Runtime token、所有 `*_API_KEY` 环境变量的值、`sk-…` / `Bearer …` / `x-api-key` 模式。
- 进程存活检测走 Win32 API。注意：Windows 上 `os.kill(pid, 0)` 会**终止**目标进程而不是探测它。

**插件（G1-2）**
- RuntimeLauncher：插件自动启动本编辑器的 Runtime（编辑器设置 `godotforge/runtime/python`、`godotforge/runtime/script`，默认指向仓库内的 venv 与 `runtime/run.py`），失败按 2s / 5s / 10s / 30s 退避重试，Dock 显示状态。
- 设置 `GODOTFORGE_INSTANCE` 时视为外部管理的 Runtime（测试脚本使用），插件不启动。
- 新增协议消息 `session.bye`：插件卸载时通知 Runtime，由插件启动的 Runtime 收到后自行退出并清理发现文件。Runtime 另有兜底：父编辑器进程退出或长时间无连接时自动退出。

**测试**
- `scripts/m1_lifecycle.ps1`：10 项全部通过。A 组：插件自动启动 Runtime → 编辑器退出 → Runtime 优雅退出、发现文件被清理。B 组：运行中强杀 Runtime → 编辑器不崩溃 → 自动重启 Runtime 并重连 → 编辑器退出后 Runtime 也退出。
- `tests/runtime/test_foundation.py`：脱敏、存储、发现文件、实例 ID 校验、进程检测，17 项。
- 全部测试 85 项通过；M0 往返回归通过。

**过程中修正的问题：** 第一版在插件卸载时用 `OS.kill` 结束 Runtime，导致发现文件残留（生命周期测试 A5 失败）。改为 `session.bye` 优雅退出后通过。

**尚未验证：** 断线重连后的事件补发（resume）两侧都已实现，但还没有端到端测试，放到 Mock Editor 完成后用确定性测试覆盖。（已在 4.2 覆盖）

### 4.2 协议扩展、Fake Provider、Mock Editor（2026-11-12）

**协议（I1-1，版本 2.1.0）** 只做兼容性新增：
- 新方法：`task.cancel`、`provider.list`、`provider.select`（取消与选择属于控制面，必须来自 UI）；`task.start` 可带 `session_id` 继续追问。
- 新工具：`script.read`（当前脚本读编辑器缓冲区，可能未保存；其他文件读磁盘；每行带行号；最多 400 行）、`errors.read`（最近的报错与警告，含 GDScript 调用栈）。
- 编辑器上下文新增 `current_script`（路径、光标、选区、是否未保存）与 `recent_errors`，定义收进 `common.json` 的 `EditorContext`，`context.update` 与 `editor.context` 共用。
- 注册表为每个工具标注可用模式：**问答模式只给模型看 5 个只读工具**；M1 的 Runtime 拒绝 suggest / execute 模式的任务。
- 路径规则禁止 `..`（之前 `res://../x.gd` 能通过 Schema，是本轮发现的缺口）。

**Runtime**
- Provider 统一接口（`providers/base.py`）、Provider 注册表（DeepSeek、本地 OpenAI 兼容端点、测试用 Fake），`provider.list` 只报告是否可用，不包含任何凭据。
- 给模型看的工具清单去掉只用于校验的约束（正则、长度等），完整校验仍在 Runtime 执行（O-15）。清单体积减少约 22%；但新增的两个工具与更丰富的上下文抵消了收益，评测的输入 token 与之前持平（5 次约 3.4 万）。
- 取消：`task.cancel` 在会话真正停止后才返回 `cancelled: true`。
- **EditorLink**：会话通过“编辑器实例”的稳定句柄与编辑器通信，而不是某个具体连接。编辑器断线重连后，进行中的会话自动接到新连接；补发错过的事件与发送新事件在同一把锁下进行，保证顺序。断线期间的工具调用返回 `EDITOR_DISCONNECTED`，不再挂起到超时。
- 对话历史按会话保存，追问时带上历史。

**Godot 侧（G1-3）**
- `error_capture.gd`：通过 `OS.add_logger` 收集报错与警告（线程安全的环形缓冲，50 条），优先报告最内层的脚本帧。
- 选中对象、当前脚本、场景变化与新报错触发 `context.update`（300ms 防抖）。
- `script.read`、`errors.read` 在真实编辑器中验证：读取、行区间、越界路径与二进制文件被 GDScript 端拒绝、能捕获无头模式保存场景时的引擎错误。

**测试工具（I1-2、P1-2）**
- Fake Provider：按脚本回放模型的文本与工具调用，并记录模型看到的消息与工具。
- Mock Editor（`tests/support/mock_editor.py`）：Python 实现的编辑器端，含内存中的场景、脚本、报错与 epoch，事件去重规则与插件一致。
- Mock Runtime 不单独实现：真实 Runtime + Fake Provider 就是 Godot 侧所需的确定性对端。
- 协议检查器移到 `tests/support/protocol_check.py`，确定性会话测试的全部流量也逐条按 Schema 校验。
- 故意发送的非法请求以 `neg-` 前缀标记：检查器跳过其参数校验，但要求它们必须收到错误应答。

**测试结果：** 全部 118 项通过。新增 9 项确定性会话测试：问答读取代码并引用行号、问答模式拦截修改工具（修改请求根本不会到达编辑器）、M1 拒绝修改模式、控制面必须来自 UI、取消、**会话进行中断线并重连后补发事件（恰好一次、无空缺、有序）**、断线期间工具调用干净失败、追问保留历史、Provider 列表不泄露 Key 且日志中也没有。回归：M0 往返 20/20、生命周期 10/10、编辑器行为 5/5、DeepSeek 评测 5/5。

**过程中修正的问题：**
1. 原设计中会话持有具体连接，编辑器重连后会话的后续事件会发往已断开的连接。引入 EditorLink 解决。
2. Runtime 向已断开的编辑器发送通知会抛异常并让会话失败。现在通知尽力发送（事件已先持久化），请求则明确返回 `EDITOR_DISCONNECTED`。
3. Schema 没有拦截 `..` 路径，已补上。

**已知局限：** `script.read` 只有当前脚本读取编辑器缓冲区，后台标签页中打开的其他脚本仍从磁盘读取。文件名中含有 `..` 的合法文件（如 `a..b.gd`）也会被拒绝，属于有意的保守处理。

### 4.3 Provider 层 v1（2026-11-12）

**能力档案（`providers/profiles.py`）**
- 字段按 DESIGN 7.4：工具调用方式、并行工具调用、上下文上限、输出上限、流式、取消、视觉、提示缓存、并发、价格、实测日期，以及适配器专用选项（如 Anthropic 的 `effort`）。
- 三层叠加，后者按字段覆盖前者：厂商声明（内置）→ 探测脚本实测（`<数据目录>/profiles/measured/<provider>.json`，型号不符时不采用）→ 开发者覆盖（`<数据目录>/profiles/overrides.json`）。文件中的未知字段、类型错误、身份字段（provider / model）一律忽略并记日志；文件损坏不影响启动。
- 由档案推导 `strategy_hints`（上下文预算、单步工具数、计划粒度）。M1 只记录到 trace 与 `provider.list`，AgentLoop 按提示调整行为放到 M2。
- 内置值都是厂商声明，**没有实测**；本地模型的值在第 7 步实测后由 manifest 写入 measured 层。

**凭据（`credentials.py`）**
- 查找顺序：环境变量 → Windows 凭据管理器（通用凭据 `GodotForge:<名称>`，advapi32 `CredReadW`，无新依赖）。其他平台暂只支持环境变量。
- Key 只在即将发请求时读取，读取时即登记到日志脱敏器；不写文件、日志、协议消息或 SQLite。`provider.list` 只报告来源（`env` / `credential_store`），不含值。
- 录入：`runtime\.venv\Scripts\python.exe runtime\run.py --mode credentials --set ANTHROPIC_API_KEY`（不回显输入）；`--delete NAME` 删除；不带参数列出各 Key 的来源。

**Anthropic 适配器（`providers/anthropic.py`）**
- 使用官方 `anthropic` SDK（2.8，requirements 新增），不手写 HTTP；SDK 自带对 408 / 409 / 429 / 5xx 与连接错误的指数退避重试。
- 循环内部仍用 OpenAI 消息格式，适配器双向转换：system → 顶层 `system`；`tool_calls` → `tool_use`；连续的工具结果合并为一条 user 消息中的多个 `tool_result`（失败结果标 `is_error`）。
- 返回给循环的 assistant 消息附带响应原始内容块（`anthropic_content`），下一轮原样回传——思考块必须原样回传。其他适配器发送前剥离这个字段，因此**同一会话可以中途切换 Provider**（已测）。
- 默认型号 `claude-opus-5-5`（环境变量 `ANTHROPIC_MODEL` 可改）；思考用模型默认的自适应；`effort` 取自档案（默认 `medium`）；自动提示缓存；非流式请求 `max_tokens` 上限 16000。
- 默认开启服务端拒绝回退（`fallbacks: "default"`，beta `server-side-fallback-2026-07-01`）：模型拒绝时由服务端改用回退模型继续。可在 overrides 中设 `{"anthropic": {"options": {"refusal_fallback": false}}}` 关闭。整条链都拒绝时，循环停止并在 Dock 显示拒绝类别，不会静默。

**OpenAI 兼容适配器的改动**：Key 改走凭据模块；发送前只保留 Chat Completions 认识的字段；请求带上档案中的 `max_tokens`；返回 `finish_reason`；可注入 transport 以便离线测试。

**测试：** 新增 `tests/runtime/test_providers.py` 21 项，全部离线：档案分层与容错、凭据（环境变量优先、Windows 凭据库真实读写删除、读取后脱敏）、消息与工具双向转换、思考块原样回传、请求形状（头、beta、effort、缓存、回退）、429 / 529 重试后成功、400 不重试且错误中无 Key、缺 Key 时不发请求、OpenAI 兼容端剥离私有字段；端到端：Runtime + Mock Editor + Anthropic 适配器（SDK 对接 MockTransport 回放）完成一次问答；会话中途从 Fake 切到 Anthropic 后历史正确转换。全部 139 项通过；回归：M0 往返通过、生命周期 10/10、DeepSeek 评测 5/5（输入 token 约 3.4 万，与之前持平）。

**过程中发现：** SDK 2.x 用 `Authorization: Bearer` 而不是 `x-api-key` 发送 Key，beta 请求也不再在 URL 上加 `?beta=true`。测试按实际行为修正；日志脱敏规则本来就覆盖 Bearer。

**尚未验证：** Anthropic 没有真实调用过（无 Key）。有 Key 后需要实测：工具调用、思考块回传、提示缓存命中、拒绝回退，并把结果写入 measured 档案。

### 4.4 Dock：流式输出、模型选择、取消（2026-11-12）

![Dock 截图](dock_screenshot.png)

（截图由 `scripts/m1_dock.ps1 -Gui` 自动生成；对话内容来自 Fake Provider 脚本。）

**Dock（`dock.gd`，G1-4）**
- 顶部：连接状态；模型下拉框（标注云端 / 本地；不可用的项置灰，悬停显示原因；云端项提示“问题与相关工程内容会发送到该服务”）；“新对话”。
- 中部：对话记录。模型输出按纯文本显示（`[` 转义），不会被当成 BBCode 解析。工具调用显示为一行“· 查看 script.read ok”，结束时显示 token 用量。
- 底部：输入框、发送、取消。回答进行中禁止再发送、禁止切换模型；断线时整体禁用，重连后恢复。
- 同一对话中的追问自动带上会话 ID；“新对话”清空会话 ID。
- 模型选择保存在编辑器设置 `godotforge/provider/selected`，重连或重启后自动恢复（模型可用时）。Runtime 侧也按编辑器实例记住选择，重连不丢。

**Runtime**
- 三个适配器都支持流式（`on_text` 回调）：OpenAI 兼容端解析 SSE 并按序号拼接工具调用片段，请求带 `include_usage`；Anthropic 用 SDK 的 `messages.stream()`，流式请求的 `max_tokens` 上限 64000，工具开启 `eager_input_streaming`；Fake 可按脚本分块并延迟。
- `TextStream` 把文本片段合并成 `text_delta` 事件（每 48 字或 80ms 一次），既保持流畅又不会每个字一条持久化事件；最终回复比已流出的多出的部分（如截断、拒绝说明）会补发。
- 新事件：`tool_finished`（工具名 + 结果）、`budget`（token 用量，含缓存命中）。
- 因长度上限被截断的回合里的工具调用**不执行**，并为每个调用补上错误结果，保证历史合法。
- 取消：已显示的文字保留；该回合的问题和已显示的部分回答写入会话历史（标注“回答被开发者取消”），未完成的工具往来丢弃，追问时上下文连贯。

**测试**
- `scripts/m1_dock.ps1 [-Gui]`：在真实编辑器中驱动 Dock（Runtime 用 Fake Provider），16 项检查全部通过，无头与窗口模式各一次：连接与模型列表、发送、运行状态、流式多段、工具行、BBCode 不被解析、追问同一会话、流式中取消、部分回答保留、取消后无新文本、从下拉框切换模型、设置保存、下拉框与 Runtime 一致、新对话。测试结束恢复开发者原有的设置。
- Dock 测试的全部流量录制为 `tests/contract/recordings/m1_dock.jsonl`，由合同测试逐条按 Schema 校验（真实 GDScript 端发出的 provider.* 与 task.cancel）。
- 新增 `tests/runtime/test_streaming.py` 12 项：合并不丢字、多段回答与工具/用量事件、流式中取消、截断的工具调用不执行、模型选择跨重连保留、Anthropic 流式请求形状与 SSE 重组（含思考块签名）、OpenAI 兼容流式拼接工具调用、流式 HTTP 错误、以及下面两个回归。
- 全部 151 项通过；回归：M0 往返（平均 7.8 ms）、生命周期 10/10、编辑器行为全部通过、DeepSeek 评测 5/5（现在走流式，输入 token 约 3.2 万）。

**过程中发现并修正的问题**
1. 会话被取消且尚无消息时，再次追问会因重复创建会话触发数据库唯一约束错误，请求得不到应答。改为按会话是否存在判断。
2. 由环境变量创建的 Fake Provider 每次查找都重新构造，脚本从头开始（Dock 测试发现）。改为缓存单例。
3. **检查本地模型是否可达的 TCP 探测在 Runtime 事件循环上同步执行**：Windows 上连接被拒也要等满 0.3s 超时，期间所有消息停顿。Dock 连接时会请求模型列表，因此 M0 往返的首个请求从约 30ms 变成 320ms（回归测试发现）。可用性检查改到线程中执行，并加了回归测试。
4. Windows PowerShell 5.1 把不带 BOM 的 UTF-8 脚本当成 ANSI 读取，脚本里的中文导致解析失败。测试数据移到 `tests/fixtures/m1_dock_fake_script.json`，脚本保持纯 ASCII。

**尚未验证：** 真实模型的流式输出只验证了 DeepSeek（评测）；Anthropic 与本地模型的流式要等有 Key 和第 7 步本地实测。Dock 的交互是脚本驱动的，还没有人工试用。

### 4.5 IndexScanner：工程扫描与哈希（2026-11-12）

**Rust EditorHost（`editor_host/src/scan.rs`、`lib.rs`，G1-5）**
- `GfIndexScanner` 在工作线程中扫描，主线程每帧取一批结果，不阻塞编辑器。每个文件记录路径、大小、修改时间、SHA-256（64KB 流式读取）、uid、依赖摘要。
- 依赖摘要：`.tscn` / `.tres` 的 `ext_resource`（有 path 用 path，只有 uid 时记 uid）；`.gd` / `.gdshader` / `project.godot` 里的 `res://` 字符串字面量（含自动加载的 `*res://` 写法）。只解析 4MB 以内的文本文件，更大的文件只算 Hash。脚本的 uid 从同名 `.uid` 文件读取。
- 增量扫描不依赖文件系统信号是否完整（M0 发现这类信号可能合并或丢失）：重新遍历一遍，大小和修改时间都没变的文件直接复用缓存的 Hash，只重算变化的文件，并报告删除的文件。文件系统信号只用来触发扫描（防抖 1 秒）。
- 不索引：隐藏目录（`.godot`、`.git` 等）、`.import` / `.uid` 元数据、符号链接与 junction（不跟随到工程外）、疑似凭据或私钥的文件（`.env*`、`*.pem`、`*.key`、`id_rsa*` 等，连路径都不记录）。文件名含 `..` 的文件按协议规则不索引，只计数。
- 取消：插件卸载时停止扫描；被取消的扫描结果整批丢弃。

**协议（2.2.0，兼容新增）**
- 新通知 `index.update`（编辑器 → Runtime）：每批最多 200 个文件；最后一批带删除列表、revision、扫描统计。插件把 Rust 生成的 JSON 原样转发（`notify_raw`），不经过 GDScript 解析，避免整数变成浮点数（M0 教训）。
- revision = 按路径排序的 (路径, SHA-256) 的 SHA-256 前 16 位；Rust 与 Runtime 各算一遍，实测一致。
- 新工具 `project.index`（只读，问答模式可用）：按目录、扩展名筛选，或查找引用了某个文件的场景 / 脚本 / 资源；uid 引用解析成路径。**这是第一个在 Runtime 内执行的工具**（注册表 `executor: runtime`），不经过编辑器。

**Runtime**
- 索引存在每个工程的 SQLite 中（`storage/index.py`）。全量扫描按“代”替换，最后一批删除旧代的行，因此中途断开的扫描留下的残余会在下一次完整扫描时清掉；增量扫描只更新变化与删除。
- 来自编辑器的批次先按 Schema 校验，不合法的整批丢弃并记日志。

**插件**：每次连接后做一次全量扫描（Rust 侧有缓存时不重算 Hash）；之后文件变化触发增量扫描；断线期间的结果作废，重连后重新全量。状态栏显示“索引 N 个文件”；扩展没加载时显示“工程索引不可用”，其他功能照常。

**性能**：开发工程 35 个文件、约 50MB（含 DLL）全量 47ms；合成的 1000 个资源文件全量 124ms、无变化的增量 27ms（目标：1000 个资源以内 ≤ 30 秒）。

**测试**
- Rust 单元测试 8 项（`cargo test`）：全量记录与依赖、增量只报告变化且复用 Hash、缓存后全量不重算、取消、非法文件名、敏感文件名、字面量解析边界、1000 文件性能。
- `tests/runtime/test_index.py` 11 项：分批全量与 revision、与 Rust 相同的 revision 公式、增量与删除、中断的全量扫描被清理、revision 不一致被记录、筛选与 uid 解析、前缀按字面匹配、Schema 拒绝坏批次、Runtime 丢弃坏批次、模型调用 `project.index` 不经过编辑器、未扫描时的结果。
- M0 往返在真实编辑器中新增 3 步：收到全量扫描；保存场景后由增量扫描重算该文件（Hash 与磁盘一致）；`project.index` 查到正确的引用（`ipc_client.gd` 被 `plugin.gd` 引用、`plugin.cfg` 被 `project.godot` 引用），且两侧 revision 一致。真实流量中的 `index.update` 由合同测试逐条校验。
- 全部 166 项通过；回归：生命周期 10/10、编辑器行为全部通过、Dock 16/16、DeepSeek 评测 5/5。

**过程中发现并修正的问题**
1. **扫描在遍历目录阶段被取消时，文件列表不完整，但没有被当作取消处理，结果把所有文件报告为“已删除”**，会清空索引。Rust 单元测试发现，已修正。
2. `demo.py` 是 CRLF 换行（早先从 git 恢复过），基于 LF 文本的替换没有生效，往返测试里看不到新步骤才发现。已统一为 LF；仓库里还有一些 Schema 文件是 CRLF，内容不受影响。

**代价与局限**
- 模型多了一个工具：DeepSeek 评测（执行模式）输入 token 从约 3.2 万升到约 3.7 万。
- 依赖摘要是文本级的：GDScript 中拼接出来的路径、`load()` 变量参数找不到；注释里的 `res://` 字面量会被算进去。
- 还没有在大型真实工程上测过性能；EditorHost 加载失败时的降级（状态栏提示）没有自动化测试。

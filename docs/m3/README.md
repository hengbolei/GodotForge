# M3 协作式 Agent：执行模式

| 项目 | 内容 |
|---|---|
| 里程碑 | M3（[ROADMAP](../ROADMAP.md)） |
| 状态 | 进行中 |
| 开始日期 | 2026-11-12 |

## 1. 目标与退出标准

目标：多步执行，关键点询问，自主度可配置。退出标准（摘自 ROADMAP）：

- [ ] 执行三步以上的功能时，先确认计划，并至少在一个设计决策点询问（S-03）。
- [ ] ask 级操作无法被绕过（策略表驱动测试 + 集成用例）。
- [ ] 开发者在步骤之间修改相关文件后，agent 识别并重新规划，不覆盖修改（S-04）。
- [ ] 等待回答期间重启编辑器或 Runtime，恢复后可以继续。
- [ ] 评测集 v2 上首次给出漏问率与多问率数据。

## 2. 开始时的决定

| 决定 | 内容 |
|---|---|
| 计划内的修改 | **每步先看再应用**（DESIGN 4.4 的默认值）：计划确认后，每一步仍以修改组卡片展示 diff，开发者点“应用”后才生效。可在自主度设置里按类别改为自动 |
| `project.godot` 工具 | **放进 M3**：`input.configure`、`project_setting.set` 由策略引擎按 CP-IMPACT 管理（默认询问） |
| 评测中的开发者 | **脚本化规则**：计划一律确认；标注的询问点给固定答案；未标注的提问给中性回答并计为“多问”。确定、可重复、不产生额外费用 |
| 编辑器侧实现 | 继续 GDScript（ADR-0005 的结论沿用到 M3；M4 按性能数据再评估） |

## 3. 设计要点

**执行模式的流程**

```text
开发者提问（执行模式）
 → 模型读取工程；需求有歧义或有设计取舍时调用 ask_developer → Dock 显示问题卡片，会话等待
 → 模型调用 plan.propose（步骤、涉及的文件 / 场景、验收条件）
 → CP-PLAN（强制）：Dock 显示计划，开发者确认 / 修改意见 / 拒绝；未确认前任何修改工具都被策略引擎拒绝
 → 按步骤执行：每一步的修改组成一个修改组
     · 策略引擎逐个判定：Schema → 模式 → 权限 → 路径 → 计划范围（CP-SCOPE，强制）→ 自主度 → 预算
     · ask：显示修改组卡片（沿用 M2 的审查界面），应用 / 拒绝 / 跳过 / 我自己改
     · auto：直接应用，卡片显示结果，可撤销
 → 每一步开始前比较该步读过的文件的 Hash：开发者改过 → 重新读取并告知模型，必要时重新规划（S-04）
 → 应用后由语言服务验证（M2）；全部步骤完成后总结
```

**硬性规则**（任何配置都不能放宽）：CP-PLAN、CP-SCOPE、CP-EGRESS。有效策略 = 内置硬性规则 ⊓ 项目级 `godotforge.toml` ⊓ 用户级配置，取更严格者（never > ask > auto）。修改自主度是控制面操作，只能来自 UI。

**等待不超时、可恢复**：问题、计划、待审查的步骤都持久化；等待期间重启编辑器或 Runtime，恢复后 Dock 重新显示同一张卡片，回答后会话继续。

## 4. 工作计划（按执行顺序）

| 顺序 | 工作项 | 内容 | 状态 |
|---|---|---|---|
| 1 | I3-1、I3-2 | 协议：`plan.propose`、`ask_developer` 工具；计划确认与问题回答消息；步骤“跳过”；`policy.*`（自主度）；等待状态的恢复；`input.configure`、`project_setting.set` 的 Schema | 已完成（见 5.1） |
| 2 | A3-2 | PolicyEngine v1：判定流水线、关键点、自主度、配置合并（`godotforge.toml` + 用户级）；表驱动测试（风险类别 × 级别 × 模式 × 是否在计划内） | 未开始 |
| 3 | A3-1 | AgentLoop v1：执行模式、计划与步骤状态机、`ask_developer` 等待、按步骤的修改组、计划范围检查 | 未开始 |
| 4 | G3-1、G3-3 | Dock：问题卡片、计划确认视图、模式选择加入“执行”；自主度设置界面（项目级 / 用户级） | 未开始 |
| 5 | G3-2 | 步骤操作（跳过）与开发者修改检测（S-04）；编辑器侧 `input.configure`、`project_setting.set` | 未开始 |
| 6 | A3-3 | 会话持久化与恢复（等待期间重启编辑器 / Runtime）；项目记忆 `GODOTFORGE.md`；PromptBuilder | 未开始 |
| 7 | P3-1 | 评测集 v2：执行类任务，标注应询问点，脚本化开发者；漏问率与多问率；云端与本地模型实测 | 未开始 |
| 8 | I | CI 更新；退出标准验收（S-03、S-04 实测，重启恢复，策略不可绕过） | 未开始 |

## 5. 记录

### 5.1 协议：计划、提问、步骤跳过、自主度、`project.godot` 工具（2026-11-12，协议 2.6.0）

说明见 [PROTOCOL.md](../design/PROTOCOL.md) 5.5；权威定义在 `schemas/v2/`。

**模型工具（4 个，先登记为 `available: false`，在实现它们的步骤中开放）**
- `plan.propose`、`ask_developer`：只在执行模式提供，由 Runtime 执行、不经过编辑器；工具结果就是开发者的决定（确认 / 要求调整 / 拒绝；选项或自由文本）。`ask_developer` 只能标注 `CP-DECISION` / `CP-CLARIFY`。
- `input.configure`、`project_setting.set`：风险类别 `modify_project_godot`。`project_setting.set` 在 Schema 层面就不接受 `autoload/*`、`input/*`、`editor_plugins/*`。

**消息**
- Runtime → 编辑器：`plan.proposed`、`plan.state`、`ask.question`、`ask.state`。
- 编辑器 → Runtime（全部是控制面，必须带 UI 来源）：`plan.confirm`、`plan.revise`（必须带反馈）、`plan.reject`、`ask.answer`（选项与自由文本至少一项）、`step.skip`。
- `step.proposed` 增加 `plan_id`、`plan_step`、`policy`（`ask` / `auto`，以及 CP-SCOPE / CP-IMPACT 的原因）；步骤状态增加 `SKIPPED`。
- `policy.get` / `policy.update` 增加自主度：10 个类别（与 DESIGN 4.4 一致）× `auto` / `ask` / `never`，分项目级与用户级，结果给出有效值与硬性关键点。
- diff 增加两种：`input_action`、`project_setting`。

**与原设想的不同**
- 不设 `task.set_mode`：模式本来就随每次 `task.start` 传递，追问时可以换模式，单独的消息没有用处。
- 等待期间的恢复不新增方法：编辑器重连后 Runtime 原样重发仍在等待的那条通知（同一个 id）。

**测试**：夹具新增 59 例（共 135 例）；新增 `tests/runtime/test_protocol_m3.py` 8 项——版本一致；新工具已登记但未开放、模型调用时得到“未知工具”且不到达编辑器；开发者的决定都是控制面方法、注册表里没有对应的模型工具；自主度类别覆盖每个模型可见工具的风险类别；`ask_developer` 不能冒用策略引擎的关键点；检查器接受一段完整的“提问 → 调整计划 → 确认 → 跳过步骤”流量，并能发现 4 种违规（模型自己回答、Runtime 自己确认计划、调整不带反馈、非法状态）；5 个新的控制面方法没有 UI 来源时被 Runtime 拒绝（来源检查由注册表驱动，在处理代码写出来之前就生效）。

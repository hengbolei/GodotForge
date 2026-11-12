# ADR-0005：M2 期间编辑器侧修改执行保留在 GDScript

| 项目 | 内容 |
|---|---|
| 状态 | 已接受（M2 开始，2026-11-12，开发者确认） |
| 关联 | ROADMAP G2-1~G2-4；GODOT.md 第 4.1、4.4–4.6 节；ADR-0001、ADR-0004 |

## 背景

GODOT.md 把 ToolExecutor、UndoIntegration、ScriptBufferBridge、FileOps、DiffModel 设计为 Rust EditorHost 的模块。M0 / M1 中工具执行一直在 GDScript 插件层，Undo 集成（`EditorUndoRedoManager`、真实 Ctrl+Z）与脚本缓冲区修改（`CodeEdit` 复合编辑）都在 GDScript 中验证过；单次工具往返约 8ms。

## 决策

M2 期间，所有调用编辑器 API 的修改执行（ToolExecutor 队列与每帧预算、Undo 组、脚本缓冲区、文件操作、实际 diff 的采集）保留在 GDScript 插件层。提案 diff（文本 diff 与结构化 diff）在 Runtime 用 Python 计算。Rust EditorHost 继续只承担工程索引。

## 理由

- 修改执行几乎全部是编辑器 API 调用，GDScript 是最直接的调用方式，行为已在锁定版本上验证；在 Rust 中重写不改变能力，只增加工作量与风险。
- M2 的价值在审查与撤销体验；执行层的性能不是瓶颈（模型调用是秒级）。
- 协议由 `schemas/v2` 与合同测试约束，执行层日后迁移只换实现，不改协议；GDScript 静态检查与编辑器集成测试已进入 CI。

## 代价

- GDScript 没有编译期类型系统的全部保证，依赖 CI 中的 `--check-only` 与真实编辑器测试兜底。
- 大型文本 diff 若需要在编辑器侧计算，会占用主线程；因此 diff 统一在 Runtime 计算，编辑器只回报前后内容的 Hash 与必要的文本。

## 何时迁移

出现以下任一情况时评估迁移到 Rust，并更新本 ADR：
- 修改执行在主线程超过每帧 4ms 预算且无法通过分帧解决；
- M4 的批量事务需要在编辑器进程中处理大量文件；
- 需要 GDScript 无法访问的引擎接口。

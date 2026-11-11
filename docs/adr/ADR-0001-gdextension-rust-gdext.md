# ADR-0001：EditorHost 使用 Rust（godot-rust/gdext）

| 项目 | 内容 |
|---|---|
| 状态 | 已接受（M0，2026-11-11） |
| 关联 | DESIGN O-02；ROADMAP G0-2；GODOT.md 第 6 节 |

## 背景

EditorHost 是 Godot 侧的原生核心（GDExtension），候选为 godot-cpp（C++）与 godot-rust/gdext（Rust）。ROADMAP G0-2 原计划两者各做原型对比。

## 决策

采用 **Rust + gdext**。M0 只做 gdext 原型，不做 godot-cpp 对比原型（负责人决定，G0-2 记为“已调整”）。

## 依据（M0 实测）

| 项 | 结果 |
|---|---|
| 工具链 | rustc / cargo 1.99.1，`x86_64-pc-windows-gnu`（无需 Visual Studio） |
| 绑定 | `godot` crate 0.5.5，feature `api-4-7`，与锁定的 Godot 4.7.2 对应 |
| 构建 | 冷启动 release 构建 103 秒；增量构建秒级 |
| 加载 | `.gdextension` 使用 `windows.editor.x86_64` 键，仅编辑器加载，4.7.2 编辑器加载成功 |
| 调用 | GDScript 可实例化 `GfEditorHost`；Rust 内可调用 `EditorInterface` |
| 性能样本 | 对 18 个文件（含 24MB DLL）计算 SHA-256：Rust 48ms，GDScript 170ms |

## 代价与后续

- 编辑器开发者需要安装 Rust 工具链；CI 需要 Rust 构建步骤。
- GNU 目标用于 M0 原型；发布构建是否改用 MSVC 目标，在 M8 前评估（体积、调试符号、与 Windows 生态兼容性）。
- 当前 DLL 24MB（未裁剪），发布前启用 strip / LTO 后重新测量。
- 若 Runtime 后续也改用 Rust，可共享协议类型（AGENT.md 第 11 节）。

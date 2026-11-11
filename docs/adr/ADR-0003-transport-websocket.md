# ADR-0003：编辑器与 Runtime 之间使用 loopback WebSocket

| 项目 | 内容 |
|---|---|
| 状态 | 已接受（M0，2026-11-11） |
| 关联 | DESIGN O-04；ROADMAP I0-1；PROTOCOL.md 第 2 节 |

## 决策

Runtime 在 `127.0.0.1` 随机端口监听 WebSocket；EditorHost 通过发现文件取得端口与 token 后连接；消息为 JSON-RPC 2.0 信封。不采用命名管道。

## 依据

- Godot 内置 `WebSocketPeer`，M0 原型中纯 GDScript 即可完成连接、握手与双向请求，无需额外依赖。
- Python 侧 `websockets` 库成熟；双向请求、通知、流式事件都能自然表达。
- M0 实测：14 项往返检查全部通过，平均往返约 8ms。

## M0 中的简化（M1 修正）

- 发现文件为单一的 `%LOCALAPPDATA%/GodotForge/runtime/discovery.json`，尚未按编辑器实例区分；文件权限沿用用户目录默认 ACL。
- Runtime 由测试脚本启动，插件尚未实现 RuntimeLauncher。
- 消息 ID 使用字符串（`r1`、`e1`），以避免 GDScript JSON 解析把整数转成浮点数导致匹配失败。该约定写入 Schema。

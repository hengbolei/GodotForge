# schemas/v2

GodotForge 编辑器 ↔ Runtime 协议的权威定义（JSON Schema Draft 2020-12）。说明文档见 [docs/design/PROTOCOL.md](../../docs/design/PROTOCOL.md)；两者冲突时以这里为准。

| 文件 | 内容 |
|---|---|
| `registry.json` | 方法与工具注册表：方向、是否控制面、风险类别、执行位置、模型是否可见，以及各自的 Schema 文件 |
| `common.json` | 公共定义：消息 ID、epoch、路径、节点名、错误码、带类型的值（`TypedValueIn` / `TypedValueOut`）、工具结果基础字段 |
| `envelope.json` | JSON-RPC 信封：请求、响应、通知、错误对象 |
| `probe.json` | 调试探针与编辑器之间的消息（M6） |
| `methods/` | 每个方法的 `params` / `result` |
| `tools/` | 每个工具的 `args` / `result` |

## 约定

- `$id` 使用保留域名 `godotforge.invalid`，只作标识，不可访问；文件之间用相对路径引用。
- 消息 ID 一律是字符串（GDScript 的 JSON 解析会把整数变成浮点数）。
- 工具参数与结果都拒绝未知字段（`additionalProperties` / `unevaluatedProperties` 为 false）。
- 工具结果至少包含 `new_epoch`。
- 当前协议版本 `2.17.0`（`registry.json` 的 `protocol_version`）。各版本新增内容见 PROTOCOL 第 9 节。
- **1.0 冻结**（M10）：发布时的副本在 [`../frozen/`](../frozen/README.md)。之后的修改只能是兼容的增加，由 `scripts/schema_compat.py` 检查（PROTOCOL 第 9 节）。
- Alpha 起同一主版本（2.x）内不做破坏性变更。`registry.json` 的 `features` 列出每个功能及引入它的次版本，编辑器与 Runtime 次版本不同时按功能协商（PROTOCOL 第 9 节）。
- `debug.*` 工具与 `m0.done` 只用于测试：只在测试运行（`GODOTFORGE_TEST_TOOLS=1`）中可用，其他时候被拒绝。

## 谁在用

- Runtime：`runtime/godotforge_runtime/schemas.py` 从注册表生成模型可见的工具清单，并在调用编辑器前校验参数。
- 合同测试：`tests/contract/` 校验夹具，以及录制的真实流量（`tests/contract/recordings/`）中每一条消息。
- Godot 侧：GDScript 没有 JSON Schema 校验器，由合同测试通过录制流量检查 Godot 侧发出的消息；ToolExecutor 另做类型与路径检查，作为纵深防御。

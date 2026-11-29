# schemas/frozen

已发布协议版本的 Schema 副本，作为兼容性检查的基线（M10，I10-1；规则见 [PROTOCOL.md](../../docs/design/PROTOCOL.md) 第 9 节）。

| 目录 | 内容 |
|---|---|
| `2.17.0/` | 1.0 冻结时的 `schemas/v2`（2026-11-29） |

- **不要修改这里的文件**：它们记录的是已经发布的协议。`tests/runtime/test_schema_compat_m10.py` 检查它们与登记的 Hash 一致。
- `scripts/schema_compat.py` 拿当前的 `schemas/v2` 与最新的基线比较，CI 中每次都跑。
  - 同一主版本内只允许增加：新文件，新的方法、工具或功能，新的可选字段，新的枚举值，新的 oneOf / anyOf 分支。每一项都要登记为功能，并按功能门控。
  - 其余改变线上格式的修改都算破坏性变更，检查失败。
  - Schema 有任何实质改动时，协议的次版本必须高于基线。
- **发布一个新的协议版本时**：把当时的 `schemas/v2` 复制为 `frozen/<版本>/`，并在测试中登记它的 Hash。之后的检查以它为基线。

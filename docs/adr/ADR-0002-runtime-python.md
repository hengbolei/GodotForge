# ADR-0002：Agent Runtime 使用 Python

| 项目 | 内容 |
|---|---|
| 状态 | 已接受（M0，2026-11-11） |
| 关联 | DESIGN O-03；ROADMAP A0-1；AGENT.md 第 11 节 |

## 决策

Agent Runtime 使用 **Python 3.12**，异步框架为 asyncio；依赖锁定在 `runtime/requirements.txt`（M0：`websockets` 15.0.1、`httpx` 0.28.1）。

## 依据

- LLM 相关生态最完整，开发速度最快；本机已有 Python 3.12.10。
- M0 原型中，Runtime 与编辑器的单次工具往返平均约 8ms（14 项检查，见 `docs/m0/roundtrip_report.json`），协议开销不构成瓶颈。

## 代价与后续

- 分发需要打包解释器（嵌入式 Python 或冻结为可执行文件），在 M8 安装器工作项中解决。
- 与 Rust 的 EditorHost 不能共享协议类型；以 `schemas/v2/` 为单一来源，两侧由合同测试保证一致。

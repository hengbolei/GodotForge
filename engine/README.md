# engine/

固定版本的 Godot 引擎，供开发、测试与验证使用。

- `bin/`：官方 Godot 二进制的本地副本（不提交到仓库）。版本与 SHA-256 记录在根目录 `toolchain.lock.json`。
- 当前锁定版本：**Godot 4.7.2 stable**（`4.7.2.stable.official.ed1daf0bf`），Windows x86_64。

## 获取

将官方 `Godot_v4.7.2-stable_win64.exe` 与 `Godot_v4.7.2-stable_win64_console.exe` 放入 `engine/bin/`，并核对 `toolchain.lock.json` 中的 SHA-256。

## 后续（M11）

- `custom_modules/`：树外引擎模块。
- `patches/`：基于上游稳定 tag 的最小核心补丁。

当前未修改引擎源码。

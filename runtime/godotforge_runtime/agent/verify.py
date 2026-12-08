"""Checking scripts with the editor's GDScript language server (ROADMAP A2-3).

Used by the lsp.diagnostics tool and after a change group is applied (StepService): every script
the group edited or created is checked before and after, so the developer and the model see
whether errors went away or new ones appeared. If the language server cannot be reached the
result says "not verified"; it never claims a script is clean without a check."""

from __future__ import annotations

from ..i18n import tr
from ..lsp import LspUnavailable, client_for

MAX_DIAGNOSTICS = 50


def lsp_client(conn):
    hello = getattr(conn, "hello", None) or {}
    root = (hello.get("project") or {}).get("root")
    port = (hello.get("language_server") or {}).get("port")
    if not root or not port:
        raise LspUnavailable(tr("编辑器没有报告 GDScript 语言服务的端口"))
    return client_for(root, port)


async def diagnose(conn, path: str, text: str) -> dict:
    """{available, error_count, warning_count, diagnostics, truncated} or {available: False, message}."""
    try:
        found = await lsp_client(conn).diagnostics(path, text)
    except LspUnavailable as e:
        return {"available": False, "message": str(e)[:2000]}
    # Godot reports some problems twice at the same position in different wording (M2 step 6, e.g.
    # 'Cannot assign a value of type "String" as "int"' and '... to variable "x" with specified type
    # int'): one per position and severity
    seen, unique = set(), []
    for d in sorted(found, key=lambda d: (d["severity"] != "error", d["line"], d["column"])):
        key = (d["line"], d["column"], d["severity"])
        if key not in seen:
            seen.add(key)
            unique.append(d)
    errors = [d for d in unique if d["severity"] == "error"]
    return {"available": True, "error_count": len(errors),
            "warning_count": sum(1 for d in unique if d["severity"] == "warning"),
            "diagnostics": unique[:MAX_DIAGNOSTICS], "truncated": len(unique) > MAX_DIAGNOSTICS}


async def verify_scripts(conn, before: dict[str, str | None], after: dict[str, str]) -> dict:
    """Verification for the step: before[path] is the text before applying (None for a new file)."""
    scripts = []
    for path, text in after.items():
        if not path.endswith(".gd"):
            continue
        post = await diagnose(conn, path, text)
        if not post["available"]:
            return {"available": False, "message": post["message"], "scripts": []}
        prior = None
        if before.get(path) is not None:
            pre = await diagnose(conn, path, before[path])
            prior = pre.get("error_count") if pre["available"] else None
        scripts.append({"path": path, "errors_before": prior, "errors_after": post["error_count"],
                        "warnings_after": post["warning_count"],
                        "diagnostics": [d for d in post["diagnostics"] if d["severity"] == "error"][:20]})
    if not scripts:
        return {"available": True, "scripts": [], "message": tr("这组修改没有涉及 GDScript 脚本")}
    return {"available": True, "scripts": scripts}


def describe(v: dict | None) -> str:
    """One line for the session history / the Dock."""
    if not v:
        return ""
    if not v["available"]:
        return tr("未能验证（{0}）", v.get('message', tr('语言服务不可用')))
    if not v["scripts"]:
        return v.get("message", "")
    parts = []
    for s in v["scripts"]:
        before = tr("新文件") if s["errors_before"] is None else tr("应用前 {0} 个错误", s['errors_before'])
        line = tr("{0}：{1}，应用后 {2} 个错误", s['path'], before, s['errors_after'])
        if s["diagnostics"]:
            d = s["diagnostics"][0]
            line += tr("（第 {0} 行：{1}）", d['line'], d['message'])
        parts.append(line)
    return tr("验证：") + tr("；").join(parts)

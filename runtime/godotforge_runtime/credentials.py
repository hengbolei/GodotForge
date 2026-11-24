"""API keys: environment variable first, then the operating-system credential store.

Windows: Credential Manager, generic credential "GodotForge:<NAME>" (e.g. GodotForge:ANTHROPIC_API_KEY),
via advapi32 CredReadW / CredWriteW / CredDeleteW.
macOS (M9): the login keychain, generic password service "GodotForge", account <NAME>, via /usr/bin/security.
Linux (M9): the Secret Service (GNOME Keyring, KWallet ...), attributes service=GodotForge account=<NAME>, via
secret-tool (libsecret); without it, or without a session bus, there is no store and keys come from the environment.
On macOS and Linux the value goes to the tool on standard input, never as an argument (arguments are visible to
other processes).

Rules (DESIGN 11.3, AGENT.md 6.4):
- a key is read only when a request is about to be sent, and is registered with the log redactor;
- keys are never written to files, logs, protocol messages, or the SQLite store;
- `source()` / `has()` tell the UI *where* a key comes from, never its value."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from pathlib import Path

from . import logs

TARGET_PREFIX = "GodotForge:"
# GODOTFORGE_CREDENTIAL_STORE=memory: an in-process store instead of the OS one, for automated tests (M8) - they
# never touch the developer's Credential Manager. Values live only as long as the process.
_MEMORY: dict[str, str] = {}


def _memory() -> bool:
    return os.environ.get("GODOTFORGE_CREDENTIAL_STORE") == "memory"

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _CredReadW = _advapi.CredReadW
    _CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    _CredReadW.restype = wintypes.BOOL
    _CredWriteW = _advapi.CredWriteW
    _CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    _CredWriteW.restype = wintypes.BOOL
    _CredDeleteW = _advapi.CredDeleteW
    _CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _CredDeleteW.restype = wintypes.BOOL
    _CredFree = _advapi.CredFree
    _CredFree.argtypes = [ctypes.c_void_p]
    _CredFree.restype = None


class CredentialStoreError(RuntimeError):
    pass


SERVICE = "GodotForge"
SECURITY = "/usr/bin/security"


def _backend() -> str | None:
    if _memory():
        return "memory"
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "keychain" if os.path.exists(SECURITY) else None
    # the Secret Service is reached over the user's session bus
    if shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return "secret_service"
    return None


def _run(argv: list[str], stdin: str | None = None) -> tuple[int, str]:
    """A credential tool (security / secret-tool), output captured; replaced in tests."""
    try:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CredentialStoreError(f"{Path(argv[0]).name}: {type(e).__name__}") from None
    return r.returncode, r.stdout


def store_available() -> bool:
    return _backend() is not None


def _target(name: str) -> str:
    if not name or not name.replace("_", "").isalnum():
        raise ValueError("credential names are letters, digits and underscores")
    return TARGET_PREFIX + name


def _store_read(name: str) -> str | None:
    b = _backend()
    if b == "memory":
        return _MEMORY.get(_target(name))
    if b is None:
        return None
    if b == "keychain":
        _target(name)
        code, out = _run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", name, "-w"])
        if code == 44:                                    # errSecItemNotFound
            return None
        if code != 0:
            raise CredentialStoreError(f"security find-generic-password failed ({code})")
        return out.rstrip("\n") or None
    if b == "secret_service":
        _target(name)
        code, out = _run(["secret-tool", "lookup", "service", SERVICE, "account", name])
        if code != 0:                                     # 1: not found
            return None
        return out.rstrip("\n") or None
    ptr = ctypes.POINTER(_CREDENTIAL)()
    if not _CredReadW(_target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise CredentialStoreError(f"CredReadW failed ({err})")
    try:
        cred = ptr.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return blob.decode("utf-16-le")
    finally:
        _CredFree(ptr)


def store_write(name: str, value: str) -> None:
    """Save a key in the OS credential store (the first-run wizard via provider.set_key, M8; the setup CLI)."""
    b = _backend()
    if b is None:
        raise CredentialStoreError("no OS credential store on this platform")
    if not value:
        raise ValueError("empty credential")
    if b == "memory":
        _MEMORY[_target(name)] = value
        return
    if b in ("keychain", "secret_service") and any(c in value for c in '"\\\n\r'):
        raise ValueError("a key with quotes, backslashes or line breaks cannot be stored")
    if b == "keychain":
        _target(name)
        # security -i reads commands from standard input: the value never appears in an argument list
        cmd = f'add-generic-password -U -s {SERVICE} -a {name} -l "{TARGET_PREFIX}{name}" -w "{value}"\n'
        code, _ = _run([SECURITY, "-i"], cmd)
        # interactive mode may report a failed command only in its output: read the item back
        if code != 0 or _store_read(name) != value:
            raise CredentialStoreError(f"security add-generic-password failed ({code})")
        return
    if b == "secret_service":
        _target(name)
        code, _ = _run(["secret-tool", "store", "--label", TARGET_PREFIX + name, "service", SERVICE, "account", name], value)
        if code != 0:
            raise CredentialStoreError(f"secret-tool store failed ({code})")
        return
    data = value.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    cred = _CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = _target(name)
    cred.Comment = "GodotForge AI Engine"
    cred.CredentialBlobSize = len(data)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = "godotforge"
    if not _CredWriteW(ctypes.byref(cred), 0):
        raise CredentialStoreError(f"CredWriteW failed ({ctypes.get_last_error()})")


def store_delete(name: str) -> bool:
    b = _backend()
    if b == "memory":
        return _MEMORY.pop(_target(name), None) is not None
    if b is None:
        return False
    if b == "keychain":
        _target(name)
        code, _ = _run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", name])
        if code not in (0, 44):
            raise CredentialStoreError(f"security delete-generic-password failed ({code})")
        return code == 0
    if b == "secret_service":
        existed = _store_read(name) is not None
        code, _ = _run(["secret-tool", "clear", "service", SERVICE, "account", name])
        if code != 0:
            raise CredentialStoreError(f"secret-tool clear failed ({code})")
        return existed
    if _CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0):
        return True
    err = ctypes.get_last_error()
    if err == ERROR_NOT_FOUND:
        return False
    raise CredentialStoreError(f"CredDeleteW failed ({err})")


def source(name: str) -> str | None:
    """'env', 'credential_store' or None. Never returns the value."""
    if os.environ.get(name):
        return "env"
    try:
        if _store_read(name):
            return "credential_store"
    except CredentialStoreError:
        logs.get().warning("credential store unavailable while checking %s", name)
    return None


def has(name: str) -> bool:
    return source(name) is not None


def get(name: str) -> str | None:
    """The key value, for building one request. Registered with the redactor before it is returned."""
    value = os.environ.get(name)
    if not value:
        try:
            value = _store_read(name)
        except CredentialStoreError:
            logs.get().warning("credential store unavailable while reading %s", name)
            value = None
    logs.register_secret(value)
    return value or None


# ---- setup CLI: python run.py --mode credentials --set ANTHROPIC_API_KEY ---------------
def cli(action: str, name: str | None) -> int:
    import getpass

    known = ["DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY"]
    if action == "list":
        for n in known:
            print(f"{n}: {source(n) or '未设置'}")
        return 0
    if not name:
        print("需要指定名称，例如 --set ANTHROPIC_API_KEY")
        return 2
    if action == "set":
        value = getpass.getpass(f"输入 {name}（不回显）：").strip()
        if not value:
            print("未输入，已取消")
            return 1
        store_write(name, value)
        print(f"已保存到系统凭据库：{TARGET_PREFIX}{name}" if sys.platform == "win32" else f"已保存到系统凭据库：{SERVICE} / {name}")
        return 0
    if action == "delete":
        print("已删除" if store_delete(name) else "凭据库中没有这一项")
        return 0
    print(f"未知操作 {action}")
    return 2

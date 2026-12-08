"""Path policy (DESIGN 11.2, ROADMAP A4-2): which res:// paths a model tool may read or write.

Two layers, both must pass:

1 lexical  (check)   - the text of the path, without touching the disk:
   - starts with res:// and is a plain relative path below it: no "\\", no ":" (drive letters, Windows
     alternate data streams "file.gd:stream"), no leading "/" after the scheme (res:///C:/..., "res:////host"
     UNC), no control characters or <>"|?*;
   - no empty, "." or ".." segment; no segment ending in "." or " " (Windows drops them, so "a.gd." is
     "a.gd"); no DOS device name (CON, NUL, COM1, LPT1, ... with or without an extension); no 8.3 short
     name ("GODOT~1" can be .godot);
   - not in a protected area. Comparisons ignore case (Windows / macOS file systems do) and Unicode width
     (NFKC: a full-width "．ｇｏｄｏｔ" is ".godot").
2 real     (resolve) - against the project folder on disk, just before use:
   - every existing component is followed: a symbolic link, junction or other reparse point whose target
     leaves the project is refused; the real target is checked again with the lexical rules (a link to
     .git inside the project is still .git);
   - a write to an existing file with more than one hard link is refused (the other name may be outside).

Protected areas:
  never (read or write): .godot/, .import/, .git/ and other VCS folders, .godotforge/, credentials and
                         private keys (export_credentials.cfg, .env, *.pem, *.key, id_rsa, *.keystore, ...)
  read-only:             the GodotForge plugin (addons/godotforge/), godotforge.toml (autonomy levels: a
                         model must not raise its own), GODOTFORGE.md (project memory is the developer's),
                         godotforge/skills/ (M9 Skills: instructions a later session would follow)

The editor applies the same lexical rules again right before it writes (editor/addons/godotforge/paths.gd);
the fixed attack set is tests/fixtures/path_attacks.json and both sides are tested against it."""

from __future__ import annotations

import os
import re
import stat
import unicodedata

from ..i18n import tr

SCHEME = "res://"
BAD_CHARS = set('\\:<>"|?*')
DEVICE = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)$")
SHORT_NAME = re.compile(r"~[0-9]")

VCS_DIRS = (".git/", ".svn/", ".hg/")
NO_ACCESS_DIRS = (".godot/", ".import/", ".godotforge/") + VCS_DIRS
NO_ACCESS_NAMES = ("export_credentials.cfg", ".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
                   "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials.json", "service-account.json")
NO_ACCESS_PREFIX = (".env.",)
NO_ACCESS_EXT = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".ppk", ".kdbx", ".gpg", ".asc")
READ_ONLY_DIRS = ("addons/godotforge/", "godotforge_tests/")   # the plugin; the test driver's folder (M5)
READ_ONLY_FILES = ("godotforge.toml", "godotforge.md")
SKILLS_DIR = "godotforge/skills/"   # AGENT.md 7.3.2


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKC", s).casefold()


def check(path, *, write: bool = False, folder: bool = False) -> str | None:
    """Why this path is refused, or None. folder=True accepts "res://" and a trailing "/" (a prefix)."""
    if not isinstance(path, str) or not path.startswith(SCHEME):
        return tr("不是 res:// 路径")
    rest = path[len(SCHEME):]
    if rest == "":
        return None if folder and not write else tr("缺少文件名")
    if rest.startswith("/"):
        return tr("res:// 之后不能是绝对路径或网络路径")
    if any(c in BAD_CHARS or ord(c) < 32 or ord(c) in (127, 0xFFFD) for c in rest):
        return tr("路径含有不允许的字符（\\ : < > \" | ? * 或控制字符）")
    segments = rest.split("/")
    if folder and segments[-1] == "":
        segments = segments[:-1]
    for seg in segments:
        if seg in ("", ".", ".."):
            return tr("路径含有空的、. 或 .. 段")
        if seg[-1] in ". ":
            return tr("路径段不能以点或空格结尾")
        f = _fold(seg)
        if DEVICE.match(f.split(".")[0].rstrip()):
            return tr("{0} 是设备名", seg)
        if SHORT_NAME.search(f):
            return tr("{0} 像 8.3 短文件名", seg)
    return _protected("/".join(_fold(s) for s in segments) + ("/" if folder else ""), write)


def _protected(rel: str, write: bool) -> str | None:
    """rel: folded path below res:// (no scheme)."""
    probe = rel if rel.endswith("/") else rel + "/"
    for d in NO_ACCESS_DIRS:
        # version-control folders anywhere (an addon may carry its own .git); the others at the root
        if probe.startswith(d) or (d in VCS_DIRS and "/" + d in "/" + probe):
            return tr("{0} 受保护，不能读取或修改", d.rstrip('/'))
    name = rel.rstrip("/").rsplit("/", 1)[-1]
    if not rel.endswith("/"):
        if name in NO_ACCESS_NAMES or name.startswith(NO_ACCESS_PREFIX) or name.endswith(NO_ACCESS_EXT) \
                or name.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")):
            return tr("{0} 可能含有凭据或私钥，不能读取或修改", name)
    if write:
        if any(probe.startswith(d) for d in READ_ONLY_DIRS):
            return tr("GodotForge 的插件与测试驱动器不能由模型修改")
        if rel in READ_ONLY_FILES:
            return tr("{0} 只能由开发者修改", name)
        if probe.startswith(SKILLS_DIR):
            return tr("Skills（godotforge/skills/）只能由开发者修改")
    return None


def sensitive(path: str) -> bool:
    """A file the model must not even see listed (project.index): a protected area or a credential file.
    (Unusual but harmless names stay listed; tools refuse them when used.)"""
    if not isinstance(path, str) or not path.startswith(SCHEME):
        return True
    return _protected(_fold(path[len(SCHEME):]), False) is not None


# ---- 2 real path ------------------------------------------------------------------------------------
def _is_link(p: str) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)) or os.path.isjunction(p)


def _inside(child: str, root: str) -> bool:
    child, root = os.path.normcase(child), os.path.normcase(root)
    try:
        return os.path.commonpath([child, root]) == root
    except ValueError:      # different drives
        return False


def resolve(root: str, path: str, *, write: bool = False, folder: bool = False) -> str | None:
    """Lexical check, then the real target on disk. Why it is refused, or None."""
    why = check(path, write=write, folder=folder)
    if why is not None or not root:
        return why
    real_root = os.path.realpath(root)
    cur = real_root
    for seg in path[len(SCHEME):].strip("/").split("/"):
        if not seg:
            continue
        cur = os.path.join(cur, seg)
        if not os.path.lexists(cur):
            break                       # the rest does not exist yet (a file being created)
        if _is_link(cur):
            target = os.path.realpath(cur)
            if not _inside(target, real_root):
                return tr("路径经过链接（符号链接 / junction）指向工程之外")
            cur = target
    real = os.path.realpath(os.path.join(real_root, *[s for s in path[len(SCHEME):].split("/") if s]))
    if not _inside(real, real_root):
        return tr("路径的真实位置在工程之外")
    rel = os.path.relpath(real, real_root).replace(os.sep, "/")
    if rel != ".":
        why = check(SCHEME + rel, write=write, folder=folder)
        if why is not None:
            return tr("路径经过链接指向受保护的位置：") + why
    if write and os.path.isfile(real):
        try:
            if os.stat(real).st_nlink > 1:
                return tr("文件有多个硬链接，写入可能改到工程之外的文件")
        except OSError:
            pass
    return None

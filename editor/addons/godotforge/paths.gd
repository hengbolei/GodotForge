@tool
extends RefCounted
## Path policy, editor side (DESIGN 11.2, M4 step 2): the same lexical rules as the Runtime's
## policy/paths.py, applied again right before the editor reads or writes a file for a tool, plus a
## check that no existing component of the path is a link (symbolic link / junction) leading out of
## the project. The Runtime has already checked; this is the second check "before the write".
## Fixed attack set: tests/fixtures/path_attacks.json (both sides are tested against it).
const UI := preload("res://addons/godotforge/ui.gd")

const SCHEME := "res://"
const BAD_CHARS := "\\:<>\"|?*"
const DEVICES := ["con", "prn", "aux", "nul", "conin$", "conout$"]
const VCS_DIRS := [".git/", ".svn/", ".hg/"]
const NO_ACCESS_DIRS := [".godot/", ".import/", ".godotforge/", ".git/", ".svn/", ".hg/"]
const NO_ACCESS_NAMES := ["export_credentials.cfg", ".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
	"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials.json", "service-account.json"]
const NO_ACCESS_EXT := [".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".ppk", ".kdbx", ".gpg", ".asc"]
const KEY_PREFIXES := ["id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"]
const READ_ONLY_DIRS := ["addons/godotforge/", "godotforge_tests/"]   # the plugin; the test driver's folder (M5)
const READ_ONLY_FILES := ["godotforge.toml", "godotforge.md"]
const SKILLS_DIR := "godotforge/skills/"   # M9 A9-3 (AGENT.md 7.3.2)


## Full-width ASCII (U+FF01..U+FF5E) to ASCII, then lower case: the file system ignores case, and a
## full-width ".godot" must not slip past. (Godot has no NFKC; this covers the look-alike range.)
static func _fold(s: String) -> String:
	var out := ""
	for i in s.length():
		var c := s.unicode_at(i)
		out += char(c - 0xFEE0) if c >= 0xFF01 and c <= 0xFF5E else char(c)
	return out.to_lower()


## Why the path is refused, or "" if it is allowed. folder = a res:// prefix ("res://" or ending in "/").
static func check(path: String, write := false, folder := false) -> String:
	if not path.begins_with(SCHEME):
		return UI.t("不是 res:// 路径")
	var rest := path.substr(SCHEME.length())
	if rest.is_empty():
		return "" if folder and not write else UI.t("缺少文件名")
	if rest.begins_with("/"):
		return UI.t("res:// 之后不能是绝对路径或网络路径")
	for i in rest.length():
		var c := rest.unicode_at(i)
		# U+FFFD: what a NUL or an undecodable byte becomes in a Godot string
		if c < 32 or c == 127 or c == 0xFFFD or BAD_CHARS.contains(char(c)):
			return UI.t("路径含有不允许的字符")
	var segs := rest.split("/")
	if folder and segs[segs.size() - 1] == "":
		segs.resize(segs.size() - 1)
	var folded := PackedStringArray()
	for seg in segs:
		if seg == "" or seg == "." or seg == "..":
			return UI.t("路径含有空的、. 或 .. 段")
		if seg.ends_with(".") or seg.ends_with(" "):
			return UI.t("路径段不能以点或空格结尾")
		var f := _fold(seg)
		var base := f.get_slice(".", 0).strip_edges(false, true)
		if base in DEVICES or (base.length() == 4 and (base.begins_with("com") or base.begins_with("lpt")) and base[3] in "0123456789¹²³"):
			return UI.t("%s 是设备名") % seg
		if RegEx.create_from_string("~[0-9]").search(f) != null:
			return UI.t("%s 像 8.3 短文件名") % seg
		folded.append(f)
	return _protected("/".join(folded) + ("/" if folder else ""), write)


static func _protected(rel: String, write: bool) -> String:
	var probe := rel if rel.ends_with("/") else rel + "/"
	for d in NO_ACCESS_DIRS:
		if probe.begins_with(d) or (d in VCS_DIRS and ("/" + probe).contains("/" + d)):
			return UI.t("%s 受保护，不能读取或修改") % d.trim_suffix("/")
	var name := rel.trim_suffix("/").get_file()
	if not rel.ends_with("/"):
		var secret: bool = name in NO_ACCESS_NAMES or name.begins_with(".env.")
		for e in NO_ACCESS_EXT:
			secret = secret or name.ends_with(e)
		for k in KEY_PREFIXES:
			secret = secret or name.begins_with(k)
		if secret:
			return UI.t("%s 可能含有凭据或私钥，不能读取或修改") % name
	if write:
		for d in READ_ONLY_DIRS:
			if probe.begins_with(d):
				return UI.t("GodotForge 的插件与测试驱动器不能由模型修改")
		if rel in READ_ONLY_FILES:
			return UI.t("%s 只能由开发者修改") % name
		if probe.begins_with(SKILLS_DIR):
			return UI.t("Skills（godotforge/skills/）只能由开发者修改")
	return ""


## check() plus the disk: an existing component of the path that is a link (symbolic link, junction)
## must point inside the project. (Where inside - e.g. a link to .git - the Runtime checks again.)
static func check_on_disk(path: String, write := false) -> String:
	var why := check(path, write)
	if not why.is_empty():
		return why
	var cur := SCHEME
	var segs := path.substr(SCHEME.length()).split("/", false)
	for i in segs.size():
		var parent := DirAccess.open(cur)
		if parent == null:
			break
		var next := cur + segs[i] if cur == SCHEME else cur + "/" + segs[i]
		if not (parent.dir_exists(segs[i]) or parent.file_exists(segs[i])):
			break
		if parent.is_link(segs[i]):
			var target := parent.read_link(segs[i])
			var root := ProjectSettings.globalize_path(SCHEME).simplify_path()
			var real := target if target.is_absolute_path() else ProjectSettings.globalize_path(cur).path_join(target)
			real = real.replace("\\", "/").trim_prefix("//?/").simplify_path()
			# case-insensitive on Windows only, as the Runtime's os.path.normcase (M9: Linux paths differ by case)
			var a := real + "/"
			var b := root + "/"
			if OS.get_name() == "Windows":
				a = a.to_lower()
				b = b.to_lower()
			if not a.begins_with(b):
				return UI.t("路径经过链接指向工程之外")
		cur = next
	return ""

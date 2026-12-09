@tool
extends RefCounted
## Touchpoints (M7, G7-1; PROTOCOL 5.9): GodotForge in the editor's own right-click menus - the scene tree, the
## FileSystem dock and Inspector properties. Each menu offers the preset actions 解释 / 修复 / 改这个…; 改这个 first
## asks for the developer's words in a small prompt at the click. A pick becomes a touchpoint (the target, as the
## protocol defines it) and start_requested; the plugin sends it as an ordinary task.start into the Dock's
## conversation. Nothing here decides anything or changes the project: review still happens in the Dock.
##
## What the editor hands a menu plugin (Godot 4.7.2, checked in a real editor, M7 step 3):
##   SCENE_TREE          popup: node paths relative to the edited scene root; callback: Array of the Nodes
##   FILESYSTEM          popup and callback: PackedStringArray of res:// paths
##   INSPECTOR_PROPERTY  popup: [object instance id, property path]; callback: the EditorProperty control

signal start_requested(touchpoint: Dictionary, text: String)
signal refused(message: String)   # the pick cannot become a task (unsaved scene, object outside the project, ...)

const UI := preload("res://addons/godotforge/ui.gd")
const PREFIX := "GodotForge："
const ACTIONS := [["explain", "解释"], ["fix", "修复"], ["change", "改这个…"]]
const CODE_ACTIONS := [["explain", "解释这段"], ["fix", "修复这段"], ["change", "改这段…"]]
const MAX_CODE := 4000
const MARK := "▎"
const GUTTER := "godotforge_ai"
const VERB := {"explain": "解释", "fix": "修复", "change": "修改"}
const WHERE := {"scene_tree": "场景树", "filesystem": "文件系统", "script_code": "代码编辑器",
	"inspector_property": "Inspector", "error": "报错", "shortcut": "快捷键"}
const MAX_PATHS := 20
## Editor shortcuts (G7-3), listed in Editor Settings > Shortcuts where the developer can rebind them. The target
## is what the editor context already says: the selected code in the script editor, the selected nodes.
const SHORTCUTS := {
	"godotforge/explain_selection": {"action": "explain", "key": KEY_Q, "label": "GodotForge：解释当前选中的内容"},
	"godotforge/change_selection": {"action": "change", "key": KEY_A, "label": "GodotForge：改当前选中的内容…"},
}

var plugin: EditorPlugin
var menus: Array = []
var prompt: Prompt = null
var _pending: Dictionary = {}     # the touchpoint waiting for the prompt (改这个…)
var marks := {}                   # CodeEdit -> true: it has lines marked as written by AI (in our gutter)


class Menu extends EditorContextMenuPlugin:
	var owner_ref
	var slot: int

	func _popup_menu(_paths: PackedStringArray) -> void:
		if slot == CONTEXT_SLOT_SCRIPT_EDITOR_CODE:
			for a in CODE_ACTIONS:
				var action: String = a[0]
				add_context_menu_item(UI.t(PREFIX) + UI.t(a[1]), func(_arg): owner_ref.picked(slot, action, null))
			# error entry (G7-2): an engine error reported on these lines can be fixed from here
			if not owner_ref.code_error().is_empty():
				add_context_menu_item(UI.t(PREFIX) + UI.t("修复这里的报错"), func(_arg): owner_ref.picked_error())
			return
		for a in ACTIONS:
			var action: String = a[0]
			add_context_menu_item(UI.t(PREFIX) + UI.t(a[1]), func(arg): owner_ref.picked(slot, action, arg))


## The small prompt next to the click: what the developer wants changed.
class Prompt extends PopupPanel:
	signal submitted(text: String)
	var label := Label.new()
	var input := LineEdit.new()
	var send := Button.new()

	func _init() -> void:
		UI.own_text(self)
		var box := VBoxContainer.new()
		box.custom_minimum_size = Vector2(360, 0)
		add_child(box)
		label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		box.add_child(label)
		input.placeholder_text = UI.t("说说要怎么改，例如：跳得再高一点")
		input.text_submitted.connect(func(_t): _submit())
		box.add_child(input)
		var row := HBoxContainer.new()
		row.alignment = BoxContainer.ALIGNMENT_END
		box.add_child(row)
		send.text = UI.t("发给 GodotForge")
		send.pressed.connect(_submit)
		row.add_child(send)
		var cancel := Button.new()
		cancel.text = UI.t("取消")
		cancel.pressed.connect(hide)
		row.add_child(cancel)

	func ask(what: String) -> void:
		label.text = UI.t("改%s：") % what
		input.text = ""
		var at := DisplayServer.mouse_get_position()
		popup(Rect2i(at, Vector2i(380, 0)))
		input.grab_focus.call_deferred()

	func _submit() -> void:
		var t := input.text.strip_edges()
		if t.is_empty():
			return
		hide()
		submitted.emit(t)

	## Test helper: what typing and pressing Enter does.
	func type_and_send(t: String) -> void:
		input.text = t
		_submit()


func _init(p: EditorPlugin) -> void:
	plugin = p


func register() -> void:
	for slot in [EditorContextMenuPlugin.CONTEXT_SLOT_SCENE_TREE, EditorContextMenuPlugin.CONTEXT_SLOT_FILESYSTEM,
			EditorContextMenuPlugin.CONTEXT_SLOT_INSPECTOR_PROPERTY, EditorContextMenuPlugin.CONTEXT_SLOT_SCRIPT_EDITOR_CODE]:
		var m := Menu.new()
		m.owner_ref = self
		m.slot = slot
		plugin.add_context_menu_plugin(slot, m)
		menus.append(m)
	_ensure_prompt()
	var es := EditorInterface.get_editor_settings()
	for path in SHORTCUTS:
		if not es.has_shortcut(path):
			var ev := InputEventKey.new()
			ev.keycode = SHORTCUTS[path]["key"]
			ev.ctrl_pressed = true
			ev.alt_pressed = true
			var sc := Shortcut.new()
			sc.resource_name = UI.t(SHORTCUTS[path]["label"])
			sc.events = [ev]
			es.add_shortcut(path, sc)


func unregister() -> void:
	for m in menus:
		plugin.remove_context_menu_plugin(m)
	menus.clear()
	for ce in marks.keys():
		clear_marks(ce)   # the plugin goes: no GodotForge colour stays in the script editor
	var es := EditorInterface.get_editor_settings()
	for path in SHORTCUTS:
		if es.has_shortcut(path):
			es.remove_shortcut(path)
	if prompt != null and is_instance_valid(prompt):
		prompt.queue_free()   # the small prompt goes with the plugin (checked by scripts/m7_lifecycle.ps1)
	prompt = null


## A key press (EditorPlugin._shortcut_input): one of our shortcuts? Then it starts the task (or the prompt).
func handle_shortcut(event: InputEvent) -> bool:
	if not (event is InputEventKey) or not event.is_pressed() or event.is_echo():
		return false
	var es := EditorInterface.get_editor_settings()
	for path in SHORTCUTS:
		if es.has_shortcut(path) and es.is_shortcut(path, event):
			shortcut(SHORTCUTS[path]["action"])
			return true
	return false


func shortcut(action: String) -> void:
	var t := {"kind": "shortcut", "action": action}
	if action == "change":
		_pending = t
		_ensure_prompt().ask(UI.t("当前选中的内容"))
		return
	start_requested.emit(t, UI.t("%s当前选中的内容（快捷键）") % UI.t(str(VERB[action])))
	if prompt != null:
		prompt.queue_free()
		prompt = null


## The small prompt, created again if it is gone: the editor can take a hidden popup out of the tree (seen in the
## M7 tests after an editor shortcut; the trigger is inside the engine), and a prompt that is not there must not
## turn 改这个… into an error.
func _ensure_prompt() -> Prompt:
	if prompt == null or not is_instance_valid(prompt) or not prompt.is_inside_tree():
		if prompt != null and is_instance_valid(prompt):
			prompt.queue_free()   # the one the editor took out of the tree: do not leave it behind
		prompt = Prompt.new()
		prompt.submitted.connect(_on_prompt)
		EditorInterface.get_base_control().add_child(prompt)
	return prompt


## A menu item was picked: build the target, then ask for words (改这个…) or start right away.
func picked(slot: int, action: String, arg) -> void:
	var t: Dictionary
	match slot:
		EditorContextMenuPlugin.CONTEXT_SLOT_SCENE_TREE:
			t = scene_tree_target(arg)
		EditorContextMenuPlugin.CONTEXT_SLOT_FILESYSTEM:
			t = filesystem_target(arg)
		EditorContextMenuPlugin.CONTEXT_SLOT_INSPECTOR_PROPERTY:
			t = inspector_target(arg)
		EditorContextMenuPlugin.CONTEXT_SLOT_SCRIPT_EDITOR_CODE:
			t = code_target()
		_:
			t = {"error": UI.t("不支持的位置")}
	if t.has("error"):
		refused.emit(str(t["error"]))
		return
	t["action"] = action
	if action == "change":
		_pending = t
		_ensure_prompt().ask(describe(t))
		return
	var what := describe(t)
	start_requested.emit(t, "%s%s%s" % [UI.t(str(VERB[action])), " " if what.begins_with("res://") else "", what])


## 修复这里的报错: the newest captured engine error on the lines the developer right-clicked.
func picked_error() -> void:
	var e := code_error()
	if e.is_empty():
		refused.emit(UI.t("这几行上没有记录到报错"))
		return
	var t := {"kind": "error", "action": "fix", "error": e}
	start_requested.emit(t, UI.t("修复报错：%s（%s:%d）") % [str(e["message"]).left(80), e["file"], int(e["line"])])


func _on_prompt(note: String) -> void:
	if _pending.is_empty():
		return
	var t := _pending.duplicate(true)
	_pending = {}
	t["note"] = note.left(2000)
	start_requested.emit(t, note)


# ---- targets (PROTOCOL 5.9, common.json Touchpoint) -------------------------------------------------
static func scene_tree_target(nodes) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return {"error": UI.t("没有打开的场景")}
	if root.scene_file_path.is_empty():
		return {"error": UI.t("这个场景还没有保存：先保存，GodotForge 才能指向其中的节点")}
	var paths: Array = []
	for n in (nodes if nodes is Array else []):
		if n is Node and (n == root or root.is_ancestor_of(n)):
			paths.append(str(root.get_path_to(n)))
	if paths.is_empty():
		return {"error": UI.t("没有选中场景中的节点")}
	return {"kind": "scene_tree", "scene": root.scene_file_path, "nodes": paths.slice(0, MAX_PATHS)}


static func filesystem_target(paths) -> Dictionary:
	var out: Array = []
	for p in (paths if paths is PackedStringArray or paths is Array else []):
		if str(p).begins_with("res://") and not ".." in str(p) and not "\\" in str(p):
			out.append(str(p))
	if out.is_empty():
		return {"error": UI.t("没有选中工程中的文件")}
	return {"kind": "filesystem", "paths": out.slice(0, MAX_PATHS)}


static func inspector_target(prop) -> Dictionary:
	if not (prop is EditorProperty):
		return {"error": UI.t("不是 Inspector 中的属性")}
	var obj: Object = prop.get_edited_object()
	var name := str(prop.get_edited_property())
	if obj == null or name.is_empty():
		return {"error": UI.t("不是 Inspector 中的属性")}
	var t := {"kind": "inspector_property", "property": name.left(256), "value": value_text(obj.get(name))}
	var root := EditorInterface.get_edited_scene_root()
	if obj is Node and root != null and (obj == root or root.is_ancestor_of(obj)):
		if root.scene_file_path.is_empty():
			return {"error": UI.t("这个场景还没有保存：先保存，GodotForge 才能指向其中的节点")}
		t["scene"] = root.scene_file_path
		t["node"] = str(root.get_path_to(obj))
	elif obj is Resource and obj.resource_path.begins_with("res://") and not "::" in obj.resource_path:
		t["resource"] = obj.resource_path
	else:
		return {"error": UI.t("这个属性所属的对象不在已保存的场景或资源文件中")}
	return t


## The code the developer right-clicked in the script editor: the selected lines (whole lines, as the buffer
## holds them - possibly unsaved), or the caret's line. Line numbers are 1-based like script.read.
static func code_target() -> Dictionary:
	var se := EditorInterface.get_script_editor()
	var script: Script = se.get_current_script()
	var editor = se.get_current_editor()
	var ce: CodeEdit = editor.get_base_editor() as CodeEdit if editor != null else null
	if script == null or ce == null:
		return {"error": UI.t("没有打开的脚本")}
	var path := script.resource_path
	if not path.begins_with("res://") or "::" in path:
		return {"error": UI.t("这是内置脚本：先把它保存为文件，GodotForge 才能指向它")}
	var span := code_span(ce)
	var lines: Array = []
	for i in range(span[0], span[1] + 1):
		lines.append(ce.get_line(i))
	var text := "\n".join(lines) + "\n"
	if text.length() > MAX_CODE:
		return {"error": UI.t("选中的代码太长（超过 %d 字符）：请选一小段") % MAX_CODE}
	return {"kind": "script_code", "path": path, "from_line": span[0] + 1, "to_line": span[1] + 1, "text": text}


## [first, last] 0-based lines: the selection (a selection ending at column 0 does not take that line), or the caret.
static func code_span(ce: CodeEdit) -> Array:
	if not ce.has_selection():
		return [ce.get_caret_line(), ce.get_caret_line()]
	var a := ce.get_selection_from_line()
	var b := ce.get_selection_to_line()
	if b > a and ce.get_selection_to_column() == 0:
		b -= 1
	return [a, b]


## The newest captured engine error on the right-clicked lines of the current script, or {}.
func code_error() -> Dictionary:
	var se := EditorInterface.get_script_editor()
	var script: Script = se.get_current_script()
	var editor = se.get_current_editor()
	var ce: CodeEdit = editor.get_base_editor() as CodeEdit if editor != null else null
	if script == null or ce == null or plugin.get("errors") == null:
		return {}
	var span := code_span(ce)
	var found := {}
	for e in plugin.errors.recent(50):
		if str(e.get("file")) == script.resource_path and int(e.get("line", 0)) >= span[0] + 1 and int(e.get("line", 0)) <= span[1] + 1:
			found = e   # newest last
	return found


# ---- lines written by AI (G7-2) ----------------------------------------------------------------------
## Mark the lines an applied change group wrote in an open script, in a narrow gutter of our own beside the line
## numbers. Not the line background: the script editor resets every line's background when it re-validates the
## script (about 1.5 s after a change; measured, M7 step 4), so a background mark would vanish at once. A gutter
## is ours alone, and its marks move with the lines. The marks go away as soon as the text changes again - the
## developer edits, or the change is undone (Ctrl+Z or 撤销这组修改): the gutter is removed with them.
func mark_lines(ce: CodeEdit, from_line: int, to_line: int) -> void:
	if ce == null:
		return
	# This edit is an AI write too: an earlier AI edit's pending clear must not take it for the developer's change
	# (M10: a repair step editing the same script again wiped every mark, its own included).
	var clear := clear_marks.bind(ce)
	if ce.text_changed.is_connected(clear):
		ce.text_changed.disconnect(clear)
	var g := _gutter(ce, true)
	for l in range(from_line - 1, mini(to_line, ce.get_line_count())):
		ce.set_line_gutter_text(l, g, MARK)
		ce.set_line_gutter_item_color(l, g, UI.ai_line())
	marks[ce] = true
	# the edit's own text_changed is emitted at the end of this frame: start listening after it
	await plugin.get_tree().process_frame
	await plugin.get_tree().process_frame
	if marks.has(ce) and is_instance_valid(ce) and not ce.text_changed.is_connected(clear):
		ce.text_changed.connect(clear, CONNECT_ONE_SHOT)


func clear_marks(ce: CodeEdit) -> void:
	if not marks.has(ce):
		return
	marks.erase(ce)
	if is_instance_valid(ce):
		var g := _gutter(ce, false)
		if g >= 0:
			ce.remove_gutter(g)   # every mark goes with it, wherever its line has moved


## Our gutter's index in this CodeEdit (created when asked to), or -1.
func _gutter(ce: CodeEdit, create: bool) -> int:
	for i in ce.get_gutter_count():
		if ce.get_gutter_name(i) == GUTTER:
			return i
	if not create:
		return -1
	ce.add_gutter()
	var g := ce.get_gutter_count() - 1
	ce.set_gutter_name(g, GUTTER)
	ce.set_gutter_type(g, TextEdit.GUTTER_TYPE_STRING)
	ce.set_gutter_width(g, 6)
	ce.set_gutter_clickable(g, false)
	ce.set_gutter_overwritable(g, false)
	ce.set_gutter_draw(g, true)
	return g


## Test helper: the gutter text of a line ("" when not marked).
func gutter_mark(ce: CodeEdit, line: int) -> String:
	var g := _gutter(ce, false)
	return ce.get_line_gutter_text(line, g) if g >= 0 else ""


## The marked lines (0-based), read from the gutter: marks move with their lines when a later edit shifts them.
func marked_lines(ce: CodeEdit) -> Array:
	var out: Array = []
	var g := _gutter(ce, false) if marks.has(ce) and is_instance_valid(ce) else -1
	if g >= 0:
		for l in ce.get_line_count():
			if ce.get_line_gutter_text(l, g) == MARK:
				out.append(l)
	return out


static func value_text(v) -> String:
	if v is Resource:
		return (v.resource_path if not v.resource_path.is_empty() else "<%s>" % v.get_class()).left(1000)
	if v is Object:
		return ("<%s>" % v.get_class()) if v != null else "null"
	return var_to_str(v).left(1000)


## A short name of the target for the Dock line and the prompt: "节点 Player（场景树）".
static func describe(t: Dictionary) -> String:
	match str(t.get("kind")):
		"scene_tree":
			var n: Array = t["nodes"]
			return UI.t("节点 %s%s（场景树）") % [n[0], "" if n.size() == 1 else UI.t(" 等 %d 个") % n.size()]
		"filesystem":
			var p: Array = t["paths"]
			return UI.t("%s%s（文件系统）") % [p[0], "" if p.size() == 1 else UI.t(" 等 %d 个") % p.size()]
		"inspector_property":
			var owner := str(t.get("node", t.get("resource", "")))
			return UI.t("属性 %s.%s（Inspector）") % [owner, t["property"]]
		"script_code":
			var span := UI.t("第 %d 行") % t["from_line"] if t["from_line"] == t["to_line"] else UI.t("第 %d–%d 行") % [t["from_line"], t["to_line"]]
			return UI.t("%s %s（代码编辑器）") % [t["path"], span]
	return UI.t("（%s）") % UI.t(str(WHERE.get(str(t.get("kind")), UI.t("编辑器"))))

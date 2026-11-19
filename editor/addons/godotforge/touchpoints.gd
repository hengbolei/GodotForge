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

const PREFIX := "GodotForge："
const ACTIONS := [["explain", "解释"], ["fix", "修复"], ["change", "改这个…"]]
const VERB := {"explain": "解释", "fix": "修复", "change": "修改"}
const WHERE := {"scene_tree": "场景树", "filesystem": "文件系统", "script_code": "代码编辑器",
	"inspector_property": "Inspector", "error": "报错", "shortcut": "快捷键"}
const MAX_PATHS := 20

var plugin: EditorPlugin
var menus: Array = []
var prompt: Prompt = null
var _pending: Dictionary = {}     # the touchpoint waiting for the prompt (改这个…)


class Menu extends EditorContextMenuPlugin:
	var owner_ref
	var slot: int

	func _popup_menu(_paths: PackedStringArray) -> void:
		for a in ACTIONS:
			var action: String = a[0]
			add_context_menu_item(PREFIX + a[1], func(arg): owner_ref.picked(slot, action, arg))


## The small prompt next to the click: what the developer wants changed.
class Prompt extends PopupPanel:
	signal submitted(text: String)
	var label := Label.new()
	var input := LineEdit.new()
	var send := Button.new()

	func _init() -> void:
		var box := VBoxContainer.new()
		box.custom_minimum_size = Vector2(360, 0)
		add_child(box)
		label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		box.add_child(label)
		input.placeholder_text = "说说要怎么改，例如：跳得再高一点"
		input.text_submitted.connect(func(_t): _submit())
		box.add_child(input)
		var row := HBoxContainer.new()
		row.alignment = BoxContainer.ALIGNMENT_END
		box.add_child(row)
		send.text = "发给 GodotForge"
		send.pressed.connect(_submit)
		row.add_child(send)
		var cancel := Button.new()
		cancel.text = "取消"
		cancel.pressed.connect(hide)
		row.add_child(cancel)

	func ask(what: String) -> void:
		label.text = "改%s：" % what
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
			EditorContextMenuPlugin.CONTEXT_SLOT_INSPECTOR_PROPERTY]:
		var m := Menu.new()
		m.owner_ref = self
		m.slot = slot
		plugin.add_context_menu_plugin(slot, m)
		menus.append(m)
	prompt = Prompt.new()
	prompt.submitted.connect(_on_prompt)
	EditorInterface.get_base_control().add_child(prompt)


func unregister() -> void:
	for m in menus:
		plugin.remove_context_menu_plugin(m)
	menus.clear()
	if prompt != null:
		prompt.queue_free()
		prompt = null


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
		_:
			t = {"error": "不支持的位置"}
	if t.has("error"):
		refused.emit(str(t["error"]))
		return
	t["action"] = action
	if action == "change":
		_pending = t
		prompt.ask(describe(t))
		return
	start_requested.emit(t, "%s%s" % [VERB[action], describe(t)])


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
		return {"error": "没有打开的场景"}
	if root.scene_file_path.is_empty():
		return {"error": "这个场景还没有保存：先保存，GodotForge 才能指向其中的节点"}
	var paths: Array = []
	for n in (nodes if nodes is Array else []):
		if n is Node and (n == root or root.is_ancestor_of(n)):
			paths.append(str(root.get_path_to(n)))
	if paths.is_empty():
		return {"error": "没有选中场景中的节点"}
	return {"kind": "scene_tree", "scene": root.scene_file_path, "nodes": paths.slice(0, MAX_PATHS)}


static func filesystem_target(paths) -> Dictionary:
	var out: Array = []
	for p in (paths if paths is PackedStringArray or paths is Array else []):
		if str(p).begins_with("res://") and not ".." in str(p) and not "\\" in str(p):
			out.append(str(p))
	if out.is_empty():
		return {"error": "没有选中工程中的文件"}
	return {"kind": "filesystem", "paths": out.slice(0, MAX_PATHS)}


static func inspector_target(prop) -> Dictionary:
	if not (prop is EditorProperty):
		return {"error": "不是 Inspector 中的属性"}
	var obj: Object = prop.get_edited_object()
	var name := str(prop.get_edited_property())
	if obj == null or name.is_empty():
		return {"error": "不是 Inspector 中的属性"}
	var t := {"kind": "inspector_property", "property": name.left(256), "value": value_text(obj.get(name))}
	var root := EditorInterface.get_edited_scene_root()
	if obj is Node and root != null and (obj == root or root.is_ancestor_of(obj)):
		if root.scene_file_path.is_empty():
			return {"error": "这个场景还没有保存：先保存，GodotForge 才能指向其中的节点"}
		t["scene"] = root.scene_file_path
		t["node"] = str(root.get_path_to(obj))
	elif obj is Resource and obj.resource_path.begins_with("res://") and not "::" in obj.resource_path:
		t["resource"] = obj.resource_path
	else:
		return {"error": "这个属性所属的对象不在已保存的场景或资源文件中"}
	return t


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
			return "节点 %s%s（场景树）" % [n[0], "" if n.size() == 1 else " 等 %d 个" % n.size()]
		"filesystem":
			var p: Array = t["paths"]
			return "%s%s（文件系统）" % [p[0], "" if p.size() == 1 else " 等 %d 个" % p.size()]
		"inspector_property":
			var owner := str(t.get("node", t.get("resource", "")))
			return "属性 %s.%s（Inspector）" % [owner, t["property"]]
	return "（%s）" % WHERE.get(str(t.get("kind")), "编辑器")

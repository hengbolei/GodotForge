@tool
extends RefCounted
## ToolExecutor: executes editor tools on the main thread (called from the plugin's request queue).
## Edit tools go through editing.gd (change groups, one Undo action, actual diffs); a single
## tool.invoke of an edit tool is a group of one. Tools prefixed "debug." are for test runs only.
const UI := preload("res://addons/godotforge/ui.gd")

const Editing := preload("res://addons/godotforge/editing.gd")
const Batch := preload("res://addons/godotforge/batch.gd")

var plugin: EditorPlugin
var epoch := 0
var errors = null  # error_capture.gd instance, set by the plugin
var editing
var batch   # batch.gd: fs.status / fs.refresh / candidate.scene (M4)
var game = null   # game_tools.gd: game.* / runtime.* through the DebuggerBridge (M6); set by the plugin

const READ_EXTENSIONS := ["gd", "gdshader", "tscn", "tres", "cfg", "json", "md", "txt"]
const MAX_READ_LINES := 400


func _init(p: EditorPlugin) -> void:
	plugin = p
	editing = Editing.new(self)
	batch = Batch.new(self)


func fs_status(params: Dictionary) -> Dictionary:
	return batch.fs_status(params)


func fs_refresh(params: Dictionary) -> Dictionary:
	return batch.fs_refresh(params)


func candidate_scene(params: Dictionary) -> Dictionary:
	return batch.candidate_scene(params)


func fs_unsaved(params: Dictionary) -> Dictionary:
	return batch.fs_unsaved(params)


func bump(_a = null) -> void:
	epoch += 1


static func test_tools_enabled() -> bool:
	return OS.get_environment("GODOTFORGE_TEST_TOOLS") == "1"


## edit.apply: a reviewed change group, all or nothing.
func apply_group(params: Dictionary) -> Dictionary:
	if params.has("base_epoch") and params["base_epoch"] != null and int(params["base_epoch"]) != epoch:
		return _err("EDITOR_STATE_CHANGED", "editor_epoch is %d, the group was based on %d" % [epoch, int(params["base_epoch"])])
	var r: Dictionary = await editing.apply(params.get("operations", []), str(params.get("undo_label", UI.t("AI: 修改"))))
	if r.get("ok", false):
		r["result"]["group_id"] = str(params.get("group_id", ""))
		r["result"]["new_epoch"] = epoch
	return r


## edit.undo: undo what is still as the group left it.
func undo_group(params: Dictionary) -> Dictionary:
	var r: Dictionary = editing.undo(params.get("undo", {}))
	r["result"]["group_id"] = str(params.get("group_id", ""))
	r["result"]["new_epoch"] = epoch
	return r


## A single edit tool through tool.invoke: a change group of one operation.
func _edit(params: Dictionary, label: String) -> Dictionary:
	var op := {"request_id": str(params.get("request_id", "")), "tool": str(params.get("tool", "")),
		"arguments": params.get("arguments", {})}
	var r: Dictionary = await editing.apply([op], label)
	if not r.get("ok", false):
		r.erase("details")
		return r
	return _ok(r["result"]["results"][0]["result"])


func invoke(params: Dictionary) -> Dictionary:
	var tool := str(params.get("tool", ""))
	var args: Dictionary = params.get("arguments", {}) if typeof(params.get("arguments")) == TYPE_DICTIONARY else {}
	if params.has("base_epoch") and params["base_epoch"] != null and int(params["base_epoch"]) != epoch:
		return _err("EDITOR_STATE_CHANGED", "editor_epoch is %d, request was based on %d" % [epoch, int(params["base_epoch"])])
	var label := str(params.get("undo_label", "AI: %s" % tool))
	# debug.* open / save / close scenes and trigger undo on demand: test runs only (G2-1)
	if tool.begins_with("debug.") and not test_tools_enabled():
		return _err("UNSUPPORTED_OPERATION", "debug tools are only available in test runs (GODOTFORGE_TEST_TOOLS=1)")
	var r: Dictionary
	match tool:
		"editor.context":
			r = _ok(context())
		"scene.inspect":
			r = _scene_inspect(args)
		"node.inspect":
			r = _node_inspect(args)
		"script.read":
			r = _script_read(args)
		"errors.read":
			r = _ok({"errors": errors.recent(clampi(int(args.get("limit", 20)), 1, 50)) if errors != null else []})
		"node.add":
			r = await _edit(params, label)
		"node.set_property":
			r = await _edit(params, label)
		"node.reparent":
			r = await _edit(params, label)
		"signal.connect":
			r = await _edit(params, label)
		"script.attach":
			r = await _edit(params, label)
		"resource.assign":
			r = await _edit(params, label)
		"script.edit":
			r = await _edit(params, label)
		"script.create":
			r = await _edit(params, label)
		"scene.create":
			r = await _edit(params, label)
		"input.configure":
			r = await _edit(params, label)
		"project_setting.set":
			r = await _edit(params, label)
		"game.run", "game.stop", "runtime.inspect", "runtime.sample", "runtime.inject_input", "runtime.capture", "runtime.set_temp", "runtime.revert_temp":
			if game == null:
				r = _err("UNSUPPORTED_OPERATION", UI.t("运行时通道不可用"))
			else:
				r = await game.call_tool(tool, args, str(params.get("session_id", "")))
		"debug.scene_open":
			r = _scene_open(args)
		"debug.scene_save":
			r = _scene_save()
		"debug.scene_close":
			r = _scene_close()
		"debug.undo":
			r = _undo()
		_:
			r = _err("UNSUPPORTED_OPERATION", "unknown tool: %s" % tool)
	if r.get("ok", false):
		r["result"]["new_epoch"] = epoch
	return r


func context() -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	var sel: Array = []
	if root != null:
		for n in EditorInterface.get_selection().get_selected_nodes():
			sel.append(str(root.get_path_to(n)))
	return {
		"epoch": epoch,
		"active_scene": root.scene_file_path if root != null else "",
		"selection": sel,
		"open_scenes": Array(EditorInterface.get_open_scenes()),
		"current_script": current_script(),
		"recent_errors": errors.recent(5) if errors != null else [],
	}


## The script open in the script editor, with the developer's cursor and selection (1-based).
func current_script():
	var se := EditorInterface.get_script_editor()
	if se == null:
		return null
	var scr := se.get_current_script()
	var ed := se.get_current_editor()
	if scr == null or ed == null or not scr.resource_path.begins_with("res://"):
		return null
	var ce := ed.get_base_editor() as CodeEdit
	if ce == null:
		return null
	var selection = null
	if ce.has_selection():
		selection = {"from_line": ce.get_selection_from_line() + 1, "to_line": ce.get_selection_to_line() + 1,
			"text": ce.get_selected_text().left(4000)}
	return {
		"path": scr.resource_path,
		"cursor_line": ce.get_caret_line() + 1,
		"cursor_column": ce.get_caret_column() + 1,
		"selection": selection,
		"unsaved": ce.get_version() != ce.get_saved_version(),
	}


## Text of a script open in the script editor (any tab), or null.
func _current_buffer(path: String):
	var ce: CodeEdit = editing._open_code_edit(path)
	return ce.text if ce != null else null


# Reads a script open in the script editor from its buffer (possibly unsaved; M2: any tab, so an
# AI edit that is not saved yet is what the model sees); other files from disk.
func _script_read(args: Dictionary) -> Dictionary:
	var path := str(args.get("path", ""))
	var why: String = Editing.Paths.check_on_disk(path)
	if not why.is_empty():
		return _err("PATH_OUTSIDE_PROJECT", UI.t("不能读取 %s：%s") % [path, why])
	# project.godot: input map, autoloads, main scene (M2 step 7: models looked for it and gave up)
	if not path.get_extension().to_lower() in READ_EXTENSIONS and path != "res://project.godot":
		return _err("INVALID_ARGUMENT", "not a readable text file: %s" % path)
	var text = _current_buffer(path)
	var from_buffer: bool = text != null
	if not from_buffer:
		if not FileAccess.file_exists(path):
			return _err("INVALID_ARGUMENT", "file not found: %s" % path)
		text = Editing.as_edited(FileAccess.get_file_as_string(path))
	var lines: PackedStringArray = text.split("\n")
	if text.ends_with("\n"):
		lines.resize(lines.size() - 1)
	var count := lines.size()
	var from_line := clampi(int(args.get("from_line", 1)), 1, max(count, 1))
	var to_line := clampi(int(args.get("to_line", count)), from_line - 1, count)
	var truncated := false
	if to_line - from_line + 1 > MAX_READ_LINES:
		to_line = from_line + MAX_READ_LINES - 1
		truncated = true
	var out := PackedStringArray()
	for i in range(from_line - 1, to_line):
		out.append("%d\t%s" % [i + 1, lines[i]])
	return _ok({"path": path, "text": "\n".join(out), "sha256": text.sha256_text(), "line_count": count,
		"from_line": from_line, "to_line": to_line, "from_buffer": from_buffer, "truncated": truncated})


# --- tools ---------------------------------------------------------------

func _scene_inspect(args: Dictionary) -> Dictionary:
	var sp := str(args.get("scene_path", ""))
	var got := _inspect_root(sp)
	if got.has("error"):
		return got["error"]
	var root: Node = got["root"]
	var nodes: Array = []
	_walk(root, root, nodes)
	var path := sp if not sp.is_empty() else root.scene_file_path
	if got["temp"]:
		root.free()
	return _ok({"scene_path": path, "nodes": nodes})


func _walk(root: Node, n: Node, out: Array) -> void:
	var script = n.get_script()
	out.append({
		"path": str(root.get_path_to(n)),
		"name": str(n.name),
		"type": n.get_class(),
		"owner_ok": n == root or n.owner == root,
		"script": script.resource_path if script != null else "",
	})
	for c in n.get_children():
		_walk(root, c, out)


func _node_inspect(args: Dictionary) -> Dictionary:
	var got := _inspect_root(str(args.get("scene_path", "")))
	if got.has("error"):
		return got["error"]
	var root: Node = got["root"]
	var node := root.get_node_or_null(NodePath(str(args.get("node_path", "."))))
	var out: Dictionary
	if node == null:
		out = _err("INVALID_ARGUMENT", "node not found: %s" % str(args.get("node_path", "")))
	else:
		var props := {}
		for p in args.get("properties", []):
			if _has_property(node, str(p)):
				props[str(p)] = _encode(node.get(str(p)))
		out = _ok({"node_path": str(root.get_path_to(node)), "type": node.get_class(), "properties": props})
	if got["temp"]:
		root.free()
	return out


## The scene to read (M4): the active scene, a scene open in another tab (its live tree, unsaved
## changes included), or - without switching the editor - an instance loaded from disk and freed after.
## {"root", "temp"} or {"error"}.
func _inspect_root(scene_path: String) -> Dictionary:
	var active := EditorInterface.get_edited_scene_root()
	if scene_path.is_empty() or (active != null and active.scene_file_path == scene_path):
		if active == null:
			return {"error": _err("INVALID_ARGUMENT", UI.t("没有打开的场景；请用 scene_path 指明场景"))}
		return {"root": active, "temp": false}
	var why: String = Editing.Paths.check_on_disk(scene_path)
	if not why.is_empty():
		return {"error": _err("PATH_OUTSIDE_PROJECT", UI.t("不能读取 %s：%s") % [scene_path, why])}
	for r in EditorInterface.get_open_scene_roots():
		if r != null and r.scene_file_path == scene_path:
			return {"root": r, "temp": false}
	if not scene_path.get_extension().to_lower() in ["tscn", "scn"] or not ResourceLoader.exists(scene_path):
		return {"error": _err("INVALID_ARGUMENT", UI.t("场景不存在：%s") % scene_path)}
	var packed := ResourceLoader.load(scene_path, "PackedScene") as PackedScene
	var inst: Node = packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE) if packed != null else null
	if inst == null:
		return {"error": _err("ENGINE_ERROR", UI.t("无法加载场景：%s") % scene_path)}
	return {"root": inst, "temp": true}


func _scene_open(args: Dictionary) -> Dictionary:
	var path := str(args.get("scene_path", ""))
	if not path.begins_with("res://") or not ResourceLoader.exists(path):
		return _err("INVALID_ARGUMENT", "scene not found: %s" % path)
	EditorInterface.open_scene_from_path(path)
	bump()
	var root := EditorInterface.get_edited_scene_root()
	return _ok({"active_scene": root.scene_file_path if root != null else ""})


func _scene_save() -> Dictionary:
	var err := EditorInterface.save_scene()
	bump()
	return _ok({"error": err, "error_string": error_string(err)})


func _scene_close() -> Dictionary:
	if not EditorInterface.has_method("close_scene"):
		return _err("UNSUPPORTED_OPERATION", "EditorInterface.close_scene not available")
	var err: Error = EditorInterface.close_scene()
	bump()
	return _ok({"error": err, "open_scenes": Array(EditorInterface.get_open_scenes())})


func _undo() -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _err("INVALID_ARGUMENT", "no edited scene")
	var ur := plugin.get_undo_redo()
	var history: UndoRedo = ur.get_history_undo_redo(ur.get_object_history_id(root))
	var action := history.get_current_action_name()
	var done := history.undo()
	bump()
	return _ok({"undone": done, "action": action})


# --- helpers ---------------------------------------------------------------

func _root_for(scene_path: String) -> Node:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return null
	if scene_path.is_empty() or root.scene_file_path == scene_path:
		return root
	return null


func _has_property(obj: Object, prop: String) -> bool:
	for p in obj.get_property_list():
		if p["name"] == prop:
			return true
	return false


func _decode(v) -> Dictionary:
	if typeof(v) != TYPE_DICTIONARY or not v.has("type"):
		return {"ok": false, "message": "value must be a typed object {type: ...}"}
	match str(v["type"]):
		"Vector2":
			if not (v.has("x") and v.has("y")):
				return {"ok": false, "message": "Vector2 needs x and y"}
			return {"ok": true, "value": Vector2(float(v["x"]), float(v["y"]))}
		"Color":
			return {"ok": true, "value": Color(float(v.get("r", 0)), float(v.get("g", 0)), float(v.get("b", 0)), float(v.get("a", 1)))}
		"int":
			return {"ok": true, "value": int(v.get("value", 0))}
		"float":
			return {"ok": true, "value": float(v.get("value", 0.0))}
		"bool":
			return {"ok": true, "value": bool(v.get("value", false))}
		"String":
			return {"ok": true, "value": str(v.get("value", ""))}
		"PackedVector2Array":
			var items = v.get("items", [])
			if typeof(items) != TYPE_ARRAY or items.size() > 1024:
				return {"ok": false, "message": "PackedVector2Array needs items (at most 1024 points)"}
			var out := PackedVector2Array()
			for it in items:
				if typeof(it) != TYPE_DICTIONARY or not (it.has("x") and it.has("y")):
					return {"ok": false, "message": "each point needs x and y"}
				out.append(Vector2(float(it["x"]), float(it["y"])))
			return {"ok": true, "value": out}
		"Resource":
			return _new_resource(v)
	return {"ok": false, "message": "unsupported value type: %s" % str(v["type"])}


## M5: a new embedded resource (saved inside the scene), e.g. the RectangleShape2D a CollisionShape2D needs.
## Only plain, instantiable Resource classes: never scripts, scenes, extensions or other code-carrying resources.
const RESOURCE_DENY := ["Script", "PackedScene", "GDExtension", "Shader", "ShaderInclude", "JSON", "Translation",
	"ResourceImporter", "EditorSettings", "Environment", "World3D", "World2D"]


func _new_resource(v: Dictionary) -> Dictionary:
	var cls := str(v.get("class", ""))
	if not ClassDB.class_exists(cls) or not ClassDB.is_parent_class(cls, "Resource") or not ClassDB.can_instantiate(cls):
		return {"ok": false, "message": UI.t("%s 不是可以新建的资源类型") % cls}
	for d in RESOURCE_DENY:
		if cls == d or ClassDB.is_parent_class(cls, d):
			return {"ok": false, "message": UI.t("不能用这种方式新建 %s") % cls}
	var res: Resource = ClassDB.instantiate(cls)
	var props = v.get("properties", {})
	if typeof(props) != TYPE_DICTIONARY:
		return {"ok": false, "message": UI.t("properties 必须是对象")}
	for key in props:
		var prop := str(key)
		if prop in ["script", "resource_path", "resource_local_to_scene"] or not _has_property(res, prop):
			return {"ok": false, "message": UI.t("%s 没有可设置的属性 %s") % [cls, prop]}
		var pv = props[key]
		if typeof(pv) == TYPE_DICTIONARY and str(pv.get("type", "")) == "Resource":
			return {"ok": false, "message": UI.t("资源的属性不能再是新建的资源")}
		var d := _decode(pv)
		if not d["ok"]:
			return d
		var cur = res.get(prop)
		var value = d["value"]
		if cur != null and typeof(cur) != typeof(value):
			if typeof(cur) == TYPE_FLOAT and typeof(value) == TYPE_INT:
				value = float(value)
			else:
				return {"ok": false, "message": UI.t("%s.%s 的类型应为 %s") % [cls, prop, type_string(typeof(cur))]}
		res.set(prop, value)
	return {"ok": true, "value": res}


func _encode(v):
	match typeof(v):
		TYPE_NIL:
			return null
		TYPE_BOOL:
			return {"type": "bool", "value": v}
		TYPE_INT:
			return {"type": "int", "value": v}
		TYPE_FLOAT:
			return {"type": "float", "value": v}
		TYPE_STRING, TYPE_STRING_NAME:
			return {"type": "String", "value": str(v)}
		TYPE_VECTOR2:
			return {"type": "Vector2", "x": v.x, "y": v.y}
		TYPE_COLOR:
			return {"type": "Color", "r": v.r, "g": v.g, "b": v.b, "a": v.a}
		TYPE_PACKED_VECTOR2_ARRAY:
			if v.size() <= 1024:
				var items: Array = []
				for p in v:
					items.append({"x": p.x, "y": p.y})
				return {"type": "PackedVector2Array", "items": items}
		TYPE_OBJECT:
			if v == null:
				return null
			return {"type": "Object", "class": v.get_class(), "path": v.resource_path if v is Resource else ""}
	return {"type": type_string(typeof(v)), "repr": var_to_str(v)}


func _ok(result: Dictionary) -> Dictionary:
	return {"ok": true, "result": result}


func _err(code: String, message: String) -> Dictionary:
	return {"ok": false, "gf_code": code, "message": message}

@tool
extends RefCounted
## M0 ToolExecutor: executes editor tools on the main thread.
## Scene edits go through EditorUndoRedoManager so Ctrl+Z works.
## Tools prefixed "debug." exist only for M0 automated verification.

var plugin: EditorPlugin
var epoch := 0
var errors = null  # error_capture.gd instance, set by the plugin

const READ_EXTENSIONS := ["gd", "gdshader", "tscn", "tres", "cfg", "json", "md", "txt"]
const MAX_READ_LINES := 400


func _init(p: EditorPlugin) -> void:
	plugin = p


func bump(_a = null) -> void:
	epoch += 1


static func test_tools_enabled() -> bool:
	return OS.get_environment("GODOTFORGE_TEST_TOOLS") == "1"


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
			r = _node_add(args, label)
		"node.set_property":
			r = _node_set_property(args, label)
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


func _current_buffer(path: String):
	var se := EditorInterface.get_script_editor()
	if se == null or se.get_current_script() == null or se.get_current_script().resource_path != path:
		return null
	var ce := se.get_current_editor().get_base_editor() as CodeEdit
	return ce.text if ce != null else null


# Reads the current script from the editor buffer (possibly unsaved); other files from disk.
# Limitation (M1): other scripts open in background tabs are read from disk.
func _script_read(args: Dictionary) -> Dictionary:
	var path := str(args.get("path", ""))
	if not path.begins_with("res://") or ".." in path or path.begins_with("res://.godot/"):
		return _err("PATH_OUTSIDE_PROJECT", "path not allowed: %s" % path)
	if not path.get_extension().to_lower() in READ_EXTENSIONS:
		return _err("INVALID_ARGUMENT", "not a readable text file: %s" % path)
	var text = _current_buffer(path)
	var from_buffer: bool = text != null
	if not from_buffer:
		if not FileAccess.file_exists(path):
			return _err("INVALID_ARGUMENT", "file not found: %s" % path)
		text = FileAccess.get_file_as_string(path)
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
	var root := _root_for(str(args.get("scene_path", "")))
	if root == null:
		return _err("INVALID_ARGUMENT", "scene is not the active edited scene: %s" % str(args.get("scene_path", "")))
	var nodes: Array = []
	_walk(root, root, nodes)
	return _ok({"scene_path": root.scene_file_path, "nodes": nodes})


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
	var root := _root_for(str(args.get("scene_path", "")))
	if root == null:
		return _err("INVALID_ARGUMENT", "scene is not the active edited scene")
	var node := root.get_node_or_null(NodePath(str(args.get("node_path", "."))))
	if node == null:
		return _err("INVALID_ARGUMENT", "node not found: %s" % str(args.get("node_path", "")))
	var props := {}
	for p in args.get("properties", []):
		if _has_property(node, str(p)):
			props[str(p)] = _encode(node.get(str(p)))
	return _ok({"node_path": str(root.get_path_to(node)), "type": node.get_class(), "properties": props})


func _node_add(args: Dictionary, label: String) -> Dictionary:
	var root := _root_for(str(args.get("scene_path", "")))
	if root == null:
		return _err("INVALID_ARGUMENT", "scene is not the active edited scene")
	var parent := root.get_node_or_null(NodePath(str(args.get("parent_path", "."))))
	if parent == null:
		return _err("INVALID_ARGUMENT", "parent not found")
	var type := str(args.get("type", ""))
	if not ClassDB.class_exists(type) or not ClassDB.is_parent_class(type, "Node") or not ClassDB.can_instantiate(type):
		return _err("INVALID_ARGUMENT", "not an instantiable Node type: %s" % type)
	var node_name := str(args.get("name", ""))
	if node_name.is_empty() or node_name.validate_node_name() != node_name:
		return _err("INVALID_ARGUMENT", "invalid node name: %s" % node_name)
	if parent.has_node(NodePath(node_name)):
		return _err("INVALID_ARGUMENT", "a child named %s already exists" % node_name)
	var n: Node = ClassDB.instantiate(type)
	n.name = node_name
	var ur := plugin.get_undo_redo()
	ur.create_action(label, UndoRedo.MERGE_DISABLE, root)
	ur.add_do_method(parent, "add_child", n, true)
	ur.add_do_property(n, "owner", root)
	ur.add_do_reference(n)
	ur.add_undo_method(parent, "remove_child", n)
	ur.commit_action()
	bump()
	return _ok({"node_path": str(root.get_path_to(n)), "undo_label": label})


func _node_set_property(args: Dictionary, label: String) -> Dictionary:
	var root := _root_for(str(args.get("scene_path", "")))
	if root == null:
		return _err("INVALID_ARGUMENT", "scene is not the active edited scene")
	var node := root.get_node_or_null(NodePath(str(args.get("node_path", "."))))
	if node == null:
		return _err("INVALID_ARGUMENT", "node not found")
	var prop := str(args.get("property", ""))
	if not _has_property(node, prop):
		return _err("INVALID_ARGUMENT", "property not found: %s" % prop)
	var decoded := _decode(args.get("value"))
	if not decoded["ok"]:
		return _err("INVALID_ARGUMENT", decoded["message"])
	var old_value = node.get(prop)
	var new_value = decoded["value"]
	if old_value != null and typeof(old_value) != typeof(new_value):
		if not (typeof(old_value) == TYPE_FLOAT and typeof(new_value) == TYPE_INT):
			return _err("INVALID_ARGUMENT", "type mismatch for %s: expected %s" % [prop, type_string(typeof(old_value))])
		new_value = float(new_value)
	var ur := plugin.get_undo_redo()
	ur.create_action(label, UndoRedo.MERGE_DISABLE, root)
	ur.add_do_property(node, prop, new_value)
	ur.add_undo_property(node, prop, old_value)
	ur.commit_action()
	bump()
	return _ok({"node_path": str(root.get_path_to(node)), "old": _encode(old_value), "new": _encode(new_value), "undo_label": label})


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
	return {"ok": false, "message": "unsupported value type: %s" % str(v["type"])}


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
		TYPE_OBJECT:
			if v == null:
				return null
			return {"type": "Object", "class": v.get_class(), "path": v.resource_path if v is Resource else ""}
	return {"type": type_string(typeof(v)), "repr": var_to_str(v)}


func _ok(result: Dictionary) -> Dictionary:
	return {"ok": true, "result": result}


func _err(code: String, message: String) -> Dictionary:
	return {"ok": false, "gf_code": code, "message": message}

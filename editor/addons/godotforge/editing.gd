@tool
extends RefCounted
## Change groups (M2, GODOT.md 4.4-4.6, PROTOCOL 5.4): edit.apply / edit.undo and the edit tools.
##
## apply():
##   1. validate every operation that can be checked without earlier ones (paths, types, hashes,
##      old_text occurring exactly once, files to create not existing yet);
##   2. perform the operations IN ORDER, each returning a rollback; an operation may depend on an
##      earlier one (add a node, then set its property). If one fails, the earlier ones are rolled
##      back in reverse and nothing remains;
##   3. record: all scene changes become ONE EditorUndoRedoManager action, committed without
##      re-executing (they are already applied) - one Ctrl+Z in the scene editor undoes the group.
##      Script edits are one complex operation per script buffer (one Ctrl+Z in the script editor).
##      New files are reported as file_ops for the Runtime's ledger.
## Scene operations act on the scene open in the editor (M2 limitation): another scene_path is refused.
const UI := preload("res://addons/godotforge/ui.gd")

var ex  # tool_executor.gd

const Paths := preload("res://addons/godotforge/paths.gd")

const SCENE_TOOLS := ["node.add", "node.set_property", "node.reparent", "signal.connect", "script.attach", "resource.assign"]
const FILE_TOOLS := ["script.create", "scene.create"]
const PROJECT_TOOLS := ["input.configure", "project_setting.set"]   # M3: saved to project.godot at once
const ALL_TOOLS := SCENE_TOOLS + FILE_TOOLS + PROJECT_TOOLS + ["script.edit"]
const PROJECT_GODOT := "res://project.godot"
const MOUSE := {"left": MOUSE_BUTTON_LEFT, "right": MOUSE_BUTTON_RIGHT, "middle": MOUSE_BUTTON_MIDDLE}
const MOUSE_TEXT := {MOUSE_BUTTON_LEFT: "鼠标左键", MOUSE_BUTTON_RIGHT: "鼠标右键", MOUSE_BUTTON_MIDDLE: "鼠标中键"}


func _init(executor) -> void:
	ex = executor


# ---- groups ---------------------------------------------------------------------------
## ops: [{request_id, tool, arguments}]. Returns {"ok": true, "result": edit.apply result} or an error
## dictionary with "details" = {operation_index, request_id}.
func apply(ops: Array, label: String) -> Dictionary:
	var creating := {}
	for i in ops.size():
		var v := _validate(str(ops[i].get("tool", "")), ops[i].get("arguments", {}), creating)
		if not v["ok"]:
			return _fail(i, ops[i], v)
	var done: Array = []
	var scenes := {"original": _active_path(), "opened": []}
	for i in ops.size():
		var res: Dictionary = await _perform(str(ops[i]["tool"]), ops[i]["arguments"], label, scenes)
		if not res["ok"]:
			for j in range(done.size() - 1, -1, -1):
				done[j]["rollback"].call()
			for sp in scenes["opened"]:   # opened only for this group: its changes are rolled back, close it again
				EditorInterface.open_scene_from_path(sp)
				if _active_path() == sp:
					EditorInterface.close_scene()
			_restore_active(scenes["original"])
			return _fail(i, ops[i], res)
		done.append(res)
	var undo := {"scene_actions": [], "scripts": [], "file_ops": []}
	var settings: Array = []   # project.godot: the value each setting had BEFORE the group (first change wins)
	for d in done:
		if d.has("setting") and not settings.any(func(s): return s["name"] == d["setting"]["name"]):
			settings.append(d["setting"])
	if not settings.is_empty():
		var after := FileAccess.get_sha256(PROJECT_GODOT)
		undo["project_settings"] = settings.map(func(s): return {"name": s["name"], "before": s["before"], "after_sha256": after})
	# one Undo action per scene, recorded in that scene's history (the scene is made current for it)
	var order: Array = []
	var by_scene := {}
	for d in done:
		if d.has("record"):
			var sp: String = d["scene_root"].scene_file_path
			if not by_scene.has(sp):
				order.append(sp)
				by_scene[sp] = []
			by_scene[sp].append(d)
	var ur: EditorUndoRedoManager = ex.plugin.get_undo_redo()
	for sp in order:
		var root: Node = by_scene[sp][0]["scene_root"]
		if EditorInterface.get_edited_scene_root() != root:
			EditorInterface.open_scene_from_path(sp)
		ur.create_action(label, UndoRedo.MERGE_DISABLE, root)
		for d in by_scene[sp]:
			d["record"].call(ur)
		ur.commit_action(false)   # already applied: only record do / undo
		undo["scene_actions"].append({"scene_path": sp, "undo_label": label})
	_restore_active(scenes["original"])
	for d in done:
		if d.has("script"):
			# several edits of one script in a group: keep the last state
			undo["scripts"] = undo["scripts"].filter(func(s): return s["path"] != d["script"]["path"])
			undo["scripts"].append(d["script"])
		if d.has("file_op"):
			undo["file_ops"].append(d["file_op"])
	ex.bump()
	var results: Array = []
	for i in ops.size():
		var r: Dictionary = done[i]["result"]
		r["new_epoch"] = ex.epoch
		results.append({"request_id": str(ops[i]["request_id"]), "tool": str(ops[i]["tool"]), "result": r})
	# M7 (G7-2): the lines an AI script edit wrote are coloured in the script editor until the text changes again
	if ex.plugin.has_method("ai_wrote_lines"):
		for i in ops.size():
			if str(ops[i]["tool"]) == "script.edit" and done[i]["result"].get("in_buffer", false):
				var r: Dictionary = done[i]["result"]
				ex.plugin.ai_wrote_lines(str(r["path"]), int(r["from_line"]), int(r["to_line"]))
	var out := {"results": results, "undo": undo}
	if not scenes["opened"].is_empty():
		out["opened_scenes"] = scenes["opened"]
	return ex._ok(out)


func _active_path() -> String:
	var root := EditorInterface.get_edited_scene_root()
	return root.scene_file_path if root != null else ""


## Back to the scene the developer was working in (cross-scene groups switch scenes while applying).
func _restore_active(original: String) -> void:
	if not original.is_empty() and _active_path() != original and original in Array(EditorInterface.get_open_scenes()):
		EditorInterface.open_scene_from_path(original)


## The scene a scene tool changes, made current in the editor: opened (or switched to) when it is not.
func _edit_scene(a: Dictionary, scenes: Dictionary) -> Node:
	var target := str(a.get("scene_path", ""))
	var root := EditorInterface.get_edited_scene_root()
	if target.is_empty() or (root != null and root.scene_file_path == target):
		return root
	var was_open := target in Array(EditorInterface.get_open_scenes())
	EditorInterface.open_scene_from_path(target)
	root = EditorInterface.get_edited_scene_root()
	if root == null or root.scene_file_path != target:
		return null
	if not was_open:
		scenes["opened"].append(target)
	return root


## Undo an applied group: each part only if it is still exactly as the group left it.
func undo(info: Dictionary) -> Dictionary:
	var parts: Array = []
	var original := _active_path()
	for a in info.get("scene_actions", []):
		parts.append(_undo_scene(str(a["scene_path"]), str(a["undo_label"])))
	_restore_active(original)
	for s in info.get("scripts", []):
		parts.append(_undo_script(str(s["path"]), str(s["after_sha256"])))
	for f in info.get("file_ops", []):
		parts.append(_undo_file(f))
	if not info.get("project_settings", []).is_empty():
		parts.append(_undo_settings(info["project_settings"]))
	ex.bump()
	return ex._ok({"parts": parts})


func _undo_scene(scene_path: String, label: String) -> Dictionary:
	var part := {"kind": "scene", "target": scene_path, "status": "skipped"}
	var root := EditorInterface.get_edited_scene_root()
	if root == null or root.scene_file_path != scene_path:
		if not scene_path in Array(EditorInterface.get_open_scenes()):
			part["reason"] = UI.t("场景已关闭，编辑器撤销历史已随之丢失")
			return part
		EditorInterface.open_scene_from_path(scene_path)
		root = EditorInterface.get_edited_scene_root()
	var ur: EditorUndoRedoManager = ex.plugin.get_undo_redo()
	var history := ur.get_history_undo_redo(ur.get_object_history_id(root))
	if history.get_current_action_name() != label:
		part["reason"] = UI.t("该场景最近的一次修改不是这组修改（之后又有修改，或已经撤销）")
		return part
	history.undo()
	part["status"] = "undone"
	return part


func _undo_script(path: String, after: String) -> Dictionary:
	var part := {"kind": "script", "target": path, "status": "skipped"}
	var ce := _open_code_edit(path)
	if ce == null:
		part["reason"] = UI.t("脚本已关闭，它的撤销记录已随之丢失")
	elif ce.text.sha256_text() != after:
		part["reason"] = UI.t("脚本在应用之后又被修改过，未覆盖")
	else:
		ce.undo()
		part["status"] = "undone"
	return part


func _undo_file(op: Dictionary) -> Dictionary:
	var path := str(op["path"])
	var part := {"kind": "file", "target": path, "status": "skipped"}
	if str(op.get("op", "")) != "create":
		part["reason"] = UI.t("只撤销新建的文件")
	elif not FileAccess.file_exists(path):
		part["reason"] = UI.t("文件已不存在")
	elif FileAccess.get_sha256(path) != str(op["after_sha256"]):
		part["reason"] = UI.t("文件在新建之后又被修改过，未删除")
	else:
		DirAccess.remove_absolute(ProjectSettings.globalize_path(path))
		EditorInterface.get_resource_filesystem().update_file(path)
		part["status"] = "undone"
	return part


## project.godot settings back to their values before the group - only if the file is unchanged since.
func _undo_settings(settings: Array) -> Dictionary:
	var part := {"kind": "project_setting", "target": PROJECT_GODOT, "status": "skipped"}
	if FileAccess.get_sha256(PROJECT_GODOT) != str(settings[0]["after_sha256"]):
		part["reason"] = UI.t("project.godot 在应用之后又被修改过，未覆盖")
		return part
	for s in settings:
		ProjectSettings.set_setting(str(s["name"]), null if s["before"] == null else str_to_var(str(s["before"])))
	ProjectSettings.save()
	part["status"] = "undone"
	return part


# ---- 1. validation (no changes) -----------------------------------------------------------
func _validate(tool: String, a: Dictionary, creating: Dictionary) -> Dictionary:
	if not tool in ALL_TOOLS:
		return ex._err("UNSUPPORTED_OPERATION", "not an edit tool: %s" % tool)
	if tool in SCENE_TOOLS:
		var root := EditorInterface.get_edited_scene_root()
		var sp := str(a.get("scene_path", ""))
		if root == null and sp.is_empty():
			return ex._err("INVALID_ARGUMENT", UI.t("没有打开的场景；请用 scene_path 指明要修改的场景"))
		var target := sp if not sp.is_empty() else root.scene_file_path
		var scene_why := "" if target.is_empty() else Paths.check_on_disk(target, true)
		if not scene_why.is_empty():
			return ex._err("PATH_OUTSIDE_PROJECT", UI.t("不能修改 %s：%s") % [target, scene_why])
		# another scene (M4): opened when the group is performed; it must exist, or be created earlier in the group
		var active := root.scene_file_path if root != null else ""
		if target != active and not (target in Array(EditorInterface.get_open_scenes()) or creating.has(target)
				or (target.get_extension().to_lower() in ["tscn", "scn"] and ResourceLoader.exists(target))):
			return ex._err("INVALID_ARGUMENT", UI.t("场景不存在：%s") % target)
	match tool:
		"script.edit":
			var path := str(a.get("path", ""))
			var why := Paths.check_on_disk(path, true)
			if not why.is_empty():
				return ex._err("PATH_OUTSIDE_PROJECT", UI.t("不能修改 %s：%s") % [path, why])
			if creating.has(path) or creating.has("edited:" + path):
				# created or already edited earlier in this group: its text exists only after those
				# operations, so the check happens when this one is performed
				return {"ok": true}
			creating["edited:" + path] = true
			if not FileAccess.file_exists(path) and _open_code_edit(path) == null:
				return ex._err("INVALID_ARGUMENT", UI.t("脚本不存在：%s") % path)
			var ce := _open_code_edit(path)
			var text: String = ce.text if ce != null else as_edited(FileAccess.get_file_as_string(path))
			return _check_edit_text(text, a)
		"script.create", "scene.create":
			var path := str(a.get("path", ""))
			var why := Paths.check_on_disk(path, true)
			if not why.is_empty():
				return ex._err("PATH_OUTSIDE_PROJECT", UI.t("不能创建 %s：%s") % [path, why])
			if FileAccess.file_exists(path) or creating.has(path):
				return ex._err("INVALID_ARGUMENT", UI.t("文件已存在：%s（新建工具不会覆盖文件）") % path)
			creating[path] = true
			if tool == "scene.create":
				return _check_class(str(a.get("root_type", "")), "Node")
		"node.add":
			return _check_class(str(a.get("type", "")), "Node")
		"node.set_property":
			var d: Dictionary = ex._decode(a.get("value"))
			if not d["ok"]:
				return ex._err("INVALID_ARGUMENT", d["message"])
		"script.attach":
			var sp := str(a.get("script_path", ""))
			if not _res_ok(sp) or not (FileAccess.file_exists(sp) or creating.has(sp)):
				return ex._err("INVALID_ARGUMENT", UI.t("脚本不存在：%s") % sp)
		"resource.assign":
			var rp := str(a.get("resource_path", ""))
			if not _res_ok(rp) or not (ResourceLoader.exists(rp) or creating.has(rp)):
				return ex._err("INVALID_ARGUMENT", UI.t("资源不存在：%s") % rp)
		"input.configure":
			for e in a.get("events", []):
				if _input_event(e) == null:
					return ex._err("INVALID_ARGUMENT", UI.t("无法识别的按键或按钮：%s") % JSON.stringify(e))
		"project_setting.set":
			var name := str(a.get("name", ""))
			if name.begins_with("autoload/") or name.begins_with("input/") or name.begins_with("editor_plugins/"):
				return ex._err("UNSUPPORTED_OPERATION", UI.t("%s 不能用 project_setting.set 修改") % name)
			if not ProjectSettings.has_setting(name):
				return ex._err("INVALID_ARGUMENT", UI.t("没有这项项目设置：%s") % name)
			if typeof(a.get("value")) == TYPE_DICTIONARY and str(a["value"].get("type", "")) == "Resource":
				return ex._err("INVALID_ARGUMENT", UI.t("项目设置不能是新建的资源"))
			var d: Dictionary = ex._decode(a.get("value"))
			if not d["ok"]:
				return ex._err("INVALID_ARGUMENT", d["message"])
			var cur = ProjectSettings.get_setting(name)
			var numeric := [TYPE_INT, TYPE_FLOAT]
			if cur != null and typeof(cur) != typeof(d["value"]) and not (typeof(cur) in numeric and typeof(d["value"]) in numeric):
				return ex._err("INVALID_ARGUMENT", UI.t("%s 的类型是 %s，给的是 %s") % [name, type_string(typeof(cur)), type_string(typeof(d["value"]))])
	return {"ok": true}


## A file's text as the script editor holds it once opened: the CodeEdit drops "\r", so a script saved with
## Windows line endings (CRLF) is read, hashed and matched with "\n" - otherwise the model's old_text (copied
## without the invisible "\r") never matches, and the hash would not match the buffer the edit is applied to.
## Found in the M6 models CI: a CRLF script made every script.edit fail.
static func as_edited(disk_text: String) -> String:
	return disk_text.replace("\r\n", "\n")


func _check_edit_text(text: String, a: Dictionary) -> Dictionary:
	var expected := str(a.get("expected_sha256", ""))
	if not expected.is_empty() and text.sha256_text() != expected:
		return ex._err("EDITOR_STATE_CHANGED", UI.t("脚本在提出修改之后已经变化：%s") % str(a.get("path", "")))
	var old_text := str(a.get("old_text", ""))
	var n := text.count(old_text) if not old_text.is_empty() else 0
	if n == 0:
		return ex._err("INVALID_ARGUMENT", UI.t("old_text 在 %s 中找不到（需要逐字一致，且不含行号前缀）") % str(a.get("path", "")))
	if n > 1:
		return ex._err("INVALID_ARGUMENT", UI.t("old_text 在 %s 中出现了 %d 次，请包含更多上下文使其唯一") % [str(a.get("path", "")), n])
	return {"ok": true}


func _check_class(type: String, base: String) -> Dictionary:
	if not ClassDB.class_exists(type) or not ClassDB.is_parent_class(type, base) or not ClassDB.can_instantiate(type):
		return ex._err("INVALID_ARGUMENT", "not an instantiable %s type: %s" % [base, type])
	return {"ok": true}


static func _res_ok(path: String) -> bool:
	return Paths.check_on_disk(path).is_empty()


# ---- 2. perform (each returns result + rollback; scene ops also a recorder) ---------------
func _perform(tool: String, a: Dictionary, label: String, scenes: Dictionary) -> Dictionary:
	match tool:
		"script.edit":
			return await _script_edit(a)
		"script.create":
			return _create_file(str(a["path"]), str(a["content"]))
		"scene.create":
			return _scene_create(a)
		"input.configure":
			return _input_configure(a)
		"project_setting.set":
			return _project_setting_set(a)
	var root := _edit_scene(a, scenes)
	if root == null:
		return ex._err("ENGINE_ERROR", UI.t("无法在编辑器中打开场景 %s") % str(a.get("scene_path", "")))
	var res: Dictionary
	match tool:
		"node.add":
			res = _node_add(root, a, label)
		"node.set_property":
			res = _set_property(root, a, label)
		"node.reparent":
			res = _reparent(root, a, label)
		"signal.connect":
			res = _signal_connect(root, a, label)
		"script.attach":
			res = _script_attach(root, a, label)
		"resource.assign":
			res = _resource_assign(root, a, label)
		_:
			return ex._err("UNSUPPORTED_OPERATION", tool)
	if res.get("ok", false):
		res["scene_root"] = root
	return res


# ---- project.godot (M3) ------------------------------------------------------------------
func _input_event(e):
	if typeof(e) != TYPE_DICTIONARY:
		return null
	match str(e.get("type", "")):
		"key":
			var code := OS.find_keycode_from_string(str(e.get("key", "")))
			if code == KEY_NONE:
				return null
			var k := InputEventKey.new()
			k.physical_keycode = code
			return k
		"mouse_button":
			if not MOUSE.has(str(e.get("button", ""))):
				return null
			var m := InputEventMouseButton.new()
			m.button_index = MOUSE[str(e["button"])]
			return m
		"joypad_button":
			var j := InputEventJoypadButton.new()
			j.button_index = int(e.get("button", 0))
			return j
	return null


static func _describe_event(ev) -> String:
	if ev is InputEventKey:
		var code: int = ev.physical_keycode if ev.physical_keycode != KEY_NONE else ev.keycode
		return OS.get_keycode_string(code)
	if ev is InputEventMouseButton:
		return UI.t(str(MOUSE_TEXT.get(ev.button_index, UI.t("鼠标按钮 %d") % ev.button_index)))
	if ev is InputEventJoypadButton:
		return UI.t("手柄按钮 %d") % ev.button_index
	return ev.get_class() if ev != null else "?"


## Writes project.godot; the rollback (a later operation of the group failed) restores and saves again.
func _save_setting(name: String, value) -> Dictionary:
	var had := ProjectSettings.has_setting(name)
	var old = ProjectSettings.get_setting(name) if had else null
	var before_sha := FileAccess.get_sha256(PROJECT_GODOT)
	ProjectSettings.set_setting(name, value)
	if ProjectSettings.save() != OK:
		ProjectSettings.set_setting(name, old)
		return ex._err("ENGINE_ERROR", UI.t("无法保存 project.godot"))
	return {"ok": true, "old": old, "had": had, "before_sha": before_sha, "after_sha": FileAccess.get_sha256(PROJECT_GODOT),
		"setting": {"name": name, "before": var_to_str(old) if had else null},
		"rollback": func():
			ProjectSettings.set_setting(name, old if had else null)
			ProjectSettings.save()}


func _input_configure(a: Dictionary) -> Dictionary:
	var action := str(a["action"])
	var name := "input/" + action
	var current = ProjectSettings.get_setting(name) if ProjectSettings.has_setting(name) else null
	var before_events: Array = current.get("events", []) if current is Dictionary else []
	var events: Array = [] if str(a.get("mode", "replace")) == "replace" else before_events.duplicate()
	for e in a["events"]:
		events.append(_input_event(e))
	var deadzone: float = float(a.get("deadzone", current.get("deadzone", 0.5) if current is Dictionary else 0.5))
	var s := _save_setting(name, {"deadzone": deadzone, "events": events})
	if not s["ok"]:
		return s
	var op := {"op": "write", "path": PROJECT_GODOT, "before_sha256": s["before_sha"], "after_sha256": s["after_sha"]}
	return {"ok": true, "setting": s["setting"], "rollback": s["rollback"],
		"result": {"action": action, "created": current == null, "file_ops": [op],
			"diff": {"kind": "input_action", "action": action, "events_before": before_events.map(_describe_event),
				"events_after": events.map(_describe_event)}}}


func _project_setting_set(a: Dictionary) -> Dictionary:
	var name := str(a["name"])
	var value = ex._decode(a["value"])["value"]
	var s := _save_setting(name, value)
	if not s["ok"]:
		return s
	var op := {"op": "write", "path": PROJECT_GODOT, "before_sha256": s["before_sha"], "after_sha256": s["after_sha"]}
	return {"ok": true, "setting": s["setting"], "rollback": s["rollback"],
		"result": {"name": name, "old": ex._encode(s["old"]), "new": ex._encode(value), "file_ops": [op],
			"diff": {"kind": "project_setting", "name": name, "old": ex._encode(s["old"]), "new": ex._encode(value)}}}


static func _line_count(s: String) -> int:
	if s.is_empty():
		return 0
	return s.count("\n") + (0 if s.ends_with("\n") else 1)


func _script_edit(a: Dictionary) -> Dictionary:
	var path := str(a["path"])
	var ce := await _code_edit(path)
	if ce == null:
		return ex._err("ENGINE_ERROR", UI.t("无法在脚本编辑器中打开 %s") % path)
	var text := ce.text
	var check := _check_edit_text(text, a)
	if not check["ok"]:
		return check
	var old_text := str(a["old_text"])
	var new_text := str(a["new_text"])
	var idx := text.find(old_text)
	var l0 := text.substr(0, idx).count("\n")
	var c0 := idx - (text.rfind("\n", idx - 1) + 1) if idx > 0 else 0
	var end := idx + old_text.length()
	var l1 := text.substr(0, end).count("\n")
	var c1 := end - (text.rfind("\n", end - 1) + 1) if end > 0 else 0
	var before := text.sha256_text()
	ce.begin_complex_operation()
	ce.remove_text(l0, c0, l1, c1)
	if not new_text.is_empty():
		ce.insert_text(new_text, l0, c0)
	ce.end_complex_operation()
	var after := ce.text.sha256_text()
	var from_line := l0 + 1
	var rollback := func():
		if ce.text.sha256_text() == after:
			ce.undo()
	return {"ok": true,
		"result": {"path": path, "before_sha256": before, "after_sha256": after, "from_line": from_line,
			"to_line": from_line + _line_count(new_text) - 1, "in_buffer": true,
			"diff": {"kind": "text", "path": path, "before_sha256": before, "after_sha256": after,
				"added": _line_count(new_text), "removed": _line_count(old_text), "new_file": false}},
		"script": {"path": path, "after_sha256": after},
		"rollback": rollback}


func _create_file(path: String, content: String) -> Dictionary:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(path.get_base_dir()))
	var tmp := path + ".gf_tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		return ex._err("ENGINE_ERROR", "cannot write %s: %s" % [path, error_string(FileAccess.get_open_error())])
	f.store_string(content)
	f.close()
	var err := DirAccess.rename_absolute(ProjectSettings.globalize_path(tmp), ProjectSettings.globalize_path(path))
	if err != OK:
		DirAccess.remove_absolute(ProjectSettings.globalize_path(tmp))
		return ex._err("ENGINE_ERROR", "cannot create %s: %s" % [path, error_string(err)])
	return _created(path, {"kind": "text", "path": path, "before_sha256": null, "added": _line_count(content),
		"removed": 0, "new_file": true}, "sha256")


func _scene_create(a: Dictionary) -> Dictionary:
	var path := str(a["path"])
	var root_node: Node = ClassDB.instantiate(str(a["root_type"]))
	root_node.name = str(a["root_name"])
	var packed := PackedScene.new()
	var err := packed.pack(root_node)
	root_node.free()
	if err == OK:
		DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(path.get_base_dir()))
		err = ResourceSaver.save(packed, path)
	if err != OK:
		return ex._err("ENGINE_ERROR", "cannot create %s: %s" % [path, error_string(err)])
	return _created(path, {"kind": "scene_create", "path": path, "root_type": str(a["root_type"]),
		"root_name": str(a["root_name"])}, "")


func _created(path: String, diff: Dictionary, hash_field: String) -> Dictionary:
	var sha := FileAccess.get_sha256(path)
	EditorInterface.get_resource_filesystem().update_file(path)
	if diff["kind"] == "text":
		diff["after_sha256"] = sha
	var op := {"op": "create", "path": path, "before_sha256": null, "after_sha256": sha}
	var rollback := func():
		if FileAccess.file_exists(path) and FileAccess.get_sha256(path) == sha:
			DirAccess.remove_absolute(ProjectSettings.globalize_path(path))
			EditorInterface.get_resource_filesystem().update_file(path)
	return {"ok": true, "result": {"path": path, "sha256": sha, "file_ops": [op], "diff": diff},
		"file_op": op, "rollback": rollback}


func _node(root: Node, path: String) -> Node:
	return root.get_node_or_null(NodePath(path)) if root != null else null


func _node_add(root: Node, a: Dictionary, label: String) -> Dictionary:
	var parent := _node(root, str(a.get("parent_path", ".")))
	if parent == null:
		return ex._err("INVALID_ARGUMENT", UI.t("父节点不存在：%s") % str(a.get("parent_path", "")))
	var node_name := str(a["name"])
	if node_name.validate_node_name() != node_name:
		return ex._err("INVALID_ARGUMENT", "invalid node name: %s" % node_name)
	if parent.has_node(NodePath(node_name)):
		return ex._err("INVALID_ARGUMENT", UI.t("%s 下已有名为 %s 的子节点") % [str(root.get_path_to(parent)), node_name])
	var n: Node = ClassDB.instantiate(str(a["type"]))
	n.name = node_name
	parent.add_child(n, true)
	n.owner = root
	var path := str(root.get_path_to(n))
	var record := func(ur: EditorUndoRedoManager):
		ur.add_do_method(parent, "add_child", n, true)
		ur.add_do_property(n, "owner", root)
		ur.add_do_reference(n)
		ur.add_undo_method(parent, "remove_child", n)
	var rollback := func():
		parent.remove_child(n)
		n.free()
	return {"ok": true,
		"result": {"node_path": path, "undo_label": label,
			"diff": {"kind": "node_add", "scene_path": root.scene_file_path, "node_path": path, "type": n.get_class()}},
		"record": record, "rollback": rollback}


func _property_change(root: Node, node: Node, prop: String, old_value, new_value, label: String) -> Dictionary:
	node.set(prop, new_value)
	var path := str(root.get_path_to(node))
	var record := func(ur: EditorUndoRedoManager):
		ur.add_do_property(node, prop, new_value)
		ur.add_undo_property(node, prop, old_value)
	var rollback := func():
		node.set(prop, old_value)
	return {"ok": true,
		"result": {"node_path": path, "undo_label": label,
			"diff": {"kind": "property", "scene_path": root.scene_file_path, "node_path": path, "property": prop,
				"old": ex._encode(old_value), "new": ex._encode(new_value)}},
		"record": record, "rollback": rollback}


func _set_property(root: Node, a: Dictionary, label: String) -> Dictionary:
	var node := _node(root, str(a.get("node_path", ".")))
	if node == null:
		return ex._err("INVALID_ARGUMENT", UI.t("节点不存在：%s") % str(a.get("node_path", "")))
	var prop := str(a["property"])
	if not ex._has_property(node, prop):
		return ex._err("INVALID_ARGUMENT", UI.t("%s 没有属性 %s") % [node.get_class(), prop])
	var new_value = ex._decode(a.get("value"))["value"]
	var old_value = node.get(prop)
	if new_value is Resource:
		# a new embedded resource must fit the property: an Object property whose hint names its base class
		var fits := false
		for info in node.get_property_list():
			if info["name"] == prop and info["type"] == TYPE_OBJECT:
				var bases: PackedStringArray = str(info["hint_string"]).split(",", false)
				fits = bases.is_empty() or Array(bases).any(func(b): return new_value.is_class(b.strip_edges()))
		if not fits:
			return ex._err("INVALID_ARGUMENT", UI.t("%s.%s 不能是 %s") % [node.get_class(), prop, new_value.get_class()])
	elif old_value != null and typeof(old_value) != typeof(new_value):
		if not (typeof(old_value) == TYPE_FLOAT and typeof(new_value) == TYPE_INT):
			return ex._err("INVALID_ARGUMENT", UI.t("%s 的类型应为 %s") % [prop, type_string(typeof(old_value))])
		new_value = float(new_value)
	var r := _property_change(root, node, prop, old_value, new_value, label)
	r["result"]["old"] = r["result"]["diff"]["old"]
	r["result"]["new"] = r["result"]["diff"]["new"]
	return r


func _reparent(root: Node, a: Dictionary, label: String) -> Dictionary:
	var node := _node(root, str(a["node_path"]))
	var new_parent := _node(root, str(a["new_parent_path"]))
	if node == null or new_parent == null:
		return ex._err("INVALID_ARGUMENT", UI.t("节点不存在"))
	if node == root:
		return ex._err("INVALID_ARGUMENT", UI.t("不能移动场景根节点"))
	if node.owner != root or not (new_parent == root or new_parent.owner == root):
		return ex._err("UNSUPPORTED_OPERATION", UI.t("节点属于实例化的子场景，请手动处理"))
	if new_parent == node or node.is_ancestor_of(new_parent) or new_parent == node.get_parent():
		return ex._err("INVALID_ARGUMENT", UI.t("无效的新父节点"))
	if new_parent.has_node(NodePath(str(node.name))):
		return ex._err("INVALID_ARGUMENT", UI.t("新父节点下已有同名节点 %s") % str(node.name))
	var keep := bool(a.get("keep_global_transform", true))
	var old_parent := node.get_parent()
	var old_index := node.get_index()
	var from_path := str(root.get_path_to(node))
	move_node(node, new_parent, keep, root, -1)
	var to_path := str(root.get_path_to(node))
	var record := func(ur: EditorUndoRedoManager):
		ur.add_do_method(self, "move_node", node, new_parent, keep, root, -1)
		ur.add_undo_method(self, "move_node", node, old_parent, keep, root, old_index)
	var rollback := func():
		move_node(node, old_parent, keep, root, old_index)
	return {"ok": true,
		"result": {"old_path": from_path, "new_path": to_path, "undo_label": label,
			"diff": {"kind": "node_move", "scene_path": root.scene_file_path, "from_path": from_path, "to_path": to_path}},
		"record": record, "rollback": rollback}


## Reparent keeping every node of the subtree owned by the scene root (reparenting clears owners).
func move_node(node: Node, parent: Node, keep: bool, root: Node, index: int) -> void:
	var owned: Array[Node] = []
	_collect_owned(node, root, owned)
	node.reparent(parent, keep)
	for n in owned:
		n.owner = root
	if index >= 0:
		parent.move_child(node, index)


func _collect_owned(n: Node, root: Node, out: Array[Node]) -> void:
	if n.owner == root:
		out.append(n)
	for c in n.get_children():
		_collect_owned(c, root, out)


func _signal_connect(root: Node, a: Dictionary, label: String) -> Dictionary:
	var source := _node(root, str(a["source_path"]))
	var target := _node(root, str(a["target_path"]))
	if source == null or target == null:
		return ex._err("INVALID_ARGUMENT", UI.t("节点不存在"))
	var sig := str(a["signal"])
	var method := str(a["method"])
	if not source.has_signal(sig):
		return ex._err("INVALID_ARGUMENT", UI.t("%s 没有信号 %s") % [source.get_class(), sig])
	var script := target.get_script() as Script
	var has_method := ClassDB.class_has_method(target.get_class(), method)
	if script != null:
		for m in script.get_script_method_list():
			has_method = has_method or str(m["name"]) == method
	if not has_method:
		return ex._err("INVALID_ARGUMENT", UI.t("目标节点的脚本中没有方法 %s（请先在脚本中添加）") % method)
	var callable := Callable(target, method)
	if source.is_connected(sig, callable):
		return ex._err("INVALID_ARGUMENT", UI.t("信号已经连接"))
	source.connect(sig, callable, CONNECT_PERSIST)
	var record := func(ur: EditorUndoRedoManager):
		ur.add_do_method(source, "connect", sig, callable, CONNECT_PERSIST)
		ur.add_undo_method(source, "disconnect", sig, callable)
	var rollback := func():
		source.disconnect(sig, callable)
	return {"ok": true,
		"result": {"undo_label": label,
			"diff": {"kind": "signal_connect", "scene_path": root.scene_file_path, "source_path": str(root.get_path_to(source)),
				"signal": sig, "target_path": str(root.get_path_to(target)), "method": method}},
		"record": record, "rollback": rollback}


func _script_attach(root: Node, a: Dictionary, label: String) -> Dictionary:
	var node := _node(root, str(a["node_path"]))
	if node == null:
		return ex._err("INVALID_ARGUMENT", UI.t("节点不存在：%s") % str(a["node_path"]))
	var sp := str(a["script_path"])
	var script := ResourceLoader.load(sp, "", ResourceLoader.CACHE_MODE_REPLACE) as Script
	if script == null:
		return ex._err("INVALID_ARGUMENT", UI.t("无法加载脚本：%s") % sp)
	var base := str(script.get_instance_base_type())
	if not base.is_empty() and not node.is_class(base):
		return ex._err("INVALID_ARGUMENT", UI.t("脚本的基类 %s 与节点类型 %s 不兼容") % [base, node.get_class()])
	var old_script = node.get_script()
	node.set_script(script)
	var path := str(root.get_path_to(node))
	var record := func(ur: EditorUndoRedoManager):
		ur.add_do_property(node, "script", script)
		ur.add_undo_property(node, "script", old_script)
	var rollback := func():
		node.set_script(old_script)
	return {"ok": true,
		"result": {"node_path": path, "undo_label": label,
			"diff": {"kind": "script_attach", "scene_path": root.scene_file_path, "node_path": path,
				"old_script": old_script.resource_path if old_script != null else "", "new_script": sp}},
		"record": record, "rollback": rollback}


func _resource_assign(root: Node, a: Dictionary, label: String) -> Dictionary:
	var node := _node(root, str(a["node_path"]))
	if node == null:
		return ex._err("INVALID_ARGUMENT", UI.t("节点不存在：%s") % str(a["node_path"]))
	var prop := str(a["property"])
	var info := {}
	for p in node.get_property_list():
		if p["name"] == prop:
			info = p
	if info.is_empty() or int(info["type"]) != TYPE_OBJECT or int(info["hint"]) != PROPERTY_HINT_RESOURCE_TYPE:
		return ex._err("INVALID_ARGUMENT", UI.t("%s 不是资源类型的属性") % prop)
	var res := ResourceLoader.load(str(a["resource_path"]))
	if res == null:
		return ex._err("INVALID_ARGUMENT", UI.t("无法加载资源：%s") % str(a["resource_path"]))
	var fits := false
	for t in str(info["hint_string"]).split(","):
		fits = fits or res.is_class(t.strip_edges())
	if not fits:
		return ex._err("INVALID_ARGUMENT", UI.t("资源类型 %s 不适合属性 %s（需要 %s）") % [res.get_class(), prop, str(info["hint_string"])])
	return _property_change(root, node, prop, node.get(prop), res, label)


# ---- script editor -------------------------------------------------------------------------
## The CodeEdit of an already open script, without opening anything.
func _open_code_edit(path: String) -> CodeEdit:
	var se := EditorInterface.get_script_editor()
	if se == null:
		return null
	var scripts := se.get_open_scripts()
	var editors := se.get_open_script_editors()
	for i in mini(scripts.size(), editors.size()):
		if scripts[i] != null and scripts[i].resource_path == path:
			return editors[i].get_base_editor() as CodeEdit
	return null


## Opens the script in the script editor if needed (the edit lands in its buffer and undo stack).
func _code_edit(path: String) -> CodeEdit:
	var ce := _open_code_edit(path)
	if ce != null:
		return ce
	var script := ResourceLoader.load(path)
	if script == null:
		return null
	# The resource cache can hold an older text than the file (changed by another program - an external editor,
	# git - while the script was not open; Godot only asks to reload when its window gets focus). Editing the
	# cached copy would put the old text into the buffer and lose that change when it is saved (M3 S-04 live
	# run). The file on disk is what the Runtime read and hashed: open that.
	var disk := FileAccess.get_file_as_string(path)
	if script is Script and FileAccess.file_exists(path) and (script as Script).source_code != disk:
		(script as Script).source_code = disk
		(script as Script).reload(true)
	EditorInterface.edit_script(script)
	for i in 30:
		await ex.plugin.get_tree().process_frame
		ce = _open_code_edit(path)
		if ce != null:
			return ce
	return null


func _fail(index: int, op: Dictionary, err: Dictionary) -> Dictionary:
	var e := err.duplicate()
	e["message"] = UI.t("第 %d 项（%s）：%s") % [index + 1, str(op.get("tool", "")), str(err.get("message", ""))]
	e["details"] = {"operation_index": index, "request_id": str(op.get("request_id", ""))}
	return e

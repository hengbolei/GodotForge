@tool
extends RefCounted
## Batch transactions, editor side (M4 steps 5 / 6; PROTOCOL 5.6):
##   fs.status       before a commit: which affected files are open, which have unsaved changes (R-02)
##   fs.refresh      after a commit / restore: reimport the files, reload open scenes without unsaved
##                   changes (their Undo history starts over), reload open scripts
##   candidate.scene scene operations on a scene of the candidate workspace - see below.
##   fs.unsaved      validation (M5): the text of unsaved scripts and scenes, for the validation copy
##
## candidate.scene runs here, in the editor process, and not in a headless Godot: loading a scene in a
## headless Godot runs the project's scripts (_static_init, _init) even with --editor, while in the
## editor only @tool scripts run - the same as opening the scene. The scene is loaded from a temporary
## file under .godot/godotforge/ (never into the resource cache), changed as an instance that is never
## opened or added to the tree, packed and returned as text. The open scenes and the Undo history are
## not touched. The scene's uid line is kept, so references by uid keep working after the commit.
const UI := preload("res://addons/godotforge/ui.gd")

const Paths := preload("res://addons/godotforge/paths.gd")
const TMP_DIR := "res://.godot/godotforge"
const SCENE_TOOLS := ["node.add", "node.set_property", "node.reparent", "signal.connect", "script.attach", "resource.assign"]

var ex   # tool_executor.gd


func _init(executor) -> void:
	ex = executor


# ---- fs.status / fs.refresh --------------------------------------------------------------------
func _unsaved_scripts() -> Array:
	var se := EditorInterface.get_script_editor()
	return Array(se.get_unsaved_files()) if se != null else []


func fs_status(params: Dictionary) -> Dictionary:
	var open_scenes := Array(EditorInterface.get_open_scenes())
	var unsaved_scenes := Array(EditorInterface.get_unsaved_scenes())
	var unsaved_scripts := _unsaved_scripts()
	var files: Array = []
	for p in params.get("paths", []):
		var path := str(p)
		var is_open: bool = path in open_scenes or ex.editing._open_code_edit(path) != null
		var unsaved: bool = path in unsaved_scenes or path in unsaved_scripts
		var ce: CodeEdit = ex.editing._open_code_edit(path)
		if ce != null and ce.get_version() != ce.get_saved_version():
			unsaved = true
		files.append({"path": path, "open": is_open, "unsaved": unsaved})
	return ex._ok({"files": files, "new_epoch": ex.epoch})


func fs_refresh(params: Dictionary) -> Dictionary:
	var fs := EditorInterface.get_resource_filesystem()
	var open_scenes := Array(EditorInterface.get_open_scenes())
	var unsaved := Array(EditorInterface.get_unsaved_scenes())
	var reload_scenes: bool = params.get("reload_scenes", true)
	var reloaded: Array = []
	var skipped: Array = []
	var scripts_changed := false
	var n := 0
	for p in params.get("paths", []):
		var path := str(p)
		if not Paths.check(path).is_empty():
			skipped.append({"path": path, "reason": UI.t("路径不允许")})
			continue
		fs.update_file(path)
		n += 1
		if path.get_extension() in ["gd", "gdshader"]:
			scripts_changed = true
			if ResourceLoader.has_cached(path):
				ResourceLoader.load(path, "", ResourceLoader.CACHE_MODE_REPLACE)
		elif path in open_scenes:
			if path in unsaved:
				skipped.append({"path": path, "reason": UI.t("场景有未保存的修改，没有重新加载")})
			elif reload_scenes:
				EditorInterface.reload_scene_from_path(path)
				reloaded.append(path)
	if scripts_changed and EditorInterface.get_script_editor() != null:
		EditorInterface.get_script_editor().reload_open_files()
	ex.bump()
	return ex._ok({"refreshed": n, "reloaded_scenes": reloaded, "skipped": skipped, "new_epoch": ex.epoch})


# ---- fs.unsaved (M5) ---------------------------------------------------------------------------
## The current text of every script and scene with unsaved changes, for the validation copy. Nothing is
## saved and nothing open changes: scripts come from their editor buffers, scenes are packed from their
## open trees (the same way candidate.scene packs) and keep their own uid.
func fs_unsaved(params: Dictionary) -> Dictionary:
	var budget := int(params.get("max_bytes", 20000000))
	var files: Array = []
	var skipped: Array = []
	var used := 0
	var scripts: Array = []
	for p in _unsaved_scripts():
		if not str(p) in scripts:
			scripts.append(str(p))
	var se := EditorInterface.get_script_editor()
	if se != null:
		for s in se.get_open_scripts():
			if s != null and not s.resource_path.is_empty() and not s.resource_path in scripts:
				var ce: CodeEdit = ex.editing._open_code_edit(s.resource_path)
				if ce != null and ce.get_version() != ce.get_saved_version():
					scripts.append(s.resource_path)
	var entries: Array = []
	for path in scripts:
		entries.append({"path": path, "kind": "script"})
	var roots := {}
	for r in EditorInterface.get_open_scene_roots():
		if r != null:
			roots[r.scene_file_path] = r
	for path in EditorInterface.get_unsaved_scenes():
		entries.append({"path": str(path), "kind": "scene"})
	for e in entries:
		var path: String = e["path"]
		if path.is_empty() or not path.begins_with("res://"):
			skipped.append({"path": path if not path.is_empty() else UI.t("(未命名)"), "reason": UI.t("还没有保存过的新文件，验证副本中没有它")})
			continue
		var why := Paths.check(path)
		if not why.is_empty():
			skipped.append({"path": path, "reason": why})
			continue
		var text := ""
		if e["kind"] == "script":
			var ce: CodeEdit = ex.editing._open_code_edit(path)
			if ce == null:
				skipped.append({"path": path, "reason": UI.t("脚本没有在脚本编辑器中打开")})
				continue
			text = ce.text
		else:
			if path.get_extension().to_lower() != "tscn":
				skipped.append({"path": path, "reason": UI.t("二进制场景（.scn）的未保存修改不会进入验证副本")})
				continue
			if not roots.has(path):
				skipped.append({"path": path, "reason": UI.t("找不到打开的场景")})
				continue
			text = _pack(roots[path])
			if text.is_empty():
				skipped.append({"path": path, "reason": UI.t("无法打包场景")})
				continue
			if FileAccess.file_exists(path):
				text = _keep_uid(FileAccess.get_file_as_string(path), text)
		var size := text.to_utf8_buffer().size()
		if used + size > budget or files.size() >= 500:
			skipped.append({"path": path, "reason": UI.t("超过大小上限")})
			continue
		used += size
		files.append({"path": path, "kind": e["kind"], "content": text, "sha256": text.sha256_text()})
	return ex._ok({"files": files, "skipped": skipped, "new_epoch": ex.epoch})


# ---- candidate.scene ---------------------------------------------------------------------------
func candidate_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var ops: Array = params.get("operations", [])
	var why := Paths.check(scene_path, true)
	if not why.is_empty():
		return ex._err("PATH_OUTSIDE_PROJECT", UI.t("不能修改 %s：%s") % [scene_path, why])
	if scene_path.get_extension().to_lower() != "tscn":
		return ex._err("UNSUPPORTED_OPERATION", UI.t("批量事务只能修改文本格式的场景（.tscn）：%s") % scene_path)
	if ops.is_empty():
		return ex._err("INVALID_ARGUMENT", UI.t("没有操作"))
	var content = params.get("content")
	var results: Array = []
	var root: Node
	var start := 0
	if content == null:
		var first: Dictionary = ops[0]
		if str(first.get("tool", "")) != "scene.create":
			return _fail(0, ex._err("INVALID_ARGUMENT", UI.t("场景还不存在：第一个操作必须是 scene.create")))
		var a: Dictionary = first.get("arguments", {})
		var c: Dictionary = ex.editing._check_class(str(a.get("root_type", "")), "Node")
		if not c["ok"]:
			return _fail(0, c)
		root = ClassDB.instantiate(str(a["root_type"]))
		root.name = str(a.get("root_name", "Root"))
		results.append({"tool": "scene.create", "result": {"path": scene_path, "sha256": "0".repeat(64), "file_ops": [],
			"diff": {"kind": "scene_create", "path": scene_path, "root_type": str(a["root_type"]), "root_name": str(root.name)}}})
		start = 1
	else:
		var loaded := _load(str(content))
		if loaded.has("error"):
			return loaded["error"]
		root = loaded["root"]
	root.scene_file_path = scene_path      # diffs and messages name the project path, not the temporary file
	for i in range(start, ops.size()):
		var tool := str(ops[i].get("tool", ""))
		var a: Dictionary = ops[i].get("arguments", {})
		var v := _validate(tool, a)
		if not v["ok"]:
			root.free()
			return _fail(i, v)
		var r: Dictionary = _perform(root, tool, a)
		if not r.get("ok", false):
			root.free()
			return _fail(i, r)
		r["result"].erase("undo_label")
		results.append({"tool": tool, "result": r["result"]})
	var text := _pack(root)
	root.free()
	if text.is_empty():
		return ex._err("ENGINE_ERROR", UI.t("无法保存场景 %s") % scene_path)
	if content != null:
		text = _keep_uid(str(content), text)
	else:
		results[0]["result"]["sha256"] = text.sha256_text()
	return ex._ok({"content": text, "sha256": text.sha256_text(), "results": results})


func _fail(index: int, err: Dictionary) -> Dictionary:
	err["details"] = {"operation_index": index}
	return err


func _tmp() -> String:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(TMP_DIR))
	return "%s/candidate_%d_%d.tscn" % [TMP_DIR, Time.get_ticks_usec(), randi()]


func _load(text: String) -> Dictionary:
	var tmp := _tmp()
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		return {"error": ex._err("IO_ERROR", UI.t("无法写入临时文件：%s") % error_string(FileAccess.get_open_error()))}
	f.store_string(text)
	f.close()
	var packed := ResourceLoader.load(tmp, "PackedScene", ResourceLoader.CACHE_MODE_IGNORE) as PackedScene
	DirAccess.remove_absolute(ProjectSettings.globalize_path(tmp))
	if packed == null or not packed.can_instantiate():
		return {"error": ex._err("INVALID_ARGUMENT", UI.t("候选区中的场景无法解析"))}
	var root := packed.instantiate(PackedScene.GEN_EDIT_STATE_MAIN)
	if root == null:
		return {"error": ex._err("ENGINE_ERROR", UI.t("无法实例化候选区中的场景"))}
	return {"root": root}


func _pack(root: Node) -> String:
	var packed := PackedScene.new()
	if packed.pack(root) != OK:
		return ""
	var tmp := _tmp()
	if ResourceSaver.save(packed, tmp) != OK:
		return ""
	var text := FileAccess.get_file_as_string(tmp)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(tmp))
	return text


## The first line [gd_scene ... uid="uid://..."]: the scene keeps its own uid, not the temporary file's.
static func _keep_uid(original: String, text: String) -> String:
	var re := RegEx.create_from_string("uid=\"uid://[a-z0-9]+\"")
	var head_old := original.get_slice("\n", 0)
	var head_new := text.get_slice("\n", 0)
	var old_m := re.search(head_old)
	if old_m == null:
		return text
	var new_m := re.search(head_new)
	var fixed := re.sub(head_new, old_m.get_string()) if new_m != null else head_new.trim_suffix("]") + " " + old_m.get_string() + "]"
	return fixed + text.substr(head_new.length())


func _validate(tool: String, a: Dictionary) -> Dictionary:
	if not tool in SCENE_TOOLS:
		return ex._err("UNSUPPORTED_OPERATION", UI.t("候选区场景不支持 %s") % tool)
	match tool:
		"node.add":
			return ex.editing._check_class(str(a.get("type", "")), "Node")
		"node.set_property":
			var d: Dictionary = ex._decode(a.get("value"))
			if not d["ok"]:
				return ex._err("INVALID_ARGUMENT", d["message"])
		"script.attach":
			var sp := str(a.get("script_path", ""))
			if not Paths.check_on_disk(sp).is_empty() or not FileAccess.file_exists(sp):
				return ex._err("INVALID_ARGUMENT", UI.t("脚本不存在：%s（批量事务中新建的脚本，提交之后才能挂载）") % sp)
		"resource.assign":
			var rp := str(a.get("resource_path", ""))
			if not Paths.check_on_disk(rp).is_empty() or not ResourceLoader.exists(rp):
				return ex._err("INVALID_ARGUMENT", UI.t("资源不存在：%s") % rp)
	return {"ok": true}


func _perform(root: Node, tool: String, a: Dictionary) -> Dictionary:
	var e = ex.editing
	match tool:
		"node.add":
			return e._node_add(root, a, "")
		"node.set_property":
			return e._set_property(root, a, "")
		"node.reparent":
			return e._reparent(root, a, "")
		"signal.connect":
			return e._signal_connect(root, a, "")
		"script.attach":
			return e._script_attach(root, a, "")
		"resource.assign":
			return e._resource_assign(root, a, "")
	return ex._err("UNSUPPORTED_OPERATION", tool)

@tool
extends RefCounted
## M2 exit criterion 2 in the real editor (scripts/m2_edit.ps1): an applied change group is undone by
## ONE real Ctrl+Z key press - in the scene editor for scene changes, in the script editor for a script
## edit - and Ctrl+Shift+Z redoes it with nodes, owners and values intact.

const SCENE := "res://scenes/m2_undo.tscn"
const SCRIPT := "res://scripts/m2_undo_probe.gd"
const SCRIPT_TEXT := "extends Node\n\nvar hp := 3\n"

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge edit test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _key(keycode: Key, shift := false) -> void:
	var vp := EditorInterface.get_base_control().get_viewport()
	for pressed in [true, false]:
		var ev := InputEventKey.new()
		ev.keycode = keycode
		ev.physical_keycode = keycode
		ev.ctrl_pressed = true
		ev.shift_pressed = shift
		ev.pressed = pressed
		vp.push_input(ev)
		await _frames(2)


func _setup() -> void:
	var root := Node2D.new()
	root.name = "Root"
	var packed := PackedScene.new()
	packed.pack(root)
	root.free()
	ResourceSaver.save(packed, SCENE)
	var f := FileAccess.open(SCRIPT, FileAccess.WRITE)
	f.store_string(SCRIPT_TEXT)
	f.close()
	EditorInterface.get_resource_filesystem().update_file(SCENE)
	EditorInterface.get_resource_filesystem().update_file(SCRIPT)
	EditorInterface.open_scene_from_path(SCENE)
	EditorInterface.set_main_screen_editor("2D")
	await _frames(5)
	# the editor may still open the project's main scene after this; make sure the test scene is the one shown
	for i in 60:
		var r := EditorInterface.get_edited_scene_root()
		if r != null and r.scene_file_path == SCENE:
			break
		EditorInterface.open_scene_from_path(SCENE)
		await _frames(5)


## M4 step 2 (R-08): the editor applies the path policy again before writing. The fixed attack set is the
## same file the Runtime is tested with; a junction leading out of the project is refused for real.
func _path_policy(ex) -> void:
	var Paths = ex.editing.Paths
	var fixture := ProjectSettings.globalize_path("res://").path_join("../tests/fixtures/path_attacks.json").simplify_path()
	var data = JSON.parse_string(FileAccess.get_file_as_string(fixture))
	var wrong: Array = []
	var n := 0
	if data is Dictionary:
		for c in data["cases"]:
			var why: String = Paths.check(c["path"], c["access"] == "write", c["access"] == "folder")
			if (why.is_empty()) != (c["expect"] == "allow"):
				wrong.append(c)
			n += 1
	_check("path attack set: the editor agrees with every case", data is Dictionary and n >= 60 and wrong.is_empty(),
		{"cases": n, "wrong": wrong})

	var bad := "res://addons/godotforge/m4_injected.gd"
	var r: Dictionary = await ex.apply_group({"group_id": "grp-path-1", "step_id": "step-path-1", "undo_label": "AI: x",
		"operations": [{"request_id": "rp1", "tool": "script.create", "arguments": {"path": bad, "content": "extends Node\n"}}]})
	_check("a change to the plugin is refused by the editor; nothing written",
		not r.get("ok", true) and r.get("gf_code", "") == "PATH_OUTSIDE_PROJECT" and not FileAccess.file_exists(bad),
		r)

	# a link from the project to a folder outside it: a junction on Windows, a symbolic link elsewhere (neither
	# needs a privilege)
	var outside := OS.get_temp_dir().path_join("godotforge_m4_outside")
	DirAccess.make_dir_recursive_absolute(outside)
	var f := FileAccess.open(outside.path_join("victim.gd"), FileAccess.WRITE)
	f.store_string("# outside\n")
	f.close()
	var link := ProjectSettings.globalize_path("res://m4_link")
	var windows := OS.get_name() == "Windows"
	if windows:
		OS.execute("cmd", ["/c", "mklink", "/J", link.replace("/", "\\"), outside.replace("/", "\\")])
	else:
		DirAccess.open("res://").create_link(outside, link)
	var made := DirAccess.dir_exists_absolute(link)
	if made:
		var read_why: String = Paths.check_on_disk("res://m4_link/victim.gd")
		r = await ex.apply_group({"group_id": "grp-path-2", "step_id": "step-path-2", "undo_label": "AI: x",
			"operations": [{"request_id": "rp2", "tool": "script.create", "arguments": {"path": "res://m4_link/new.gd", "content": "x\n"}}]})
		_check("a junction leading out of the project is refused (read and create); nothing written outside",
			not read_why.is_empty() and not r.get("ok", true) and not FileAccess.file_exists(outside.path_join("new.gd")),
			{"read": read_why, "create": r})
		if windows:
			OS.execute("cmd", ["/c", "rmdir", link.replace("/", "\\")])   # removes the junction only
		else:
			OS.execute("rm", [link])   # the link only (no trailing slash: rm never follows it)
	else:
		_check("a junction leading out of the project is refused", false, "could not create the junction")
	DirAccess.remove_absolute(outside.path_join("victim.gd"))
	DirAccess.remove_absolute(outside)


## M4 step 3: a change group may change scenes other than the active one. The editor opens each target
## scene, records one Undo entry in each scene's own history, and switches back to the developer's scene.
const OTHER := "res://scenes/m4_other.tscn"
const OTHER2 := "res://scenes/m4_other2.tscn"
const FRESH := "res://scenes/m4_fresh.tscn"


func _save_scene(path: String, root_name: String) -> void:
	var r := Node2D.new()
	r.name = root_name
	var packed := PackedScene.new()
	packed.pack(r)
	r.free()
	ResourceSaver.save(packed, path)
	EditorInterface.get_resource_filesystem().update_file(path)


func _open() -> Array:
	return Array(EditorInterface.get_open_scenes())


func _cross_scene(ex) -> void:
	_save_scene(OTHER, "Other")
	_save_scene(OTHER2, "Other2")
	var active := SCENE
	if _open().find(active) < 0 or EditorInterface.get_edited_scene_root().scene_file_path != active:
		EditorInterface.open_scene_from_path(active)

	# reading another scene does not switch or open anything
	var r: Dictionary = ex.invoke({"tool": "scene.inspect", "arguments": {"scene_path": OTHER}})
	_check("scene.inspect reads a scene that is not open, without opening it",
		r.get("ok", false) and r["result"]["scene_path"] == OTHER and r["result"]["nodes"][0]["name"] == "Other"
		and not OTHER in _open() and EditorInterface.get_edited_scene_root().scene_file_path == active, r)

	# one group, two scenes
	r = await ex.apply_group({"group_id": "grp-x-1", "step_id": "step-x-1", "undo_label": "AI: 跨场景",
		"operations": [
			{"request_id": "rx1", "tool": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Here"}},
			{"request_id": "rx2", "tool": "node.add", "arguments": {"scene_path": OTHER, "parent_path": ".", "type": "Sprite2D", "name": "There"}},
			{"request_id": "rx3", "tool": "node.set_property", "arguments": {"scene_path": OTHER, "node_path": "There", "property": "position",
				"value": {"type": "Vector2", "x": 5, "y": 6}}}]})
	var other_root: Node = null
	for root in EditorInterface.get_open_scene_roots():
		if root.scene_file_path == OTHER:
			other_root = root
	var actions: Array = r.get("result", {}).get("undo", {}).get("scene_actions", []) if r.get("ok", false) else []
	_check("a group changing another scene opens it, applies there, and returns to the developer's scene",
		r.get("ok", false) and r["result"].get("opened_scenes", []) == [OTHER] and other_root != null
		and other_root.has_node("There") and other_root.get_node("There").position == Vector2(5, 6)
		and EditorInterface.get_edited_scene_root().scene_file_path == active
		and EditorInterface.get_edited_scene_root().has_node("Here"), r)
	_check("one Undo entry per scene, each in that scene's own history",
		actions.map(func(x): return x["scene_path"]) == [active, OTHER] and other_root != null
		and _history_name(other_root) == "AI: 跨场景" and _history_name(EditorInterface.get_edited_scene_root()) == "AI: 跨场景", actions)

	r = ex.undo_group({"group_id": "grp-x-1", "undo": r.get("result", {}).get("undo", {})})
	var parts: Array = r.get("result", {}).get("parts", [])
	_check("edit.undo undoes both scenes and stays in the developer's scene",
		parts.size() == 2 and parts.all(func(p): return p["status"] == "undone") and other_root != null
		and not other_root.has_node("There") and not EditorInterface.get_edited_scene_root().has_node("Here")
		and EditorInterface.get_edited_scene_root().scene_file_path == active, parts)

	# a failing group: the scene it opened is closed again, nothing changed
	r = await ex.apply_group({"group_id": "grp-x-2", "step_id": "step-x-2", "undo_label": "AI: x",
		"operations": [
			{"request_id": "ry1", "tool": "node.add", "arguments": {"scene_path": OTHER2, "parent_path": ".", "type": "Node2D", "name": "A"}},
			{"request_id": "ry2", "tool": "node.set_property", "arguments": {"scene_path": OTHER2, "node_path": "Missing", "property": "position",
				"value": {"type": "Vector2", "x": 1, "y": 1}}}]})
	_check("a failed cross-scene group rolls back, closes the scene it opened, keeps the developer's scene",
		not r.get("ok", true) and not OTHER2 in _open() and EditorInterface.get_edited_scene_root().scene_file_path == active, r)

	# create a scene and fill it in the same group
	r = await ex.apply_group({"group_id": "grp-x-3", "step_id": "step-x-3", "undo_label": "AI: 新场景",
		"operations": [
			{"request_id": "rz1", "tool": "scene.create", "arguments": {"path": FRESH, "root_type": "Node2D", "root_name": "Fresh"}},
			{"request_id": "rz2", "tool": "node.add", "arguments": {"scene_path": FRESH, "parent_path": ".", "type": "Label", "name": "Title"}}]})
	var fresh_ok := false
	for root in EditorInterface.get_open_scene_roots():
		if root.scene_file_path == FRESH:
			fresh_ok = root.has_node("Title")
	_check("scene.create then a node in the new scene, one group", r.get("ok", false) and fresh_ok
		and EditorInterface.get_edited_scene_root().scene_file_path == active, r)

	# leave: close the test scenes (unsaved test changes are discarded)
	for sp in [OTHER, OTHER2, FRESH]:
		if sp in _open():
			EditorInterface.open_scene_from_path(sp)
			EditorInterface.close_scene()
	_restore(active)


## M4 step 5: candidate.scene changes a candidate scene without opening it and without running project
## code; fs.status reports unsaved files; fs.refresh reloads clean open scenes and skips unsaved ones.
const BATCH_SCENE := "res://scenes/m4_batch.tscn"
const EVIL := "res://scripts/m4_evil.gd"


func _marker() -> String:
	return OS.get_temp_dir().path_join("godotforge_m4_project_code_ran")


func _batch(ex) -> void:
	var active := EditorInterface.get_edited_scene_root().scene_file_path
	DirAccess.remove_absolute(_marker())
	# a NON-tool script that leaves a marker if it ever runs (static init or instance init)
	var f := FileAccess.open(EVIL, FileAccess.WRITE)
	f.store_string("extends Node\n\nstatic func _static_init() -> void:\n\tFileAccess.open(\"%s\", FileAccess.WRITE).store_string(\"static\")\n\nfunc _init() -> void:\n\tFileAccess.open(\"%s\", FileAccess.WRITE).store_string(\"init\")\n" % [_marker(), _marker()])
	f.close()
	EditorInterface.get_resource_filesystem().update_file(EVIL)
	var r2 := Node2D.new()
	r2.name = "Batch"
	var child := Node.new()
	child.name = "Logic"
	child.set_script(load(EVIL))
	r2.add_child(child)
	child.owner = r2
	var packed := PackedScene.new()
	packed.pack(r2)
	r2.free()
	ResourceSaver.save(packed, BATCH_SCENE)
	EditorInterface.get_resource_filesystem().update_file(BATCH_SCENE)
	var original := FileAccess.get_file_as_string(BATCH_SCENE)

	var r: Dictionary = ex.candidate_scene({"scene_path": BATCH_SCENE, "content": original, "operations": [
		{"tool": "node.add", "arguments": {"parent_path": ".", "type": "Label", "name": "Score"}},
		{"tool": "node.set_property", "arguments": {"node_path": "Score", "property": "position", "value": {"type": "Vector2", "x": 4, "y": 2}}}]})
	var text: String = r.get("result", {}).get("content", "")
	_check("candidate.scene changes the scene text: new node and property, the original child and its script kept",
		r.get("ok", false) and text.contains("[node name=\"Score\" type=\"Label\" parent=\".\"") and text.contains("offset_left = 4.0") and text.contains("offset_top = 2.0")
		and text.contains("[node name=\"Logic\"") and text.contains(EVIL) and r["result"]["sha256"] == text.sha256_text(), r)
	_check("candidate.scene runs no project code (the non-@tool script stayed inactive)",
		not FileAccess.file_exists(_marker()), FileAccess.get_file_as_string(_marker()))
	_check("candidate.scene keeps the scene's uid, leaves the file, the open scenes and the active scene alone",
		text.get_slice("\n", 0) == original.get_slice("\n", 0) and FileAccess.get_file_as_string(BATCH_SCENE) == original
		and not BATCH_SCENE in _open() and EditorInterface.get_edited_scene_root().scene_file_path == active
		and not Array(DirAccess.get_files_at(ProjectSettings.globalize_path("res://.godot/godotforge"))).any(func(x): return x.begins_with("candidate_")),
		{"head_old": original.get_slice("\n", 0), "head_new": text.get_slice("\n", 0)})
	var bad: Dictionary = ex.candidate_scene({"scene_path": BATCH_SCENE, "content": original, "operations": [
		{"tool": "node.add", "arguments": {"parent_path": ".", "type": "Label", "name": "Ok"}},
		{"tool": "node.set_property", "arguments": {"node_path": "Missing", "property": "position", "value": {"type": "Vector2", "x": 1, "y": 1}}}]})
	var created: Dictionary = ex.candidate_scene({"scene_path": "res://scenes/m4_new.tscn", "content": null, "operations": [
		{"tool": "scene.create", "arguments": {"path": "res://scenes/m4_new.tscn", "root_type": "Control", "root_name": "Menu"}},
		{"tool": "node.add", "arguments": {"parent_path": ".", "type": "Button", "name": "Start"}}]})
	_check("candidate.scene: a failing operation names its index; a new scene can be built from scene.create",
		not bad.get("ok", true) and bad.get("details", {}).get("operation_index", -1) == 1
		and created.get("ok", false) and created["result"]["content"].contains("[node name=\"Menu\" type=\"Control\"")
		and created["result"]["content"].contains("[node name=\"Start\" type=\"Button\" parent=\".\"")
		and not FileAccess.file_exists("res://scenes/m4_new.tscn"), [bad, created])

	# fs.status: an unsaved scene, a clean open scene, a file that is not open
	EditorInterface.open_scene_from_path(BATCH_SCENE)
	_restore(active)
	EditorInterface.mark_scene_as_unsaved()          # the developer's scene has unsaved changes
	r = ex.fs_status({"paths": [active, BATCH_SCENE, EVIL]})
	var st := {}
	for x in r.get("result", {}).get("files", []):
		st[x["path"]] = [x["open"], x["unsaved"]]
	_check("fs.status: unsaved scene, clean open scene, closed file", st.get(active) == [true, true]
		and st.get(BATCH_SCENE) == [true, false] and st.get(EVIL) == [false, false], st)

	# fs.refresh: the committed text reaches the open (clean) scene; the unsaved one is not reloaded
	var w := FileAccess.open(BATCH_SCENE, FileAccess.WRITE)
	w.store_string(text)
	w.close()
	r = ex.fs_refresh({"paths": [BATCH_SCENE, active], "reload_scenes": true})
	var reloaded_root: Node = null
	for root in EditorInterface.get_open_scene_roots():
		if root.scene_file_path == BATCH_SCENE:
			reloaded_root = root
	var res: Dictionary = r.get("result", {})
	_check("fs.refresh reloads the clean open scene with the committed content and skips the unsaved one",
		r.get("ok", false) and res["reloaded_scenes"] == [BATCH_SCENE] and res["skipped"].size() == 1
		and res["skipped"][0]["path"] == active and reloaded_root != null and reloaded_root.has_node("Score")
		and not FileAccess.file_exists(_marker()), res)
	if BATCH_SCENE in _open():
		EditorInterface.open_scene_from_path(BATCH_SCENE)
		EditorInterface.close_scene()
	_restore(active)
	DirAccess.remove_absolute(_marker())


## M5 step 3: fs.unsaved hands the validation copy what the developer sees - the script buffer and the open
## scene's live tree - without saving anything.
func _unsaved(ex) -> void:
	var root := EditorInterface.get_edited_scene_root()
	var scene_path := root.scene_file_path if root != null else ""
	var probe := Node.new()
	probe.name = "UnsavedProbe"
	root.add_child(probe)
	probe.owner = root
	EditorInterface.mark_scene_as_unsaved()
	var ce: CodeEdit = ex.editing._code_edit(SCRIPT)
	var before_text := ce.text if ce != null else ""
	if ce != null:
		ce.text = before_text + "var unsaved_probe := 1
"
	await _frames()
	var r: Dictionary = ex.fs_unsaved({})
	var files := {}
	for f in r.get("result", {}).get("files", []):
		files[f["path"]] = f
	var s: Dictionary = files.get(scene_path, {})
	var c: Dictionary = files.get(SCRIPT, {})
	var disk := FileAccess.get_file_as_string(scene_path)
	var uid_re := RegEx.create_from_string("uid=\"uid://[a-z0-9]+\"")
	var disk_uid := uid_re.search(disk.get_slice("
", 0))
	var new_uid := uid_re.search(str(s.get("content", "")).get_slice("
", 0))
	_check("fs.unsaved: the open scene's live tree, packed, with its own uid; nothing saved",
		r.get("ok", false) and s.get("kind") == "scene" and str(s.get("content", "")).contains("name=\"UnsavedProbe\"")
		and s.get("sha256") == str(s.get("content", "")).sha256_text() and not disk.contains("UnsavedProbe")
		and (disk_uid == null or (new_uid != null and new_uid.get_string() == disk_uid.get_string())), s.keys())
	_check("fs.unsaved: the script buffer, not the file on disk",
		c.get("kind") == "script" and str(c.get("content", "")).contains("unsaved_probe")
		and not FileAccess.get_file_as_string(SCRIPT).contains("unsaved_probe"), c.keys())
	probe.free()
	if ce != null:
		ce.text = before_text
		ce.tag_saved_version()


## M6 step 8 (found in the models CI): a script saved with Windows line endings is read and edited as the script
## editor holds it - "\n", the hash of that text - so an old_text copied from script.read matches.
const CRLF_SCRIPT := "res://scripts/m6_crlf.gd"


func _crlf(ex) -> void:
	var f := FileAccess.open(CRLF_SCRIPT, FileAccess.WRITE)
	f.store_string("extends Node\r\n\r\nvar speed := 200.0\r\n")
	f.close()
	var lf := "extends Node\n\nvar speed := 200.0\n"
	var read: Dictionary = ex._script_read({"path": CRLF_SCRIPT})
	var res: Dictionary = read.get("result", {})
	_check("script.read of a CRLF script: no \\r, hashed as the editor holds it",
		read.get("ok", false) and not str(res.get("text", "")).contains("\r") and res.get("sha256") == lf.sha256_text(), res)
	var r: Dictionary = await ex.apply_group({"group_id": "grp-crlf-1", "step_id": "step-crlf-1", "undo_label": "AI: 改速度",
		"operations": [{"request_id": "r-crlf", "tool": "script.edit", "arguments": {"path": CRLF_SCRIPT,
			"old_text": "var speed := 200.0\n", "new_text": "var speed := 300.0\n", "expected_sha256": lf.sha256_text()}}]})
	var ce: CodeEdit = ex.editing._open_code_edit(CRLF_SCRIPT)
	_check("script.edit with \\n old_text applies to the CRLF script", r.get("ok", false) and ce != null
		and ce.text.contains("var speed := 300.0"), r.get("message"))
	if ce != null:
		while ce.has_undo():
			ce.undo()
		ce.tag_saved_version()


## M5 step 8 (found in the live S-06): an array of points, and a new embedded resource such as a collision shape,
## through one change group; one Undo removes them. Code-carrying resources and mismatched classes are refused.
func _typed_values(ex) -> void:
	var root := EditorInterface.get_edited_scene_root()
	var r: Dictionary = await ex.apply_group({"group_id": "grp-typed-1", "step_id": "step-typed-1", "undo_label": "AI: 方块与碰撞形状",
		"operations": [
			{"request_id": "t1", "tool": "node.add", "arguments": {"parent_path": ".", "type": "Polygon2D", "name": "Square"}},
			{"request_id": "t2", "tool": "node.set_property", "arguments": {"node_path": "Square", "property": "polygon",
				"value": {"type": "PackedVector2Array", "items": [{"x": -16, "y": -16}, {"x": 16, "y": -16}, {"x": 16, "y": 16}, {"x": -16, "y": 16}]}}},
			{"request_id": "t3", "tool": "node.add", "arguments": {"parent_path": ".", "type": "CollisionShape2D", "name": "Hit"}},
			{"request_id": "t4", "tool": "node.set_property", "arguments": {"node_path": "Hit", "property": "shape",
				"value": {"type": "Resource", "class": "RectangleShape2D", "properties": {"size": {"type": "Vector2", "x": 32, "y": 32}}}}},
		]})
	var sq := root.get_node_or_null("Square") as Polygon2D
	var hit := root.get_node_or_null("Hit") as CollisionShape2D
	_check("typed values: a polygon of 4 points and a new RectangleShape2D 32×32 in one group",
		r.get("ok", false) and sq != null and sq.polygon.size() == 4 and sq.polygon[2] == Vector2(16, 16)
		and hit != null and hit.shape is RectangleShape2D and (hit.shape as RectangleShape2D).size == Vector2(32, 32)
		and hit.shape.resource_path.is_empty(), r.get("message", r.get("result", {}).get("parts", "")))
	var refused := []
	for v in [{"type": "Resource", "class": "GDScript"}, {"type": "Resource", "class": "PackedScene"},
			{"type": "Resource", "class": "Node2D"}, {"type": "Resource", "class": "Gradient"},
			{"type": "Resource", "class": "RectangleShape2D", "properties": {"size": {"type": "Resource", "class": "CircleShape2D"}}}]:
		var rr: Dictionary = await ex.apply_group({"group_id": "grp-typed-x%d" % refused.size(), "step_id": "step-typed-x",
			"undo_label": "x", "operations": [{"request_id": "tx%d" % refused.size(), "tool": "node.set_property",
				"arguments": {"node_path": "Hit", "property": "shape", "value": v}}]})
		refused.append(not rr.get("ok", false))
	_check("refused: scripts, scenes, non-resources, a resource of the wrong class, nested new resources", refused.all(func(x): return x)
		and (hit.shape as RectangleShape2D).size == Vector2(32, 32), refused)
	if root.has_node("Square"):
		root.get_node("Square").free()
	if root.has_node("Hit"):
		root.get_node("Hit").free()


func _restore(path: String) -> void:
	if EditorInterface.get_edited_scene_root() == null or EditorInterface.get_edited_scene_root().scene_file_path != path:
		EditorInterface.open_scene_from_path(path)


## The latest Undo entry of a scene's own history (read with that scene current, then switch back).
func _history_name(root: Node) -> String:
	var back := EditorInterface.get_edited_scene_root().scene_file_path
	EditorInterface.open_scene_from_path(root.scene_file_path)
	var ur: EditorUndoRedoManager = plugin.get_undo_redo()
	var name := ur.get_history_undo_redo(ur.get_object_history_id(EditorInterface.get_edited_scene_root())).get_current_action_name()
	_restore(back)
	return name


func run() -> Dictionary:
	await _setup()
	var ex = plugin.executor
	var root := EditorInterface.get_edited_scene_root()
	_check("test scene open", root != null and root.scene_file_path == SCENE)

	# ---- scene group: three changes, one Ctrl+Z ------------------------------------------------
	var r: Dictionary = await ex.apply_group({"group_id": "grp-ctrlz-1", "step_id": "step-ctrlz-1", "undo_label": "AI: 加 A 与 B",
		"operations": [
			{"request_id": "r1", "tool": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "A"}},
			{"request_id": "r2", "tool": "node.add", "arguments": {"parent_path": "A", "type": "Sprite2D", "name": "B"}},
			{"request_id": "r3", "tool": "node.set_property", "arguments": {"node_path": "A", "property": "position",
				"value": {"type": "Vector2", "x": 3, "y": 4}}},
		]})
	_check("scene group applied", r.get("ok", false) and root.has_node("A/B"), r.get("message"))
	var ur: EditorUndoRedoManager = plugin.get_undo_redo()
	var history := ur.get_history_undo_redo(ur.get_object_history_id(root))
	_check("one Undo entry named after the group", history.get_current_action_name() == "AI: 加 A 与 B", history.get_current_action_name())
	EditorInterface.set_main_screen_editor("2D")
	await _frames()
	await _key(KEY_Z)
	_check("ONE real Ctrl+Z removes the whole group (A, A/B, the position)", not root.has_node("A"))
	await _key(KEY_Z, true)
	var a := root.get_node_or_null("A")
	_check("Ctrl+Shift+Z redoes it: nodes, owners and value intact",
		a != null and a.has_node("B") and a.owner == root and a.get_node("B").owner == root and a.position == Vector2(3, 4),
		a.position if a != null else null)

	# ---- script group: one Ctrl+Z in the script editor --------------------------------------------
	r = await ex.apply_group({"group_id": "grp-ctrlz-2", "step_id": "step-ctrlz-2", "undo_label": "AI: 改 hp",
		"operations": [{"request_id": "r4", "tool": "script.edit", "arguments": {"path": SCRIPT,
			"old_text": "var hp := 3\n", "new_text": "var hp := 10\nvar mp := 5\n", "expected_sha256": SCRIPT_TEXT.sha256_text()}}]})
	var ce: CodeEdit = ex.editing._open_code_edit(SCRIPT)
	_check("script group applied to the buffer, disk untouched",
		r.get("ok", false) and ce != null and ce.text.contains("var mp := 5") and FileAccess.get_file_as_string(SCRIPT) == SCRIPT_TEXT,
		r.get("message"))
	if ce != null:
		EditorInterface.set_main_screen_editor("Script")
		await _frames()
		ce.grab_focus()
		await _frames()
		var focus := {"has_focus": ce.has_focus(), "visible": ce.is_visible_in_tree()}
		await _key(KEY_Z)
		_check("ONE real Ctrl+Z in the script editor restores the text", ce.text == SCRIPT_TEXT, {"text": ce.text, "focus": focus})
		if ce.text == SCRIPT_TEXT:   # only meaningful after a successful undo
			await _key(KEY_Z, true)
			_check("Ctrl+Shift+Z re-applies the edit", ce.text.contains("var hp := 10\nvar mp := 5"), ce.text)
		while ce.text != SCRIPT_TEXT and ce.has_undo():
			ce.undo()   # leave the buffer clean

	await _path_policy(ex)
	await _cross_scene(ex)
	await _batch(ex)
	await _unsaved(ex)
	await _typed_values(ex)
	await _crlf(ex)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

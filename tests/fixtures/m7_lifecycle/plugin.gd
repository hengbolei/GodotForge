@tool
extends EditorPlugin
## M7 step 6 (exit criterion 3): after GodotForge is disabled the editor is as it was. Test-only - copied into the
## dev project as res://addons/godotforge_lifecycle_check/ by scripts/m7_lifecycle.ps1, removed afterwards. It
## lives outside GodotForge so it keeps running while GodotForge is disabled.
##
## before (GodotForge off) -> enable, use it (prompt, a line mark, the probe autoload) -> with -> disable -> after
## -> enable again -> again -> disable -> after2.   after == before and after2 == before; "with" must show every
## trace, so the snapshot is known to see them; "again" must show them once (no duplicate registrations).

const GF := "godotforge"
const GF_PREFIX := "res://addons/godotforge/"
const DIR := "res://m7_life"
const SCENE := "res://m7_life/main.tscn"
const SCRIPT := "res://m7_life/mover.gd"
const SHORTCUTS := ["godotforge/explain_selection", "godotforge/change_selection"]

var checks: Array = []


func _enter_tree() -> void:
	_run.call_deferred()


func _frames(n := 3) -> void:
	for i in n:
		await get_tree().process_frame


func _wait(cond: Callable, timeout := 20.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await get_tree().process_frame
	return true


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M7 lifecycle: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _gf_plugin() -> Node:
	for n in get_tree().root.find_children("*", "EditorPlugin", true, false):
		var s: Script = n.get_script()
		if s != null and s.resource_path == GF_PREFIX + "plugin.gd":
			return n
	return null


# ---- one snapshot of everything GodotForge can leave in the editor ------------------------------------
func _gf_script(s: Script) -> bool:
	while s != null:
		if s.resource_path.begins_with(GF_PREFIX):
			return true
		s = s.get_base_script()
	return false


func _gf_nodes() -> Array:
	var out: Array = []
	for n in get_tree().root.find_children("*", "", true, false):
		var s: Script = n.get_script()
		if s != null and (_gf_script(s) or (n is PopupPanel and _is_gf_prompt(n))):
			out.append("%s (%s)" % [n.name, s.resource_path if not s.resource_path.is_empty() else n.get_class()])
	return out


## The touchpoint prompt is an inner class (its script has no path of its own): recognise it by its contents.
func _is_gf_prompt(n: Node) -> bool:
	for c in n.find_children("*", "Button", true, false):
		if (c as Button).text == "发给 GodotForge":
			return true
	return false


func _menu_items() -> Array:
	var items: Array = []
	for pm in EditorInterface.get_base_control().find_children("*", "PopupMenu", true, false):
		if not pm.visible:
			continue
		for i in pm.item_count:
			if pm.get_item_text(i).begins_with("GodotForge："):
				items.append(pm.get_item_text(i))
		pm.hide()
	return items


func _right_click(at: Vector2) -> void:
	var mv := InputEventMouseMotion.new()
	mv.position = at
	mv.global_position = at
	Input.parse_input_event(mv)
	await _frames(2)
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_RIGHT
	ev.pressed = true
	ev.position = at
	ev.global_position = at
	Input.parse_input_event(ev)
	await _frames(3)


## The GodotForge items of the editor's four right-click menus, opened the way the editor opens them.
func _menus() -> Dictionary:
	var out := {}
	var root := EditorInterface.get_edited_scene_root()
	var player: Node = root.get_node("Player")
	EditorInterface.get_selection().clear()
	EditorInterface.get_selection().add_node(player)
	await _frames(3)
	for s in EditorInterface.get_base_control().find_children("*", "SceneTreeEditor", true, false):
		if s.has_signal("rmb_pressed") and s.is_visible_in_tree():
			s.emit_signal("rmb_pressed", Vector2(20, 20))
			break
	await _frames(2)
	out["scene_tree"] = _menu_items()
	for attempt in 60:
		EditorInterface.select_file(SCRIPT)
		await _frames(2)
		var tree: Tree = null
		for t in EditorInterface.get_file_system_dock().find_children("*", "Tree", true, false):
			var it: TreeItem = t.get_selected() if t.is_visible_in_tree() else null
			if it != null and str(it.get_metadata(0)) == SCRIPT:
				tree = t
		if tree != null:
			tree.item_mouse_selected.emit(Vector2(10, 10), MOUSE_BUTTON_RIGHT)
			break
	await _frames(2)
	out["filesystem"] = _menu_items()
	EditorInterface.edit_node(player)
	await _frames(8)
	for ep in EditorInterface.get_inspector().find_children("*", "EditorProperty", true, false):
		if str(ep.get_edited_property()) == "position" and ep.is_visible_in_tree():
			await _right_click(ep.get_global_rect().position + Vector2(5, 5))
			break
	out["inspector"] = _menu_items()
	var ce := await _code_edit()
	if ce != null:
		await _frames(6)   # the script editor lays out after the main screen switch
		ce.deselect()
		ce.set_caret_line(1)
		ce.set_caret_column(1)
		await _frames(2)
		# (get_rect_at_line_column can return an empty rect right after the script opens: click inside the text
		# area instead - past the gutters, on the second line)
		var at := ce.get_global_position() + Vector2(ce.get_total_gutter_width() + 30, ce.get_line_height() * 1.5)
		await _right_click(at)
	out["code"] = _menu_items()
	return out


func _code_edit() -> CodeEdit:
	EditorInterface.set_main_screen_editor("Script")
	EditorInterface.edit_script(load(SCRIPT), 2)
	await _frames(6)
	var ed = EditorInterface.get_script_editor().get_current_editor()
	return ed.get_base_editor() as CodeEdit if ed != null else null


func _snapshot() -> Dictionary:
	var es := EditorInterface.get_editor_settings()
	var ce := await _code_edit()
	var gutters: Array = []
	if ce != null:
		for i in ce.get_gutter_count():
			gutters.append(ce.get_gutter_name(i))
	EditorInterface.set_main_screen_editor("2D")
	await _frames(3)
	return {
		"nodes": _gf_nodes(),
		"menus": await _menus(),
		"shortcuts": SHORTCUTS.filter(func(p): return es.has_shortcut(p)),
		"gutters": gutters,
		"probe_autoload": ProjectSettings.has_setting("autoload/GodotForgeProbe"),
		"plugin_enabled": EditorInterface.is_plugin_enabled(GF),
	}


func _no_gf(snap: Dictionary) -> Array:
	var left: Array = []
	if not snap["nodes"].is_empty():
		left.append(["nodes", snap["nodes"]])
	for k in snap["menus"]:
		if not snap["menus"][k].is_empty():
			left.append(["menu " + k, snap["menus"][k]])
	if not snap["shortcuts"].is_empty():
		left.append(["shortcuts", snap["shortcuts"]])
	if "godotforge_ai" in snap["gutters"]:
		left.append(["gutter", snap["gutters"]])
	if snap["probe_autoload"]:
		left.append(["probe autoload", true])
	return left


func _set_gf(on: bool) -> bool:
	EditorInterface.set_plugin_enabled(GF, on)
	return await _wait(func(): return EditorInterface.is_plugin_enabled(GF) == on and ((_gf_plugin() != null) == on), 20.0)


# ---- the run ------------------------------------------------------------------------------------------
func _run() -> void:
	await _frames(30)
	var efs := EditorInterface.get_resource_filesystem()
	await _wait(func(): return not efs.is_scanning(), 60.0)
	efs.scan()
	await _frames(5)
	_check("setup: test scene and script known to the editor",
		await _wait(func(): return efs.get_file_type(SCENE) != "" and efs.get_file_type(SCRIPT) != "", 30.0))
	EditorInterface.open_scene_from_path(SCENE)
	await _wait(func(): return EditorInterface.get_edited_scene_root() != null and EditorInterface.get_edited_scene_root().scene_file_path == SCENE)

	var before := await _snapshot()
	_check("before: GodotForge is off and leaves no trace", not before["plugin_enabled"] and _no_gf(before).is_empty(), _no_gf(before))

	_check("enable GodotForge", await _set_gf(true))
	await _frames(20)
	var gf := _gf_plugin()
	var used := gf != null and gf.touch != null
	if used:
		gf.touch._ensure_prompt().ask("测试")      # the small prompt has been used
		await _frames(2)
		gf.touch.prompt.hide()
		var ce := await _code_edit()
		gf.touch.mark_lines(ce, 3, 3)             # a line marked as written by AI
		await _frames(3)
		var probe = load(GF_PREFIX + "probe_control.gd")
		probe.install(gf)                         # the probe autoload (the developer confirmed it)
		await _frames(3)
	var with := await _snapshot()
	var counts: Dictionary = {}
	for k in with["menus"]:
		counts[k] = with["menus"][k].size()
	_check("with GodotForge: the snapshot sees every trace (nodes, 4 menus, shortcuts, line gutter, probe autoload)",
		used and with["nodes"].size() > 0 and counts.values().all(func(c): return c >= 3) and with["shortcuts"].size() == 2
		and "godotforge_ai" in with["gutters"] and with["probe_autoload"], {"menus": counts, "shortcuts": with["shortcuts"],
			"gutters": with["gutters"], "probe": with["probe_autoload"], "nodes": with["nodes"].size()})

	_check("disable GodotForge", await _set_gf(false))
	await _frames(20)
	var after := await _snapshot()
	_check("after disabling: no GodotForge node, menu item, shortcut, line gutter or probe autoload is left",
		_no_gf(after).is_empty(), _no_gf(after))
	_check("after disabling: the editor's own menus, shortcuts and gutters are as they were before",
		after["gutters"] == before["gutters"] and after["shortcuts"] == before["shortcuts"], {"before": before["gutters"], "after": after["gutters"]})

	_check("enable GodotForge again", await _set_gf(true))
	await _frames(20)
	var again := await _snapshot()
	_check("enabled again: every menu has its GodotForge items once (no duplicates), shortcuts registered once",
		again["menus"]["scene_tree"].size() == 3 and again["menus"]["filesystem"].size() == 3 and again["menus"]["inspector"].size() == 3
		and again["menus"]["code"].size() == 3 and again["shortcuts"].size() == 2, again["menus"])
	_check("disable again", await _set_gf(false))
	await _frames(20)
	var after2 := await _snapshot()
	_check("after the second disable: still nothing left", _no_gf(after2).is_empty(), _no_gf(after2))

	var all_ok := checks.all(func(c): return c["ok"])
	var report := {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m7/lifecycle_report.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if all_ok else 1)

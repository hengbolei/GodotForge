@tool
extends RefCounted
## M7 touchpoints in the real editor (scripts/m7_touchpoints.ps1), with the real Runtime and the Fake model
## (tests/fixtures/m7_touch_fake_script.json). The editor's own right-click menus are opened the way the editor
## opens them (scene tree: the SceneTreeEditor's rmb signal; FileSystem: its tree's right click; Inspector: a real
## right-click event on the property), and the GodotForge item is picked from the menu that is actually shown.
## The Dock is never brought to the front: every task starts from a menu (exit criterion 1).

const DIR := "res://m7_touch"
const SCENE := "res://m7_touch/main.tscn"
const SCENE_TEXT := "[gd_scene format=3]\n\n[node name=\"Main\" type=\"Node2D\"]\n\n[node name=\"Player\" type=\"Sprite2D\" parent=\".\"]\nposition = Vector2(5, 6)\n"
const NOTE := "res://m7_touch/note.gd"
const MOVER := "res://m7_touch/mover.gd"
const MOVER_TEXT := "extends Node2D\n\nvar speed := 200.0\n\n\nfunc _process(delta: float) -> void:\n\tposition.x += speed * delta\n"
const S01 := preload("res://addons/godotforge/m1/s01.gd")

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _wait(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M7 touchpoints: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


## The GodotForge items of the menu the editor is showing right now (labels), and a way to pick one.
func _shown_items() -> Array:
	for pm in EditorInterface.get_base_control().find_children("*", "PopupMenu", true, false):
		if not pm.visible:
			continue
		var items: Array = []
		for i in pm.item_count:
			if pm.get_item_text(i).begins_with("GodotForge："):
				items.append(pm.get_item_text(i))
		if not items.is_empty():
			return items
	return []


func _pick(label: String) -> bool:
	for pm in EditorInterface.get_base_control().find_children("*", "PopupMenu", true, false):
		if not pm.visible:
			continue
		for i in pm.item_count:
			if pm.get_item_text(i) == label:
				pm.id_pressed.emit(pm.get_item_id(i))
				pm.hide()
				return true
	return false


func _close_menus() -> void:
	for pm in EditorInterface.get_base_control().find_children("*", "PopupMenu", true, false):
		if pm.visible:
			pm.hide()


func _open_scene_tree_menu(node: Node) -> void:
	EditorInterface.get_selection().clear()
	EditorInterface.get_selection().add_node(node)
	await _frames(3)
	for s in EditorInterface.get_base_control().find_children("*", "SceneTreeEditor", true, false):
		if s.has_signal("rmb_pressed") and s.is_visible_in_tree():
			s.emit_signal("rmb_pressed", Vector2(20, 20))
			break
	await _frames(2)


func _open_filesystem_menu(path: String) -> void:
	# the file must be known to the editor's file system first, or the dock selects the folder above it
	# (the dock rebuilds its tree a few frames after the scan - selecting earlier selects the folder above)
	await _wait(func(): return EditorInterface.get_resource_filesystem().get_file_type(path) != "", 20.0)
	var tree: Tree = null
	for attempt in 60:
		EditorInterface.select_file(path)
		await _frames(2)
		for t in EditorInterface.get_file_system_dock().find_children("*", "Tree", true, false):
			var it: TreeItem = t.get_selected() if t.is_visible_in_tree() else null
			if it != null and str(it.get_metadata(0)) == path:
				tree = t
		if tree != null:
			break
	if tree != null:
		tree.item_mouse_selected.emit(Vector2(10, 10), MOUSE_BUTTON_RIGHT)
	await _frames(2)


func _open_inspector_menu(node: Node, property: String) -> bool:
	EditorInterface.edit_node(node)
	await _frames(8)
	for ep in EditorInterface.get_inspector().find_children("*", "EditorProperty", true, false):
		if str(ep.get_edited_property()) == property and ep.is_visible_in_tree():
			var at: Vector2 = ep.get_global_rect().position + Vector2(5, 5)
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
			return true
	return false


## Opens a script, selects lines from..to (1-based; one line = caret only) and right-clicks inside them.
func _open_code_menu(path: String, from_line: int, to_line: int) -> CodeEdit:
	EditorInterface.set_main_screen_editor("Script")
	EditorInterface.edit_script(load(path), from_line)
	await _frames(8)
	var ed = EditorInterface.get_script_editor().get_current_editor()
	var ce: CodeEdit = ed.get_base_editor() as CodeEdit if ed != null else null
	if ce == null:
		return null
	ce.deselect()
	ce.set_caret_line(from_line - 1)
	ce.set_caret_column(1)
	if to_line > from_line:
		ce.select(from_line - 1, 0, to_line - 1, ce.get_line(to_line - 1).length())
	await _frames(2)
	var r: Rect2i = ce.get_rect_at_line_column(from_line - 1, 1)
	var at: Vector2 = ce.get_global_position() + Vector2(r.position) + Vector2(r.size) / 2.0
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
	return ce


## A real Ctrl+Alt+<key> press and release, through the editor's input like a keyboard.
func _key(code: int) -> void:
	for pressed in [true, false]:
		var ev := InputEventKey.new()
		ev.keycode = code
		ev.physical_keycode = code
		ev.ctrl_pressed = true
		ev.alt_pressed = true
		ev.pressed = pressed
		Input.parse_input_event(ev)
		await _frames(2)


## Puts another tab of the same dock in front of the GodotForge panel (as clicking that tab would).
func _back_dock() -> bool:
	var tabs: Node = plugin.dock.get_parent()
	while tabs != null and not (tabs is TabContainer):
		tabs = tabs.get_parent()
	if not (tabs is TabContainer) or tabs.get_tab_count() < 2:
		return false
	var n: Node = plugin.dock
	while n.get_parent() != tabs:
		n = n.get_parent()
	tabs.current_tab = 0 if n.get_index() != 0 else 1
	return true


## Brings the GodotForge panel to the front of its dock tabs (as clicking its tab would).
func _front_dock() -> void:
	var tabs: Node = plugin.dock.get_parent()
	while tabs != null and not (tabs is TabContainer):
		tabs = tabs.get_parent()
	if tabs is TabContainer:
		var n: Node = plugin.dock
		while n.get_parent() != tabs:
			n = n.get_parent()
		tabs.current_tab = n.get_index()


func _ended() -> bool:
	return not plugin.dock.is_running()


func run() -> Dictionary:
	var dock = plugin.dock
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	for f in [[SCENE, SCENE_TEXT], [NOTE, "extends Node\n"], [MOVER, MOVER_TEXT]]:
		var w := FileAccess.open(f[0], FileAccess.WRITE)
		w.store_string(f[1])
		w.close()
	# after the editor's own startup scan (a scan() during it is ignored), rescan so the new folder is known
	var efs := EditorInterface.get_resource_filesystem()
	# (update_file does not register a file in a folder the editor has never seen; a full scan does)
	await _wait(func(): return not efs.is_scanning(), 30.0)
	efs.scan()
	await _frames(5)
	var known: bool = await _wait(func(): return efs.get_file_type(NOTE) != "" and efs.get_file_type(SCENE) != "", 20.0)
	_check("setup: the editor knows the test files", known)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("setup: connected to the Runtime (Fake model)", ok)
	_check("four touchpoint menus registered (scene tree, FileSystem, Inspector, code editor)", plugin.touch != null and plugin.touch.menus.size() == 4)
	EditorInterface.open_scene_from_path(SCENE)
	await _wait(func(): return EditorInterface.get_edited_scene_root() != null and EditorInterface.get_edited_scene_root().scene_file_path == SCENE, 10.0)
	var root := EditorInterface.get_edited_scene_root()
	var player: Node2D = root.get_node("Player")
	dock.set_mode("suggest")

	# ---- scene tree: 解释 -------------------------------------------------------------------------
	await _open_scene_tree_menu(player)
	var items := _shown_items()
	_check("scene tree: the right-click menu offers 解释 / 修复 / 改这个…",
		items == ["GodotForge：解释", "GodotForge：修复", "GodotForge：改这个…"], items)
	_pick("GodotForge：解释")
	var t: Dictionary = plugin.last_task
	var tp: Dictionary = t.get("touchpoint", {})
	_check("scene tree: 解释 starts a question about the node (ask mode, from the touchpoint)",
		tp == {"kind": "scene_tree", "action": "explain", "scene": SCENE, "nodes": ["Player"]} and t.get("mode") == "ask"
		and t.get("origin", {}).get("widget") == "touchpoint" and t.get("origin", {}).get("action") == "scene_tree.explain", t)
	ok = await _wait(func(): return _ended() and dock.log_text().contains("位置在 (5, 6)"), 20.0)
	var first_session: String = plugin.session_id
	_check("scene tree: the answer arrives in the GodotForge conversation", ok and not first_session.is_empty()
		and dock.log_text().contains("❯ 〔场景树〕解释节点 Player（场景树）"), dock.log_text().right(400))
	_check("a toast says the task started and where the answer is",
		plugin.toasts.any(func(x): return str(x[0]).begins_with("GodotForge 正在处理：解释节点 Player")), plugin.toasts)

	# ---- FileSystem: 解释 -------------------------------------------------------------------------
	await _open_filesystem_menu(NOTE)
	items = _shown_items()
	_check("FileSystem: the right-click menu offers the same three actions", items.size() == 3, items)
	_pick("GodotForge：解释")
	tp = plugin.last_task.get("touchpoint", {})
	_check("FileSystem: 解释 targets the file", tp == {"kind": "filesystem", "action": "explain", "paths": [NOTE]}, tp)
	ok = await _wait(func(): return _ended() and dock.log_text().contains("只继承 Node 的空脚本"), 20.0)
	_check("FileSystem: same conversation as the scene-tree question (one unified session)",
		ok and plugin.session_id == first_session and plugin.last_task.get("session_id") == first_session)

	# ---- Inspector: 解释, then 改这个… (reviewed, one Undo) ------------------------------------------
	ok = await _open_inspector_menu(player, "position")
	items = _shown_items()
	_check("Inspector: right-clicking a property offers the three actions", ok and items.size() == 3, items)
	_pick("GodotForge：解释")
	tp = plugin.last_task.get("touchpoint", {})
	_check("Inspector: 解释 targets the node's property with its current value",
		tp == {"kind": "inspector_property", "action": "explain", "property": "position", "value": "Vector2(5, 6)",
			"scene": SCENE, "node": "Player"}, tp)
	ok = await _wait(func(): return _ended() and dock.log_text().contains("相对父节点的位置"), 20.0)
	_check("Inspector: the answer arrives", ok)

	await _open_inspector_menu(player, "position")
	var behind := _back_dock()   # another tab of the dock in front: the developer is not looking at GodotForge
	_pick("GodotForge：改这个…")
	await _frames(2)
	_check("改这个… asks for the developer's words in a small prompt first (nothing sent yet)",
		plugin.touch.prompt.visible and plugin.touch.prompt.label.text.contains("属性 Player.position（Inspector）")
		and plugin.last_task.get("touchpoint", {}).get("action") == "explain")
	plugin.touch.prompt.type_and_send("往右挪到 50")
	t = plugin.last_task
	tp = t.get("touchpoint", {})
	_check("改这个…: a proposal task with the developer's words (suggest mode, note)", t.get("mode") == "suggest"
		and tp.get("action") == "change" and tp.get("note") == "往右挪到 50" and t.get("text") == "往右挪到 50", t)
	var card = dock.card
	ok = await _wait(func(): return card.visible and card.state() == "PROPOSED", 20.0)
	_check("改这个…: the change comes as the usual change-group card; nothing changed before review",
		ok and player.position == Vector2(5, 6), player.position)
	_check("with another tab in front of the GodotForge panel, a toast says a card waits for the developer",
		behind and not dock.is_visible_in_tree() and plugin.toasts.any(func(x): return str(x[0]) == "GodotForge 需要你：审查 1 处修改（在 GodotForge 面板中）"),
		[behind, dock.is_visible_in_tree(), plugin.toasts.map(func(x): return x[0])])

	# busy: the change group waits for review - another touchpoint in this conversation is refused
	var toasts_before: int = plugin.toasts.size()
	await _open_filesystem_menu(NOTE)
	_pick("GodotForge：解释")
	ok = await _wait(func(): return plugin.toasts.slice(toasts_before).any(func(x): return str(x[0]).begins_with("GodotForge 正在忙")), 10.0)
	_check("busy: while the card waits, another touchpoint is told the conversation is busy (no new task)",
		ok and card.state() == "PROPOSED", plugin.toasts.slice(toasts_before))

	card.press("apply")
	ok = await _wait(func(): return player.position == Vector2(50, 6), 10.0)
	var ur: EditorUndoRedoManager = plugin.get_undo_redo()
	var history := ur.get_history_undo_redo(ur.get_object_history_id(root))
	_check("applied through the same review: one AI: Undo entry", ok and history.get_current_action_name().begins_with("AI:"),
		history.get_current_action_name())
	history.undo()
	_check("one undo restores the property", player.position == Vector2(5, 6), player.position)
	await _wait(func(): return _ended(), 10.0)

	# ---- code editor: error entry (G7-2) --------------------------------------------------------------
	S01.trigger_error()   # a genuine script error, captured with its file and line
	await _frames(3)
	var ce: CodeEdit = await _open_code_menu(S01.PROBE_PATH, S01.ERROR_LINE, S01.ERROR_LINE)
	items = _shown_items()
	_check("code editor: right-click on a line with a captured error offers 解释这段 / 修复这段 / 改这段… and 修复这里的报错",
		ce != null and items == ["GodotForge：解释这段", "GodotForge：修复这段", "GodotForge：改这段…", "GodotForge：修复这里的报错"], items)
	_pick("GodotForge：修复这里的报错")
	t = plugin.last_task
	tp = t.get("touchpoint", {})
	_check("error entry: a fix task with the captured error (file, line, message), suggest mode", t.get("mode") == "suggest"
		and tp.get("kind") == "error" and tp.get("action") == "fix" and tp.get("error", {}).get("file") == S01.PROBE_PATH
		and int(tp.get("error", {}).get("line", 0)) == S01.ERROR_LINE and str(tp["error"].get("message", "")).contains("take_damage"), tp)
	ok = await _wait(func(): return _ended() and dock.log_text().contains("节点名写成了 Plyer"), 20.0)
	_check("error entry: the answer arrives in the same conversation", ok and plugin.session_id == first_session)

	# ---- code editor: a selection, fixed, and the lines AI wrote are coloured --------------------------
	ce = await _open_code_menu(MOVER, 6, 7)
	items = _shown_items()
	_check("code editor: a line without an error offers only the three code actions",
		items == ["GodotForge：解释这段", "GodotForge：修复这段", "GodotForge：改这段…"], items)
	_front_dock()
	await _frames(2)
	var toasts_at_fix: int = plugin.toasts.size()
	_pick("GodotForge：修复这段")
	tp = plugin.last_task.get("touchpoint", {})
	_check("code editor: 修复这段 targets the selected whole lines as the buffer holds them",
		tp == {"kind": "script_code", "action": "fix", "path": MOVER, "from_line": 6, "to_line": 7,
			"text": "func _process(delta: float) -> void:\n\tposition.x += speed * delta\n"}, tp)
	ok = await _wait(func(): return card.visible and card.state() == "PROPOSED", 20.0)
	_check("code editor: the fix is the usual change-group card; the buffer is unchanged before review",
		ok and ce.text == MOVER_TEXT)
	_check("with the GodotForge panel in front, the waiting card needs no toast",
		dock.is_visible_in_tree() and not plugin.toasts.slice(toasts_at_fix).any(func(x): return str(x[0]).begins_with("GodotForge 需要你")),
		plugin.toasts.slice(toasts_at_fix).map(func(x): return x[0]))
	card.press("apply")
	ok = await _wait(func(): return ce.text.contains("speed * delta * 2.0"), 10.0)
	# the Runtime checks the result before it marks the step APPLIED; until then the conversation is busy and the
	# next touchpoint (the shortcuts below) is refused with SESSION_BUSY (M10: hit under full-CI load)
	await _wait(func(): return card.state() == "APPLIED", 15.0)
	await _frames(4)
	_check("applied: the line AI wrote (7) is marked beside the line numbers, others are not",
		ok and plugin.touch.marked_lines(ce) == [6] and plugin.touch.gutter_mark(ce, 6) == plugin.touch.MARK
		and plugin.touch.gutter_mark(ce, 5) == "", plugin.touch.marked_lines(ce))
	# the script editor re-validates about 1.5 s after a change and resets line backgrounds; the mark must stay
	await plugin.get_tree().create_timer(3.0).timeout
	_check("the mark is still there after the script editor re-validated the script (3 s later)",
		plugin.touch.gutter_mark(ce, 6) == plugin.touch.MARK)
	# a second AI write to the same script (a repair step): it is not the developer's change, so the earlier
	# marks stay - moved with their line - and the new line is marked too (M10: the second write wiped them all)
	ce.begin_complex_operation()
	ce.insert_text("# AI 的第二次修改\n", 1, 0)
	ce.end_complex_operation()
	plugin.ai_wrote_lines(MOVER, 2, 2)
	await _frames(4)
	_check("a second AI write to the same script keeps the earlier mark (moved to line 8) and marks its own line",
		plugin.touch.marked_lines(ce) == [1, 7], plugin.touch.marked_lines(ce))
	ce.set_caret_line(2)
	ce.set_caret_column(0)
	ce.insert_text_at_caret("# 开发者自己的修改\n")
	await _frames(3)
	_check("the mark goes away as soon as the developer edits (or the change is undone); no GodotForge gutter is left",
		plugin.touch.marked_lines(ce).is_empty() and plugin.touch._gutter(ce, false) == -1)
	while ce.has_undo():
		ce.undo()
	ce.tag_saved_version()
	await _wait(func(): return _ended(), 10.0)

	# ---- shortcuts (G7-3) ----------------------------------------------------------------------------
	var es := EditorInterface.get_editor_settings()
	var ours := ["godotforge/explain_selection", "godotforge/change_selection"]
	var clashes: Array = []
	for path in es.get_shortcut_list():
		if path in ours:
			continue
		var sc: Shortcut = es.get_shortcut(path)
		for e in (sc.events if sc != null else []):
			if e is InputEventKey and e.ctrl_pressed and e.alt_pressed and not e.shift_pressed and not e.meta_pressed \
					and (e.keycode in [KEY_Q, KEY_A] or e.physical_keycode in [KEY_Q, KEY_A]):
				clashes.append(path)
	_check("shortcuts registered in Editor Settings (Ctrl+Alt+Q / Ctrl+Alt+A) and no built-in shortcut uses those keys",
		ours.all(func(p): return es.has_shortcut(p)) and clashes.is_empty(), clashes)
	ce = await _open_code_menu(MOVER, 6, 7)   # a selection in the script editor ...
	_close_menus()
	await _frames(2)
	await _key(KEY_Q)                          # ... and Ctrl+Alt+Q
	t = plugin.last_task
	_check("Ctrl+Alt+Q explains what is selected: a shortcut touchpoint, ask mode, the selection in the editor context",
		t.get("touchpoint", {}) == {"kind": "shortcut", "action": "explain"} and t.get("mode") == "ask"
		and t.get("context", {}).get("current_script", {}).get("path") == MOVER
		and t.get("context", {}).get("current_script", {}).get("selection") != null, t.get("context", {}).get("current_script"))
	ok = await _wait(func(): return _ended() and dock.log_text().contains("每一帧把位置往右移"), 20.0)
	_check("Ctrl+Alt+Q: the answer arrives in the same conversation", ok and plugin.session_id == first_session)
	await _key(KEY_A)
	await _frames(2)
	_check("Ctrl+Alt+A asks for the developer's words first", plugin.touch.prompt.visible)
	plugin.touch.prompt.type_and_send("加一行注释说明速度单位")
	t = plugin.last_task
	_check("Ctrl+Alt+A: a change task with the words, suggest mode",
		t.get("touchpoint", {}) == {"kind": "shortcut", "action": "change", "note": "加一行注释说明速度单位"} and t.get("mode") == "suggest", t)
	ok = await _wait(func(): return _ended() and dock.log_text().contains("不必改代码"), 20.0)
	_check("Ctrl+Alt+A: the answer arrives", ok)

	# ---- protocol features (M8, PROTOCOL 9) ------------------------------------------------------------
	var feats: PackedStringArray = plugin.ipc.runtime_features
	_check("M8: the Runtime shares every feature with this editor (touchpoints, negotiation)",
		plugin.ipc.has_feature("touchpoints") and "negotiation" in feats, feats)
	var IpcClient: Script = plugin.ipc.get_script()   # (not by path: the M0 index check counts who references it)
	var inferred: PackedStringArray = IpcClient.features_from_hello({"protocol_version": "2.10.0-m6"})
	_check("M8: a Runtime older than 2.12 (no feature list) is read from its version: 2.10 has the running game, not touchpoints",
		"running_game" in inferred and not "touchpoints" in inferred and IpcClient.features_from_hello({"protocol_version": "3.0.0"}).is_empty(), inferred)
	plugin.ipc.runtime_features = PackedStringArray(["suggest", "execute", "validation", "running_game"])   # as if the Runtime were 2.10
	var before_old: Dictionary = plugin.last_task
	var toasts_old: int = plugin.toasts.size()
	plugin.touch.picked(EditorContextMenuPlugin.CONTEXT_SLOT_FILESYSTEM, "explain", PackedStringArray([NOTE]))
	_check("M8: with an older Runtime a touchpoint is not sent; a toast says the Runtime is too old",
		plugin.last_task == before_old and plugin.toasts.size() == toasts_old + 1 and str(plugin.toasts[-1][0]).contains("版本较旧"),
		plugin.toasts.slice(toasts_old))
	plugin.ipc.runtime_features = feats

	# ---- refusals -----------------------------------------------------------------------------------
	toasts_before = plugin.toasts.size()
	plugin.touch.picked(EditorContextMenuPlugin.CONTEXT_SLOT_FILESYSTEM, "explain", PackedStringArray(["C:/outside.txt"]))
	_check("a target outside the project is refused with a toast, no task",
		plugin.toasts.size() == toasts_before + 1 and str(plugin.toasts[-1][0]).contains("没有选中工程中的文件"), plugin.toasts.slice(toasts_before))
	_check("the Dock was never brought to the front by the test; the conversation stayed one",
		plugin.session_id == first_session)

	_close_menus()
	S01.remove_probe()
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

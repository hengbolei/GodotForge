@tool
extends EditorPlugin
## Prototype for docs/design/FRONTEND.md section 6. On start (GF_PROTO=1) it:
##  F-03  registers settings under godotforge/ and looks at how the dialog lists them (basic / advanced, name)
##  F-02  opens the Editor Settings dialog from code and tries to select the GodotForge section
##  F-01  checks whether an EditorInspectorPlugin runs there and its custom controls appear
##  F-04  looks at the dialog window: exclusive (modal), embedded or native, does the editor keep processing
## and writes report.json (and a picture of the dialog) next to project.godot, then quits.
## It changes nothing but its own godotforge/proto_* editor settings, which it erases again.

const INSPECTOR := preload("res://addons/gf_proto/inspector.gd")
const KEYS := ["godotforge/proto_model/selected", "godotforge/proto_model/api_key", "godotforge/proto_project/this_project",
	"godotforge/模型服务/当前模型"]

var insp
var report: Dictionary = {}
var _frames := 0


func _enter_tree() -> void:
	insp = INSPECTOR.new()
	add_inspector_plugin(insp)
	if OS.get_environment("GF_PROTO") == "1":
		_run.call_deferred()


func _exit_tree() -> void:
	remove_inspector_plugin(insp)


func _process(_d: float) -> void:
	_frames += 1


func _wait(n: int) -> void:
	for i in n:
		await get_tree().process_frame


func _all(root: Node, cls: String) -> Array:
	return root.find_children("*", cls, true, false)


func _run() -> void:
	set_process(true)
	await _wait(30)
	var es := EditorInterface.get_editor_settings()
	# ---- F-03: register --------------------------------------------------------------------
	es.set_setting(KEYS[0], "deepseek")
	es.set_initial_value(KEYS[0], "fake", false)
	es.add_property_info({"name": KEYS[0], "type": TYPE_STRING, "hint": PROPERTY_HINT_ENUM, "hint_string": "fake,deepseek,local",
		"usage": PROPERTY_USAGE_DEFAULT | PROPERTY_USAGE_EDITOR_BASIC_SETTING})   # does add_property_info take a usage?
	es.set_setting(KEYS[1], "")
	es.add_property_info({"name": KEYS[1], "type": TYPE_STRING})
	es.set_setting(KEYS[2], "")
	es.add_property_info({"name": KEYS[2], "type": TYPE_STRING})
	es.set_setting(KEYS[3], "deepseek")   # can a subsection have a Chinese name?
	var listed := []
	for p in es.get_property_list():
		if str(p["name"]).begins_with("godotforge/"):
			listed.append({"name": p["name"], "usage": p["usage"],
				"basic": (int(p["usage"]) & PROPERTY_USAGE_EDITOR_BASIC_SETTING) != 0})
	report["f03_registered"] = listed

	# ---- F-02: open the dialog from code -------------------------------------------------------
	var root := get_tree().root
	var found := {}
	for pm in _all(root, "PopupMenu"):
		var m := pm as PopupMenu
		for i in m.item_count:
			var sc := m.get_item_shortcut(i)
			var sc_name := sc.resource_name if sc != null else ""
			var t := m.get_item_text(i)
			if t.begins_with("Editor Settings") or t.contains("编辑器设置") or sc_name.contains("editor_settings"):
				found = {"menu": str(m.get_path()), "index": i, "id": m.get_item_id(i), "text": t, "shortcut": sc_name}
				break
		if not found.is_empty():
			break
	report["f02_menu_item"] = found
	var dlg: Window = null
	if not found.is_empty():
		var menu := get_node(NodePath(found["menu"])) as PopupMenu
		menu.id_pressed.emit(int(found["id"]))
		await _wait(20)
		for w in _all(root, "Window"):
			if w.get_class() == "EditorSettingsDialog":
				dlg = w
	report["f02_dialog_opened"] = dlg != null and dlg.visible
	if dlg == null:
		_finish()
		return

	# ---- F-03: the section tree, basic and advanced ---------------------------------------------
	var adv: CheckButton = null
	var checks := []
	for cb in _all(dlg, "CheckButton"):
		checks.append({"text": (cb as CheckButton).text, "pressed": (cb as CheckButton).button_pressed})
		if (cb as CheckButton).text.contains("Advanced") or (cb as CheckButton).text.contains("高级"):
			adv = cb
	report["f03_check_buttons"] = checks
	# the developer's own toggle: GF_PROTO_ADVANCED=0/1 says what it was before any prototype run
	var adv_before := adv != null and adv.button_pressed
	if OS.get_environment("GF_PROTO_ADVANCED") in ["0", "1"]:
		adv_before = OS.get_environment("GF_PROTO_ADVANCED") == "1"
	report["f03_advanced_restored_to"] = adv_before
	if adv != null:
		adv.button_pressed = false   # basic view first (the editor remembers this toggle)
		await _wait(10)
	report["f03_sections_basic"] = _sections(dlg)
	if adv != null:
		adv.button_pressed = true
		await _wait(10)
	report["f03_sections_advanced"] = _sections(dlg)

	# ---- F-02: select our section (its first subsection: the top-level item is a heading) -----------
	var item := _find_section(dlg)
	report["f02_section_item"] = item.get_text(0) if item != null else null
	if item != null:
		var subs := []
		var ch := item.get_first_child()
		while ch != null:
			subs.append({"text": ch.get_text(0), "selectable": ch.is_selectable(0)})
			ch = ch.get_next()
		report["f02_subsections"] = subs
		report["f02_heading_selectable"] = item.is_selectable(0)
		var target := item.get_first_child() if item.get_first_child() != null else item
		# prefer the prototype's model subsection
		ch = item.get_first_child()
		while ch != null:
			if ch.get_text(0).to_lower().contains("proto model"):
				target = ch
			ch = ch.get_next()
		var tree := target.get_tree()
		dlg.size = Vector2i(1100, 640)
		dlg.move_to_center()
		tree.scroll_to_item(target, true)
		var before: int = insp.parse_calls
		target.select(0)
		await _wait(15)
		report["f02_selected_after"] = tree.get_selected().get_text(0) if tree.get_selected() != null else null
		report["f02_parse_calls_after_select"] = insp.parse_calls - before
	var search: LineEdit = null
	for le in _all(dlg, "LineEdit"):
		if (le as LineEdit).is_visible_in_tree() and search == null:
			search = le
	report["f02_search_box"] = search != null
	if adv != null:
		adv.button_pressed = adv_before

	# ---- F-01: did our inspector plugin run, are our controls there ------------------------------
	report["f01_can_handle_objects"] = insp.seen_objects
	report["f01_categories"] = insp.categories.slice(0, 20)
	report["f01_parsed"] = insp.parsed
	report["f01_all_names"] = insp.all_names
	report["f01_controls_built"] = insp.built
	var key_row := dlg.find_child("GFProtoKeyRow", true, false)
	var proj_btn := dlg.find_child("GFProtoProjectButton", true, false)
	report["f01_key_row_in_dialog"] = key_row != null and (key_row as Control).is_visible_in_tree()
	report["f01_project_button_in_dialog"] = proj_btn != null and (proj_btn as Control).is_visible_in_tree()
	report["f01_key_value_after"] = es.get_setting(KEYS[1])

	# ---- F-05: lend a persistent panel; the inspector rebuilds; it must come back alive ---------------
	var home := Control.new()
	home.name = "GFProtoHome"
	EditorInterface.get_base_control().add_child(home)
	var precious := VBoxContainer.new()
	precious.name = "GFProtoPrecious"
	var pb := Button.new()
	pb.text = "设置面板（借给编辑器设置）"
	precious.add_child(pb)
	home.add_child(precious)
	insp.lend = precious
	insp.home = home
	if adv != null:
		adv.button_pressed = true   # our section only shows with Advanced Settings on (F-03)
		await _wait(10)
	var proj_item: TreeItem = null
	var model_item: TreeItem = null
	var it2 := _find_section(dlg)
	if it2 != null:
		var ch2 := it2.get_first_child()
		while ch2 != null:
			if ch2.get_text(0).to_lower().contains("proto project"):
				proj_item = ch2
			if ch2.get_text(0).to_lower().contains("proto model"):
				model_item = ch2
			ch2 = ch2.get_next()
	var f05 := []
	if proj_item != null and model_item != null:
		for k in 3:
			proj_item.select(0)
			await _wait(8)
			f05.append(["lent", precious.get_parent() != null and precious.get_parent().name == "GFProtoHolder" and precious.is_visible_in_tree()])
			model_item.select(0)
			await _wait(8)
			f05.append(["back", is_instance_valid(precious) and precious.get_parent() == home])
		proj_item.select(0)
		await _wait(8)
	if adv != null:
		adv.button_pressed = adv_before
	dlg.hide()
	await _wait(10)
	var alive := is_instance_valid(precious)
	report["f05_steps"] = f05
	report["f05_after_close"] = {"alive": alive, "parent": (str(precious.get_parent().name) if alive and precious.get_parent() else ""),
		"lends": insp.lends, "rescues": insp.rescues}
	# reopen once more: lend again, then the editor closes everything
	if alive:
		var menu2 := get_node(NodePath(found["menu"])) as PopupMenu
		menu2.id_pressed.emit(int(found["id"]))
		await _wait(15)
		if proj_item != null and is_instance_valid(proj_item):
			proj_item.select(0)
			await _wait(8)
		report["f05_reopened_lent"] = is_instance_valid(precious) and precious.get_parent() != null and precious.get_parent().name == "GFProtoHolder"

	# ---- F-04: the dialog window ---------------------------------------------------------------
	var f0 := _frames
	await _wait(10)
	report["f04_dialog"] = {"exclusive": dlg.exclusive, "transient": dlg.transient, "embedded": dlg.is_embedded(),
		"popup_window": dlg.popup_window, "always_on_top": dlg.always_on_top, "unfocusable": dlg.unfocusable}
	report["f04_editor_kept_processing"] = _frames > f0
	report["f04_single_window_mode"] = es.get_setting("interface/editor/single_window_mode") if es.has_setting("interface/editor/single_window_mode") else null
	report["display"] = DisplayServer.get_name()
	if DisplayServer.get_name() != "headless":
		await RenderingServer.frame_post_draw
		var img := dlg.get_texture().get_image()
		if img != null:
			img.save_png(ProjectSettings.globalize_path("res://dialog.png"))
			report["picture"] = "dialog.png"
	dlg.hide()
	_finish()


func _sections(dlg: Node) -> Array:
	var out := []
	for t in _all(dlg, "Tree"):
		var r := (t as Tree).get_root()
		if r == null:
			continue
		var it := r.get_first_child()
		while it != null:
			out.append(it.get_text(0))
			it = it.get_next()
		if not out.is_empty():
			break
	return out


func _find_section(dlg: Node) -> TreeItem:
	for t in _all(dlg, "Tree"):
		var r := (t as Tree).get_root()
		if r == null:
			continue
		var it := r.get_first_child()
		while it != null:
			if it.get_text(0).to_lower().replace(" ", "") == "godotforge":
				return it
			it = it.get_next()
	return null


func _finish() -> void:
	var es := EditorInterface.get_editor_settings()
	for k in KEYS:
		if es.has_setting(k):
			es.erase(k)
	var f := FileAccess.open(ProjectSettings.globalize_path("res://report.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify(report, "  "))
	f.close()
	print("GF_PROTO done")
	get_tree().quit(0)

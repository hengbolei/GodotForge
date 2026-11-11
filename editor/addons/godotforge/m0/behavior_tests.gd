@tool
extends RefCounted
## M0 editor API behaviour tests (ROADMAP G0-3). Run inside the editor:
##   GODOTFORGE_M0_BEHAVIOR=1 [GODOTFORGE_M0_PROBE_QUIT=1]
## Each test records observations; a failure in one test does not stop the others.

const SCENE := "res://scenes/m0_behavior.tscn"
const SCRIPT_PATH := "res://scripts/m0_buffer_test.gd"
const SCRIPT_TEXT := "extends Node\n\nvar hp := 3\n\n\nfunc _ready() -> void:\n\tpass\n"

var plugin: EditorPlugin
var results := {}


func _init(p: EditorPlugin) -> void:
	plugin = p


func _frames(n := 2) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func run() -> Dictionary:
	await _frames(5)
	results["undo_shortcut"] = await _test_undo_shortcut()
	results["script_buffer"] = await _test_script_buffer()
	results["logger"] = await _test_logger()
	results["context_menu"] = await _test_context_menu()
	results["lsp"] = await _test_lsp()
	results["headless"] = DisplayServer.get_name() == "headless"
	results["generated_at"] = Time.get_datetime_string_from_system(true)
	return results


# 1. Does a real Ctrl+Z key event undo an action committed through EditorUndoRedoManager?
func _test_undo_shortcut() -> Dictionary:
	var r := {}
	EditorInterface.open_scene_from_path(SCENE)
	EditorInterface.set_main_screen_editor("2D")
	await _frames()
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return {"ok": false, "error": "scene did not open"}
	var n := Node2D.new()
	n.name = "UndoProbe"
	var ur := plugin.get_undo_redo()
	ur.create_action("AI: 添加 UndoProbe", UndoRedo.MERGE_DISABLE, root)
	ur.add_do_method(root, "add_child", n, true)
	ur.add_do_property(n, "owner", root)
	ur.add_do_reference(n)
	ur.add_undo_method(root, "remove_child", n)
	ur.commit_action()
	r["added"] = root.has_node("UndoProbe")
	var history := ur.get_history_undo_redo(ur.get_object_history_id(root))
	r["current_action_name"] = history.get_current_action_name()

	var vp := EditorInterface.get_base_control().get_viewport()
	for pressed in [true, false]:
		var ev := InputEventKey.new()
		ev.keycode = KEY_Z
		ev.physical_keycode = KEY_Z
		ev.ctrl_pressed = true
		ev.pressed = pressed
		vp.push_input(ev)
		await _frames()
	r["removed_by_ctrl_z"] = not root.has_node("UndoProbe")
	if not r["removed_by_ctrl_z"]:
		# Fallback path used by M0 debug.undo, for comparison.
		r["history_undo_fallback"] = history.undo()
		r["removed_by_history_undo"] = not root.has_node("UndoProbe")
	r["ok"] = r["added"] and r["removed_by_ctrl_z"]
	return r


# 2. Edit an open script's buffer: one undo step, buffer dirty, disk untouched.
func _test_script_buffer() -> Dictionary:
	var r := {}
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path("res://scripts"))
	var f := FileAccess.open(SCRIPT_PATH, FileAccess.WRITE)
	f.store_string(SCRIPT_TEXT)
	f.close()
	var efs := EditorInterface.get_resource_filesystem()
	efs.update_file(SCRIPT_PATH)
	await _frames()
	r["filesystem_type_after_update_file"] = efs.get_file_type(SCRIPT_PATH)

	var script := load(SCRIPT_PATH)
	EditorInterface.edit_script(script)
	await _frames(3)
	var se := EditorInterface.get_script_editor()
	var cur := se.get_current_editor()
	if cur == null:
		r["ok"] = false
		r["error"] = "no current script editor"
		return r
	var ce := cur.get_base_editor() as CodeEdit
	r["base_editor_is_code_edit"] = ce != null
	if ce == null:
		r["ok"] = false
		return r
	r["buffer_matches_disk_initially"] = ce.text == SCRIPT_TEXT
	var saved_version := ce.get_saved_version()

	# Replace "var hp := 3" (line 2) with "var hp := 10" as one complex operation.
	ce.begin_complex_operation()
	ce.remove_text(2, 0, 2, ce.get_line(2).length())
	ce.insert_text("var hp := 10", 2, 0)
	ce.end_complex_operation()
	await _frames()
	r["buffer_changed"] = ce.get_line(2) == "var hp := 10"
	r["disk_unchanged"] = FileAccess.get_file_as_string(SCRIPT_PATH) == SCRIPT_TEXT
	r["buffer_marked_unsaved"] = ce.get_version() != saved_version
	r["has_undo"] = ce.has_undo()

	ce.undo()
	await _frames()
	r["single_undo_restores_text"] = ce.text == SCRIPT_TEXT
	r["undo_back_to_saved_version"] = ce.get_version() == saved_version
	ce.redo()
	r["redo_reapplies"] = ce.get_line(2) == "var hp := 10"
	ce.undo()  # leave the buffer clean
	r["ok"] = r["buffer_changed"] and r["disk_unchanged"] and r["buffer_marked_unsaved"] \
		and r["single_undo_restores_text"] and r["redo_reapplies"]
	return r


# 3. OS.add_logger captures print / push_error / push_warning.
func _test_logger() -> Dictionary:
	var r := {}
	var cls = load("res://addons/godotforge/m0/capture_logger.gd")
	if cls == null or not cls.can_instantiate():
		return {"ok": false, "error": "capture_logger.gd failed to load or cannot be instantiated", "loaded": cls != null}
	var logger = cls.new()
	OS.add_logger(logger)
	print("gf-probe-message")
	push_warning("gf-probe-warning")
	push_error("gf-probe-error")
	await _frames()
	OS.remove_logger(logger)
	var snap: Dictionary = logger.snapshot()
	r["message_captured"] = snap["messages"].any(func(m): return "gf-probe-message" in str(m["message"]))
	r["warning_captured"] = snap["errors"].any(func(e): return "gf-probe-warning" in str(e["code"]) + str(e["rationale"]))
	r["error_captured"] = snap["errors"].any(func(e): return "gf-probe-error" in str(e["code"]) + str(e["rationale"]))
	var sample: Array = snap["errors"].filter(func(e): return "gf-probe-error" in str(e["code"]) + str(e["rationale"]))
	r["error_sample"] = sample[0] if not sample.is_empty() else null
	r["ok"] = r["message_captured"] and r["warning_captured"] and r["error_captured"]
	return r


# 4. EditorContextMenuPlugin registration (the UI click itself needs a manual check).
func _test_context_menu() -> Dictionary:
	var cls = load("res://addons/godotforge/m0/context_menu_probe.gd")
	if cls == null:
		return {"ok": false, "error": "context_menu_probe.gd failed to load"}
	var cm = cls.new()
	plugin.add_context_menu_plugin(EditorContextMenuPlugin.CONTEXT_SLOT_SCENE_TREE, cm)
	await _frames()
	plugin.remove_context_menu_plugin(cm)
	return {"ok": true, "registered_and_removed": true, "ui_click": "needs manual check in GUI editor"}


# 5. Built-in GDScript language server: connect, initialize, get diagnostics for a broken script.
func _test_lsp() -> Dictionary:
	var r := {}
	var es := EditorInterface.get_editor_settings()
	var host := str(es.get_setting("network/language_server/remote_host"))
	var port := int(es.get_setting("network/language_server/remote_port"))
	r["endpoint"] = "%s:%d" % [host, port]
	var tcp := StreamPeerTCP.new()
	if tcp.connect_to_host(host, port) != OK:
		r["ok"] = false
		r["error"] = "connect_to_host failed"
		return r
	var waited := 0
	while waited < 180:
		tcp.poll()
		if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTING:
			break
		await _frames(1)
		waited += 1
	r["connected"] = tcp.get_status() == StreamPeerTCP.STATUS_CONNECTED
	if not r["connected"]:
		r["ok"] = false
		r["status"] = tcp.get_status()
		return r

	var root_uri := "file:///" + ProjectSettings.globalize_path("res://").trim_suffix("/").trim_prefix("/")
	_lsp_send(tcp, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
		"params": {"processId": OS.get_process_id(), "rootUri": root_uri, "capabilities": {}}})
	var init = await _lsp_wait(tcp, func(m): return m.get("id") != null and int(m.get("id")) == 1, 300)
	r["initialize_ok"] = init != null and init.has("result")
	if init != null and init.has("result"):
		r["server_capabilities_keys"] = init["result"].get("capabilities", {}).keys()
	_lsp_send(tcp, {"jsonrpc": "2.0", "method": "initialized", "params": {}})

	var bad_uri := root_uri + "/scripts/m0_lsp_broken.gd"
	_lsp_send(tcp, {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
		"uri": bad_uri, "languageId": "gdscript", "version": 1,
		"text": "extends Node\n\nfunc _ready() -> void:\n\tvar x: int = \"not an int\"\n\tundefined_call()\n"}}})
	var diag = await _lsp_wait(tcp, func(m): return m.get("method") == "textDocument/publishDiagnostics", 300)
	r["diagnostics_received"] = diag != null
	if diag != null:
		var ds: Array = diag["params"].get("diagnostics", [])
		r["diagnostic_count"] = ds.size()
		r["diagnostics"] = ds.map(func(d): return {"line": d["range"]["start"]["line"], "message": d.get("message", "")})
	tcp.disconnect_from_host()
	r["ok"] = r["connected"] and r["initialize_ok"] and r["diagnostics_received"]
	return r


var _lsp_buf := PackedByteArray()


func _lsp_send(tcp: StreamPeerTCP, msg: Dictionary) -> void:
	var body := JSON.stringify(msg).to_utf8_buffer()
	tcp.put_data(("Content-Length: %d\r\n\r\n" % body.size()).to_utf8_buffer())
	tcp.put_data(body)


func _lsp_wait(tcp: StreamPeerTCP, pred: Callable, max_frames: int):
	for i in max_frames:
		tcp.poll()
		var avail := tcp.get_available_bytes()
		if avail > 0:
			var got := tcp.get_data(avail)
			if got[0] == OK:
				_lsp_buf.append_array(got[1])
		while true:
			var msg = _lsp_take()
			if msg == null:
				break
			if typeof(msg) == TYPE_DICTIONARY and pred.call(msg):
				return msg
		await _frames(1)
	return null


func _lsp_take():
	var text := _lsp_buf.get_string_from_ascii()
	var sep := text.find("\r\n\r\n")
	if sep < 0:
		return null
	var header := text.substr(0, sep)
	var length := -1
	for line in header.split("\r\n"):
		if line.to_lower().begins_with("content-length:"):
			length = int(line.split(":")[1].strip_edges())
	var start := sep + 4
	if length < 0 or _lsp_buf.size() < start + length:
		return null
	var body := _lsp_buf.slice(start, start + length).get_string_from_utf8()
	_lsp_buf = _lsp_buf.slice(start + length)
	return JSON.parse_string(body)

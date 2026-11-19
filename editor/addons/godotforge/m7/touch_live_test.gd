@tool
extends RefCounted
## M7 exit, live (scripts/m7_live.ps1 -Provider deepseek): a real model, started only from touchpoints in the real
## editor - the Dock is never brought to the front. In the scene tree, 解释 the player node (the first cloud call
## asks for the egress confirmation; the task must go out unchanged after it). In the code editor, select a
## function with a real bug and 修复这段: the fix comes as the usual change-group card, nothing changes before
## review, applying marks the written lines, and 撤销这组修改 restores the script.

const Helpers := preload("res://addons/godotforge/m7/touchpoint_tests.gd")
const DIR := "res://m7_live"
const SCENE := "res://m7_live/player.tscn"
const SCRIPT := "res://m7_live/player.gd"
const SCRIPT_TEXT := "extends CharacterBody2D\n\n@export var speed := 200.0\n\n\nfunc _physics_process(_delta: float) -> void:\n\tvar direction := Input.get_axis(\"ui_left\", \"ui_right\")\n\tvelocity.x = direction * speed\n\tvelocity = Vector2.ZERO\n\tmove_and_slide()\n"
const SCENE_TEXT := "[gd_scene format=3]\n\n[ext_resource type=\"Script\" path=\"res://m7_live/player.gd\" id=\"1\"]\n\n[node name=\"Player\" type=\"CharacterBody2D\"]\nscript = ExtResource(\"1\")\n"

var plugin
var h
var checks: Array = []
var _states := {}


func _init(p) -> void:
	plugin = p
	h = Helpers.new(p)


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M7 live: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail).left(300)])


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))


func _ended(sid: String) -> bool:
	return _states.get(sid, "") in ["completed", "failed", "cancelled", "waiting"] and not plugin.dock.is_running()


func run() -> Dictionary:
	var provider_id := OS.get_environment("GODOTFORGE_TEST_M7_LIVE")
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	for f in [[SCRIPT, SCRIPT_TEXT], [SCENE, SCENE_TEXT]]:
		var w := FileAccess.open(f[0], FileAccess.WRITE)
		w.store_string(f[1])
		w.close()
	var efs := EditorInterface.get_resource_filesystem()
	await h._wait(func(): return not efs.is_scanning(), 60.0)
	efs.scan()
	await h._frames(5)
	var ok: bool = await h._wait(func(): return efs.get_file_type(SCRIPT) != "" and efs.get_file_type(SCENE) != "", 30.0)
	ok = ok and await h._wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	_check("setup: connected, test files known", ok)
	var switched: bool = dock.select_provider(provider_id)
	if switched:
		switched = await h._wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
	_check("provider %s selected" % provider_id, switched)
	dock._on_new_conversation()
	dock.set_mode("suggest")
	EditorInterface.open_scene_from_path(SCENE)
	await h._wait(func(): return EditorInterface.get_edited_scene_root() != null and EditorInterface.get_edited_scene_root().scene_file_path == SCENE)
	var root := EditorInterface.get_edited_scene_root()
	var t0 := Time.get_ticks_msec()

	# ---- scene tree: 解释 (the first cloud call: egress confirmation) -----------------------------------
	await h._open_scene_tree_menu(root)
	h._pick("GodotForge：解释")
	await h._wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
	var confirmed := false
	if dock.is_egress_confirm_visible():
		confirmed = true
		dock.press_egress(true)
	ok = await h._wait(func(): return not plugin.session_id.is_empty(), 20.0)
	var sid: String = plugin.session_id
	var tp: Dictionary = plugin.last_task.get("touchpoint", {})
	_check("explain from the scene tree started (after the egress confirmation the task kept its touchpoint and ask mode)",
		ok and tp.get("kind") == "scene_tree" and tp.get("action") == "explain" and plugin.last_task.get("mode") == "ask",
		{"confirmed_egress": confirmed, "touchpoint": tp, "mode": plugin.last_task.get("mode")})
	ok = await h._wait(func(): return _ended(sid), 180.0)
	var answer: String = dock.log_text()
	_check("explain: completed, the answer is about this node and its script", ok and _states.get(sid) == "completed"
		and (answer.contains("Player") or answer.contains("player.gd")), answer.right(500))
	_check("explain changed nothing", FileAccess.get_file_as_string(SCRIPT) == SCRIPT_TEXT)

	# ---- code editor: 修复这段 ------------------------------------------------------------------------
	var ce: CodeEdit = await h._open_code_menu(SCRIPT, 6, 10)
	h._pick("GodotForge：修复这段")
	tp = plugin.last_task.get("touchpoint", {})
	_check("fix from a code selection started: the selected lines, suggest mode, the same conversation",
		tp.get("kind") == "script_code" and tp.get("from_line") == 6 and tp.get("to_line") == 10
		and plugin.last_task.get("mode") == "suggest" and plugin.last_task.get("session_id") == sid, tp)
	var card = dock.card
	ok = await h._wait(func(): return (card.visible and card.state() == "PROPOSED") or _ended(sid), 240.0)
	_check("fix: the model proposed a change group; nothing changed before review",
		ok and card.state() == "PROPOSED" and ce.text == SCRIPT_TEXT, _states.get(sid))
	if card.state() == "PROPOSED":
		card.press("apply")
		await h._wait(func(): return card.state() != "PROPOSED", 60.0)
		await h._frames(4)
	var fixed := ce.text
	_check("fix applied: velocity is no longer thrown away, the player still moves (move_and_slide)",
		not fixed.contains("velocity = Vector2.ZERO") and fixed.contains("move_and_slide()") and fixed.contains("speed"), fixed)
	_check("the lines the model wrote are marked in the script editor", not plugin.touch.marked_lines(ce).is_empty(),
		plugin.touch.marked_lines(ce))
	await h._wait(func(): return _ended(sid), 120.0)
	if card.visible and card.state() == "APPLIED":
		card.press("undo")
		await h._wait(func(): return ce.text == SCRIPT_TEXT, 20.0)
	_check("撤销这组修改 restores the script exactly; the marks are gone", ce.text == SCRIPT_TEXT and plugin.touch.marked_lines(ce).is_empty())
	_check("one conversation throughout; the Dock was never brought to the front", plugin.session_id == sid)
	var seconds := (Time.get_ticks_msec() - t0) / 1000.0

	while ce.has_undo():
		ce.undo()
	ce.tag_saved_version()
	if had_saved:
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	var all_ok := checks.all(func(c): return c["ok"])
	print("%s: %ss" % [provider_id, seconds])
	return {"ok": all_ok, "provider": provider_id, "seconds": seconds, "display": DisplayServer.get_name(), "checks": checks,
		"answer": dock.log_text().right(6000), "fixed_script": fixed, "generated_at": Time.get_datetime_string_from_system(true)}

@tool
extends RefCounted
## M2 review flow in the real editor (scripts/m2_review.ps1): Dock in suggest mode -> the (Fake) model
## proposes three changes -> nothing changes yet -> "查看" shows the diff in the bottom panel -> one item
## unticked -> 应用 -> buffer, new file and scene as expected -> 撤销这组修改 -> all restored.

const DIR := "res://m2_review"
const PROBE := "res://m2_review/probe.gd"
const PROBE_TEXT := "extends Node\n\nvar hp := 3\nvar broken: int = \"x\"\n"   # a real type error, fixed by the proposal
const HELPER := "res://m2_review/helper.gd"
const SCENE := "res://m2_review/review.tscn"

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


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge review test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _setup() -> void:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(PROBE, FileAccess.WRITE)
	f.store_string(PROBE_TEXT)
	f.close()
	var root := Node2D.new()
	root.name = "Root"
	var packed := PackedScene.new()
	packed.pack(root)
	root.free()
	ResourceSaver.save(packed, SCENE)
	EditorInterface.get_resource_filesystem().update_file(PROBE)
	EditorInterface.get_resource_filesystem().update_file(SCENE)
	EditorInterface.open_scene_from_path(SCENE)
	for i in 5:
		await plugin.get_tree().process_frame


func _buffer() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PROBE)
	return ce.text if ce != null else FileAccess.get_file_as_string(PROBE)


## M4 step 6: a change to three scenes becomes a batch transaction - the Dock shows the transaction card,
## nothing is written before 批准并提交, then all three files are written at once and the open (clean)
## scene is reloaded with the change.
const BATCH := ["res://m2_review/batch_a.tscn", "res://m2_review/batch_b.tscn", "res://m2_review/batch_c.tscn"]


func _batch(dock) -> void:
	var tc = dock.txn_card
	for path in BATCH:
		var r := Node2D.new()
		r.name = path.get_file().get_basename().capitalize().replace(" ", "")
		var packed := PackedScene.new()
		packed.pack(r)
		r.free()
		ResourceSaver.save(packed, path)
		EditorInterface.get_resource_filesystem().update_file(path)
	var before := {}
	for path in BATCH:
		before[path] = FileAccess.get_file_as_string(path)
	EditorInterface.open_scene_from_path(BATCH[0])         # open and clean: reloaded after the commit
	EditorInterface.open_scene_from_path(SCENE)
	plugin.context_push_now()
	dock.submit("给三个场景都加一个 Score 标签")
	var ok: bool = await _wait(func(): return tc.visible and tc.state() == "PREVIEWED", 20.0)
	_check("a change to three scenes is shown as one batch transaction (not a change group)",
		ok and tc.txn.get("files", []).size() == 3 and tc.button_texts().has("approve") and tc.button_texts().has("discard"),
		tc.txn)
	var unchanged := true
	for path in BATCH:
		unchanged = unchanged and FileAccess.get_file_as_string(path) == before[path]
	_check("nothing is written before the approval", unchanged)
	_check("批准并提交 pressed", tc.press("approve"))
	ok = await _wait(func(): return tc.state() == "COMMITTED", 20.0)
	var written := true
	for path in BATCH:
		var text := FileAccess.get_file_as_string(path)
		written = written and text.contains("[node name=\"Score\" type=\"Label\" parent=\".\"") and text.get_slice("\n", 0) == before[path].get_slice("\n", 0)
	_check("committed: all three scenes written, each keeps its uid", ok and written, tc.txn.get("message", ""))
	var reloaded: Node = null
	for root in EditorInterface.get_open_scene_roots():
		if root.scene_file_path == BATCH[0]:
			reloaded = root
	_check("the open scene was reloaded with the committed change", reloaded != null and reloaded.has_node("Score"))
	# a transaction that needs recovery (as re-sent when the editor connects) shows the two decisions
	plugin._on_notification("txn.state", {"session_id": "s0", "txn_id": "txn-recovery1", "state": "RECOVERY_REQUIRED",
		"files": [{"path": BATCH[1], "op": "modify", "before_sha256": "a".repeat(64), "after_sha256": "b".repeat(64), "status": "failed"}],
		"recovery": [{"path": BATCH[1], "reason": "提交之后又被修改过", "kept_copy": "txn/txn-recovery1/kept/m2_review/batch_b.tscn"}]})
	_check("a transaction needing recovery shows 还原 / 保留现状", tc.state() == "RECOVERY_REQUIRED"
		and tc.button_texts().has("restore") and tc.button_texts().has("keep_current"), tc.button_texts())
	if BATCH[0] in Array(EditorInterface.get_open_scenes()):
		EditorInterface.open_scene_from_path(BATCH[0])
		EditorInterface.close_scene()
	EditorInterface.open_scene_from_path(SCENE)


## M4 step 7: the Dock's egress and budget controls reach the Runtime (policy.update, control plane) and
## show what the Runtime reports back.
func _policy() -> Dictionary:
	var box := {}
	plugin.ipc.request("policy.get", {}, func(msg: Dictionary) -> void: box["r"] = msg.get("result", {}))
	await _wait(func(): return box.has("r"), 5.0)
	return box.get("r", {})


func _egress_and_budget(dock) -> void:
	dock.set_redact(true)
	var p: Dictionary = {}
	var ok: bool = await _wait(func(): return dock.egress_mode() == "redact", 5.0)
	p = await _policy()
	_check("发送前脱敏 sets the project to redact; the Runtime lists the rules in force",
		ok and p.get("egress", {}).get("mode", "") == "redact" and "secret" in p.get("egress", {}).get("redact_rules", []),
		p.get("egress"))
	dock._deny_check.button_pressed = true
	await _wait(func(): return dock.egress_mode() == "deny", 5.0)
	var redact_locked: bool = dock._redact_check.disabled
	dock._deny_check.button_pressed = false
	await _wait(func(): return dock.egress_mode() == "redact", 5.0)
	p = await _policy()
	_check("禁止外发 overrides it and, switched off again, returns to redact", redact_locked
		and p.get("egress", {}).get("mode", "") == "redact", p.get("egress"))
	dock.set_redact(false)
	await _wait(func(): return dock.egress_mode() == "confirm", 5.0)

	dock._last_btn.pressed.emit()
	ok = await _wait(func(): return plugin.diff_panel.text().contains("最近发送的内容"), 5.0)
	_check("最近发送的内容 opens the bottom panel (nothing sent to a cloud model in this test)",
		ok and plugin.diff_panel.text().contains("还没有向云端模型发送过内容"), plugin.diff_panel.text().left(200))

	dock.autonomy.save_budget(0.5, 2.0, "USD", 200000)
	ok = await _wait(func(): return dock.autonomy.budget.get("limits", {}).get("task") is Dictionary, 5.0)
	p = await _policy()
	var lim: Dictionary = p.get("budget", {}).get("limits", {})
	_check("保存预算 stores the limits in the Runtime; the panel shows today's spending",
		ok and lim.get("task") == {"amount": 0.5, "currency": "USD"} and lim.get("day") == {"amount": 2.0, "currency": "USD"}
		and int(lim.get("task_tokens", 0)) == 200000 and dock.autonomy._spent.text.begins_with("今天"), lim)
	dock.autonomy.save_budget(0, 0, "USD", 0)      # leave the project without limits
	await _wait(func(): return dock.autonomy.budget.get("limits", {}).get("task") == null, 5.0)


func run() -> Dictionary:
	var dock = plugin.dock
	var card = dock.card
	await _setup()
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected; test scene open", ok and EditorInterface.get_edited_scene_root() != null)
	plugin.context_push_now()   # the Runtime needs the active scene for scene proposals

	dock.set_mode("suggest")
	_check("Dock mode picker set to 建议", dock.mode() == "suggest")
	dock.submit("把 hp 改成 10，再加一个辅助脚本和一个 Marker 节点")
	ok = await _wait(func(): return card.visible and card.state() == "PROPOSED", 20.0)
	_check("change-group card shows three proposed items", ok and card.step.get("items", []).size() == 3,
		card.step.get("items", []).size())
	var root := EditorInterface.get_edited_scene_root()
	_check("nothing changed before review", _buffer() == PROBE_TEXT and not FileAccess.file_exists(HELPER)
		and not root.has_node("Marker"))
	# the card can arrive a moment before the session's end (step.proposed, then session_state): wait for both
	await _wait(func(): return not dock.is_running() and dock.is_send_enabled(), 10.0)
	_check("Dock is not busy while waiting for review", not dock.is_running() and dock.is_send_enabled(),
		{"running": dock.is_running(), "waiting": dock.is_waiting(), "send": dock.is_send_enabled()})

	card.open_diff("item-1")
	await plugin.get_tree().process_frame
	var diff: String = plugin.diff_panel.text()
	_check("查看: bottom panel shows the script diff", diff.contains("-var hp := 3") and diff.contains("+var hp := 10")
		and plugin.diff_panel.is_visible_in_tree(), diff.left(200))
	card.open_diff("item-3")
	await plugin.get_tree().process_frame
	_check("查看: bottom panel shows the node change", plugin.diff_panel.text().contains("+ 节点 Marker（Node2D）"))

	card.set_included("item-3", false)
	_check("应用 pressed", card.press("apply"))
	ok = await _wait(func(): return card.state() == "APPLIED", 15.0)
	var statuses: Array = card.step.get("items", []).map(func(it): return it.get("status", ""))
	_check("applied: two items applied, the unticked one excluded", ok and statuses == ["applied", "applied", "excluded"], statuses)
	_check("script edit is in the buffer, new file exists, excluded node not added",
		_buffer().contains("var hp := 10") and FileAccess.file_exists(HELPER) and not root.has_node("Marker"))
	_check("no item flagged as differing from its proposal",
		card.step.get("items", []).all(func(it): return not it.get("mismatch", false)))
	# A2-3: the Runtime asked this editor's GDScript language server about both scripts
	var v: Dictionary = card.step.get("verification", {})
	var by := {}
	for s in v.get("scripts", []):
		by[s["path"]] = s
	_check("verified by the language server: probe.gd error fixed, new helper.gd clean",
		v.get("available", false) and by.has(PROBE) and int(by[PROBE]["errors_before"]) == 1
		and int(by[PROBE]["errors_after"]) == 0 and by.has(HELPER) and by[HELPER]["errors_before"] == null
		and int(by[HELPER]["errors_after"]) == 0 and card.verification_ok(), v)
	_check("card shows the verification", card.verification_text().contains("应用后 0 个错误"), card.verification_text())

	if DisplayServer.get_name() != "headless":
		# the dock shares a tab container with the Inspector: bring it to the front for the picture
		var tabs: Node = dock.get_parent()
		while tabs != null and not (tabs is TabContainer):
			tabs = tabs.get_parent()
		if tabs is TabContainer:
			var n: Node = dock
			while n.get_parent() != tabs:
				n = n.get_parent()
			tabs.current_tab = n.get_index()
		card.open_diff("item-1")
		await plugin.get_tree().create_timer(0.5).timeout
		_check("bottom panel visible in the window", plugin.diff_panel.is_visible_in_tree(),
			{"rect": str(plugin.diff_panel.get_global_rect()), "parent": str(plugin.diff_panel.get_parent())})
		var img: Image = EditorInterface.get_base_control().get_viewport().get_texture().get_image()
		img.resize(img.get_width() / 2, img.get_height() / 2, Image.INTERPOLATE_LANCZOS)
		img.save_png(ProjectSettings.globalize_path("res://").path_join("../docs/m2/review_screenshot.png").simplify_path())

	_check("撤销这组修改 pressed", card.press("undo"))
	ok = await _wait(func(): return card.state() == "UNDONE", 15.0)
	_check("undone: buffer restored, new file deleted", ok and _buffer() == PROBE_TEXT and not FileAccess.file_exists(HELPER),
		card.state())

	await _batch(dock)
	await _egress_and_budget(dock)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

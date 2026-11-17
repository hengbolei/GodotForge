@tool
extends RefCounted
## M5 step 4 in the real editor (scripts/m5_validation.ps1): execute mode -> the (Fake) model calls validate.run
## -> the execution authorization card (CP-EXEC) -> 本会话允许 -> the validation runs in a copy of this project
## -> the validation card shows the report (L1~L3 passed, "未做功能验证"). Then the developer's own 验证 on a
## project with an injected parse error: the card lists it with its real file and line, and a click opens the
## script there. The Runtime is real; the model is the Fake Provider, so nothing leaves the machine.

const DIR := "res://m5_validation"
const BROKEN := "res://m5_validation/broken.gd"
const BROKEN_TEXT := "extends Node\n\nfunc _ready() -> void:\n\tprint(\"x\"\n"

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
	print("GodotForge validation test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func run() -> Dictionary:
	var dock = plugin.dock
	var xc = dock.exec_card
	var vc = dock.validation_card
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected", ok)
	_check("validation card idle with a 验证 button", vc.state() == "idle" and vc.text().contains("验证"), vc.text())

	# ---- the model asks to run project code ------------------------------------------------------
	dock.set_mode("execute")
	dock.submit("检查一下玩家场景")
	ok = await _wait(func(): return xc.visible and xc.state() == "WAITING", 20.0)
	var t: String = xc.text()
	_check("authorization card: what runs, where, why; 本会话允许 / 拒绝, no 'always'", ok and t.contains("AI 想运行项目代码")
		and t.contains("L2 解析与加载") and t.contains("res://scenes/player.tscn") and t.contains("检查玩家场景能否启动")
		and t.contains("本会话允许") and t.contains("拒绝") and not t.contains("总是"), t.left(400))
	_check("nothing runs before the developer decides", vc.state() == "idle")
	_check("while waiting: cancel available, sending not", dock.is_waiting() and not dock.is_send_enabled())
	_check("本会话允许 pressed", xc.press_allow())
	ok = await _wait(func(): return xc.state() == "GRANTED", 10.0)
	_check("card collapses to the decision", ok and xc.text().contains("已允许本会话"), xc.text())
	ok = await _wait(func(): return vc.state() == "running", 30.0)
	_check("validation card shows progress while it runs", ok and vc.text().contains("验证中"), vc.text())
	ok = await _wait(func(): return vc.state() == "done", 120.0)
	t = vc.text()
	_check("report shown: passed, each level, and 未做功能验证 (no L4)", ok and t.contains("验证通过") and t.contains("L1 结构")
		and t.contains("L3 运行") and t.contains("未做功能验证") and not t.contains("L4 功能"), t.left(500))
	ok = await _wait(func(): return not dock.is_running() and not dock.is_waiting() and dock.is_send_enabled(), 20.0)
	_check("task ended; the model's summary says no functional validation", ok and dock.log_text().contains("未做功能验证"))

	# ---- the developer's own 验证, with an injected parse error ------------------------------------
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(BROKEN, FileAccess.WRITE)
	f.store_string(BROKEN_TEXT)
	f.close()
	_check("验证 pressed", vc.press_run())
	ok = await _wait(func(): return vc.state() == "running" and not vc.report_id.is_empty(), 10.0)
	_check("a developer run starts at once (the click is the authorization); 取消验证 offered",
		ok and vc.text().contains("取消验证") and xc.state() == "GRANTED", vc.text())
	ok = await _wait(func(): return vc.state() == "done", 120.0)
	t = vc.text()
	_check("parse error reported with its real file and line", ok and t.contains("验证失败")
		and t.contains("res://m5_validation/broken.gd:4"), t.left(600))
	var idx := -1
	for i in vc._issue_buttons.size():
		if (vc._issue_buttons[i] as Button).text.contains("broken.gd:4"):
			idx = i
	_check("clicking the problem opens the script at that line", vc.press_issue(idx))
	await plugin.get_tree().process_frame
	var se := EditorInterface.get_script_editor()
	var cur: Script = se.get_current_script() if se != null else null
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(BROKEN)
	_check("script editor shows broken.gd at line 4", cur != null and cur.resource_path == BROKEN and ce != null
		and ce.get_caret_line() == 3, [cur.resource_path if cur != null else null, ce.get_caret_line() if ce != null else null])

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}

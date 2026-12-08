@tool
extends EditorPlugin
## GodotForge editor plugin (M0 prototype, pure GDScript).
## Environment switches for automated M0 runs:
##   GODOTFORGE_M0_AUTOQUIT=1  quit the editor when the runtime sends m0.done
##   GODOTFORGE_M0_PROBE=1     run the editor API probe and write docs/m0/api_probe.json
##   GODOTFORGE_M0_PROBE_QUIT=1 quit after the probe
const UI := preload("res://addons/godotforge/ui.gd")

const IpcClient := preload("res://addons/godotforge/ipc_client.gd")
const ToolExecutor := preload("res://addons/godotforge/tool_executor.gd")
const AgentDock := preload("res://addons/godotforge/dock.gd")
const RuntimeLauncher := preload("res://addons/godotforge/runtime_launcher.gd")
const ErrorCapture := preload("res://addons/godotforge/error_capture.gd")
const ClassDbDescribe := preload("res://addons/godotforge/classdb_describe.gd")   # M8, protocol 2.14
const SettingsEditor := preload("res://addons/godotforge/settings_editor.gd")       # M8, FRONTEND.md 3.2
const DiffPanel := preload("res://addons/godotforge/diff_panel.gd")
const ProbeControl := preload("res://addons/godotforge/probe_control.gd")
const DebuggerBridge := preload("res://addons/godotforge/debugger_bridge.gd")
const GameTools := preload("res://addons/godotforge/game_tools.gd")
const RuntimePanel := preload("res://addons/godotforge/runtime_panel.gd")
const Touchpoints := preload("res://addons/godotforge/touchpoints.gd")
const CONTEXT_DEBOUNCE := 0.3
const PROVIDER_SETTING := "godotforge/provider/selected"
## The first-run wizard was finished once (per user, like the provider choice); ⚙ → 模型服务与 API Key reopens it.
const SETUP_DONE_SETTING := "godotforge/setup/done"
## The execute permission level picked in the Dock (M8), per developer like the provider choice.
const LEVEL_SETTING := "godotforge/execute/level"
const INDEX_DEBOUNCE := 1.0

var ipc
var executor
var dock
var diff_panel   # bottom panel "AI 修改"
var launcher
var errors
var _autoquit := false
var _next_ensure := 0.0
var _context_dirty := false
var _context_due := 0.0
var _errors_seen := 0
var session_id := ""          # current conversation; "" = the next question starts a new one
var providers: Array = []     # last provider.list result
var scanner = null            # GfIndexScanner from the Rust EditorHost; null if the extension did not load
var _index_full_due := false  # a full scan is owed to the Runtime (after each connect)
## M9 G9-2: each completed scan as sent - {kind, sent_ms, batches, stats} (the last 50; m9/index_tests.gd measures them)
var index_scans: Array = []
var _index_batches := 0
var _index_dirty_ms := -1       # when Godot first reported a change since the last incremental scan started
var _scan_dirty_ms := -1
var _index_dirty := false
var _index_due := 0.0
var index_files := 0
var _pending_text := ""       # question held back until the developer confirms egress
var _pending_task: Dictionary = {}  # the whole task held back with it: text, mode, origin, touchpoint (M7)
var _settings_editor = null  # settings_editor.gd: the Editor Settings section (M8)
var _session_mode := ""       # mode of the current task: in execute mode "waiting" happens inside the running task
var _probe_export = null      # probe_control.gd Exclude: GodotForge never goes into an export (M6, A-12)
var bridge = null             # debugger_bridge.gd: the channel to the probe in the running game (M6)
var game_runs: Array = []     # game.state params sent (or that would have been sent), for the Dock and tests
var runtime_panel = null      # runtime_panel.gd: bottom panel "运行时" (M6, G6-2)
var _shown_errors: Array = [] # what the Dock's error picker lists, newest first
var touch = null              # touchpoints.gd: GodotForge in the editor's right-click menus (M7)
var toasts: Array = []        # [message, severity] of every toast shown, for tests
var last_task: Dictionary = {} # params of the last task.start sent, for tests
var _toasted_cards: Array = [] # cards already announced with a toast (G7-3)


func _enter_tree() -> void:
	_register_language()
	executor = ToolExecutor.new(self)
	errors = ErrorCapture.new()
	OS.add_logger(errors)
	executor.errors = errors
	EditorInterface.get_selection().selection_changed.connect(_mark_context_dirty)
	EditorInterface.get_script_editor().editor_script_changed.connect(_mark_context_dirty)
	scene_changed.connect(_mark_context_dirty)
	# GODOTFORGE_TEST_NO_EXTENSION=1 takes the same path as a GDExtension that failed to load.
	if ClassDB.class_exists("GfIndexScanner") and OS.get_environment("GODOTFORGE_TEST_NO_EXTENSION") != "1":
		scanner = ClassDB.instantiate("GfIndexScanner")
		EditorInterface.get_resource_filesystem().filesystem_changed.connect(_mark_index_dirty)
	else:
		push_warning("GodotForge: EditorHost extension not loaded; project index disabled")
	RuntimeLauncher.ensure_settings()
	launcher = RuntimeLauncher.new()
	ipc = IpcClient.new()
	ipc.connected.connect(_on_connected)
	ipc.disconnected.connect(_on_disconnected)
	ipc.request_received.connect(_on_request)
	ipc.notification_received.connect(_on_notification)

	_probe_export = ProbeControl.Exclude.new()
	add_export_plugin(_probe_export)
	var fixed: Array = ProbeControl.ensure_export_exclusion()
	if not fixed.is_empty():
		print("GodotForge: export presets now exclude addons/godotforge/: ", fixed)
	bridge = DebuggerBridge.new(self)
	add_debugger_plugin(bridge)
	executor.game = GameTools.new(executor, bridge)
	bridge.run_changed.connect(_on_run_changed)
	dock = AgentDock.new()
	dock.send_requested.connect(_on_send)
	dock.cancel_requested.connect(_on_cancel)
	dock.provider_selected.connect(_on_provider_selected)
	dock.new_conversation_requested.connect(_on_new_conversation)
	dock.history_requested.connect(_on_history_requested)
	dock.conversation_open_requested.connect(_on_conversation_open)
	dock.egress_allowed.connect(_on_egress_allowed)
	dock.egress_declined.connect(_on_egress_declined)
	dock.egress_mode_changed.connect(_on_egress_mode)
	dock.egress_last_requested.connect(_on_egress_last)
	dock.setup_card.key_submitted.connect(_on_setup_key)
	dock.setup_card.key_delete_requested.connect(_on_setup_delete_key)
	dock.setup_card.local_submitted.connect(_on_setup_local)
	dock.setup_card.egress_chosen.connect(_on_egress_mode)
	dock.setup_card.finished.connect(_on_setup_finished)
	dock.autonomy.budget_changed.connect(_on_budget)
	dock.explain_error_requested.connect(_on_explain_error)
	dock.card.apply_requested.connect(func(step_id, exclude): _step_request("step.apply", step_id, {"exclude": exclude}))
	dock.card.reject_requested.connect(func(step_id): _step_request("step.reject", step_id, {}))
	dock.card.takeover_requested.connect(func(step_id): _step_request("step.takeover", step_id, {}))
	dock.card.undo_requested.connect(func(step_id): _step_request("step.undo", step_id, {}))
	dock.card.skip_requested.connect(func(step_id): _step_request("step.skip", step_id, {}))
	dock.question_card.answered.connect(_on_answer)
	dock.plan_card.confirm_requested.connect(func(plan_id): _plan_request("plan.confirm", plan_id, {}))
	dock.plan_card.revise_requested.connect(func(plan_id, feedback): _plan_request("plan.revise", plan_id, {"feedback": feedback}))
	dock.plan_card.reject_requested.connect(func(plan_id): _plan_request("plan.reject", plan_id, {}))
	dock.autonomy.level_changed.connect(_on_autonomy_changed)
	dock.card.diff_requested.connect(_show_diff)
	dock.card.open_requested.connect(func(path: String): _open_issue(path, 1))   # M9 G9-1: impact links
	dock.txn_card.approve_requested.connect(func(txn_id, sha): _txn_request("txn.approve", txn_id, {"candidate_sha256": sha}))
	dock.txn_card.discard_requested.connect(func(txn_id): _txn_request("txn.discard", txn_id, {}))
	dock.txn_card.restore_requested.connect(func(txn_id, action): _txn_request("txn.restore", txn_id, {"action": action}))
	dock.txn_card.diff_requested.connect(_show_diff)
	dock.exec_card.decided.connect(_on_exec_decided)
	dock.question_card.answered_batch.connect(_on_answer_batch)
	dock.level_changed.connect(func(l: String): EditorInterface.get_editor_settings().set_setting(LEVEL_SETTING, l))
	dock.exec_grant_revoke_requested.connect(_on_exec_grant_revoke)
	dock.mcp_access_changed.connect(_on_mcp_access)
	dock.mcp_copy_config_requested.connect(_on_mcp_copy_config)
	dock.mcp_group_open_requested.connect(_on_mcp_group_open)
	dock.skills_refresh_requested.connect(refresh_skills)
	dock.skills_folder_open_requested.connect(_on_skills_folder_open)
	var es := EditorInterface.get_editor_settings()
	if es.has_setting(LEVEL_SETTING) and not _test_run():
		dock.set_level(str(es.get_setting(LEVEL_SETTING)))
	dock.set_mode("execute")   # M8: 问答 / 建议 are set aside; the Dock runs execute mode
	dock.audit_requested.connect(_on_audit)
	dock.copy_session_id_requested.connect(_on_copy_session_id)
	dock.probe_install_requested.connect(func():
		var ok := ProbeControl.install(self)
		dock.set_probe_installed(ProbeControl.installed())
		dock.note(UI.t("运行时探针已安装：之后从编辑器运行的游戏可以被观察") if ok else UI.t("运行时探针没有安装"), "gray" if ok else "orange"))
	dock.probe_remove_requested.connect(func():
		ProbeControl.remove(self)
		dock.set_probe_installed(ProbeControl.installed())
		dock.note(UI.t("运行时探针已移除")))
	dock.set_probe_installed(ProbeControl.installed())
	dock.validation_card.run_requested.connect(_on_validation_run)
	dock.validation_card.cancel_requested.connect(_on_validation_cancel)
	dock.validation_card.issue_requested.connect(_open_issue)
	add_control_to_dock(DOCK_SLOT_RIGHT_UL, dock)
	# M8 (FRONTEND.md 3.2): the settings in Godot's Editor Settings, section Godotforge > 设置
	SettingsEditor.register()
	_settings_editor = SettingsEditor.new(dock)
	add_inspector_plugin(_settings_editor)
	dock.settings_in_editor = true
	dock.settings_requested.connect(open_settings)
	diff_panel = DiffPanel.new()
	add_control_to_bottom_panel(diff_panel, UI.t("AI 修改"))
	runtime_panel = RuntimePanel.new()
	add_control_to_bottom_panel(runtime_panel, UI.t("运行时"))
	executor.game.panel = runtime_panel
	runtime_panel.capture_requested.connect(_on_dev_capture)
	runtime_panel.revert_requested.connect(_on_dev_revert)
	runtime_panel.keep_requested.connect(_on_keep_temp)
	touch = Touchpoints.new(self)
	touch.register()
	touch.start_requested.connect(_on_touchpoint)
	touch.refused.connect(func(message): toast(UI.t("GodotForge：") + message, EditorToaster.SEVERITY_WARNING))

	scene_changed.connect(executor.bump)
	var ur := get_undo_redo()
	if ur.has_signal("version_changed"):
		ur.version_changed.connect(executor.bump)

	_autoquit = OS.get_environment("GODOTFORGE_M0_AUTOQUIT") == "1"
	if OS.get_environment("GODOTFORGE_M0_PROBE") == "1":
		_run_probe.call_deferred()
	if OS.get_environment("GODOTFORGE_M0_BEHAVIOR") == "1":
		_run_behavior.call_deferred()
	if OS.get_environment("GODOTFORGE_TEST_DOCK") == "1":
		_run_dock_tests.call_deferred()
	if OS.get_environment("GODOTFORGE_TEST_EDIT") == "1":
		_run_edit_tests.call_deferred()
	if OS.get_environment("GODOTFORGE_TEST_REVIEW") == "1":
		_run_review_tests.call_deferred()
	if not OS.get_environment("GODOTFORGE_TEST_S01").is_empty():
		_run_s01_live.call_deferred()
	if not OS.get_environment("GODOTFORGE_TEST_S02").is_empty():
		_run_s02_live.call_deferred()
	if not OS.get_environment("GODOTFORGE_TEST_RESTART_PHASE").is_empty():
		_run_suite.call_deferred("res://addons/godotforge/m3/restart_tests.gd",
			"m3/restart_report_phase" + OS.get_environment("GODOTFORGE_TEST_RESTART_PHASE"))
	if not OS.get_environment("GODOTFORGE_TEST_S03").is_empty():
		_run_suite.call_deferred("res://addons/godotforge/m3/s03_live_test.gd", "m3/s03_report")
	if OS.get_environment("GODOTFORGE_TEST_EXECUTE") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m3/execute_tests.gd", "m3/execute_report")
	if not OS.get_environment("GODOTFORGE_TEST_S06").is_empty():
		_run_suite.call_deferred("res://addons/godotforge/m5/s06_live_test.gd", "m5/s06_report")
	if not OS.get_environment("GODOTFORGE_TEST_M6_FEEL").is_empty():
		_run_suite.call_deferred("res://addons/godotforge/m6/feel_test.gd", "m6/feel_report_" + OS.get_environment("GODOTFORGE_TEST_M6_FEEL"))
	if OS.get_environment("GODOTFORGE_TEST_M6") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m6/runtime_tests.gd",
			"m6/runtime_report_capture" if OS.get_environment("GODOTFORGE_TEST_M6_CAPTURE") == "1" else "m6/runtime_report")
	if not OS.get_environment("GODOTFORGE_TEST_M7_LIVE").is_empty():
		_run_suite.call_deferred("res://addons/godotforge/m7/touch_live_test.gd", "m7/live_report_" + OS.get_environment("GODOTFORGE_TEST_M7_LIVE"))
	if OS.get_environment("GODOTFORGE_TEST_M7") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m7/touchpoint_tests.gd", "m7/touchpoint_report")
	if OS.get_environment("GODOTFORGE_TEST_M8_LEVELS") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m8/levels_tests.gd", "m8/levels_report")
	if OS.get_environment("GODOTFORGE_TEST_M8_UI") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m8/ui_tests.gd", "m8/ui_report")
	if OS.get_environment("GODOTFORGE_TEST_M8_SETUP") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m8/setup_tests.gd", "m8/setup_report")
	if OS.get_environment("GODOTFORGE_TEST_M9_MCP") == "1":
		var m9_report := OS.get_environment("GODOTFORGE_M9_REPORT")   # P9-2: the dsh check has its own report
		if m9_report == "":
			m9_report = "m9/mcp_live_report" if OS.get_environment("GODOTFORGE_M9_CLIENT") != "" else "m9/mcp_report"
		_run_suite.call_deferred("res://addons/godotforge/m9/mcp_tests.gd", m9_report)
	if OS.get_environment("GODOTFORGE_TEST_M9_INDEX") == "1":   # in a generated project (scripts/m9_index.ps1)
		_run_suite.call_deferred("res://addons/godotforge/m9/index_tests.gd", "index_editor_suite")
	if not OS.get_environment("GODOTFORGE_README_SHOTS").is_empty():   # M10: scripts/readme_shots.ps1
		_run_suite.call_deferred("res://addons/godotforge/m10/readme_shots.gd", "readme_shots_" + OS.get_environment("GODOTFORGE_README_SHOTS"))
	if OS.get_environment("GODOTFORGE_TEST_VALIDATION") == "1":
		_run_suite.call_deferred("res://addons/godotforge/m5/validation_tests.gd", "m5/validation_report")
	set_process(true)


## GodotForge's editor shortcuts (M7, G7-3): explain / change what is selected.
func _shortcut_input(event: InputEvent) -> void:
	if touch != null and touch.handle_shortcut(event):
		get_viewport().set_input_as_handled()


## The plugin is being disabled: the probe autoload goes with it (ADR-0006). (Not on _exit_tree: closing the editor
## must not take the developer's choice away.)
func _disable_plugin() -> void:
	ProbeControl.remove(self)


## M10: the interface language (auto follows the editor's language). Read once per load: a change applies when the
## plugin is loaded again (the Dock is rebuilt then).
func _register_language() -> void:
	var es := EditorInterface.get_editor_settings()
	if not es.has_setting(UI.LANGUAGE_SETTING):
		es.set_setting(UI.LANGUAGE_SETTING, "auto")
	es.set_initial_value(UI.LANGUAGE_SETTING, "auto", false)
	es.add_property_info({"name": UI.LANGUAGE_SETTING, "type": TYPE_STRING, "hint": PROPERTY_HINT_ENUM,
		"hint_string": "auto,zh,en"})
	UI.set_language(UI.resolve_language())


func _exit_tree() -> void:
	set_process(false)
	if _settings_editor != null:
		remove_inspector_plugin(_settings_editor)
		_settings_editor = null
		if dock != null:
			dock.take_back_settings_page()
		SettingsEditor.unregister()   # disabling the plugin leaves nothing of ours in the Editor Settings dialog
	if touch != null:
		touch.unregister()
		touch = null
	if _probe_export != null:
		remove_export_plugin(_probe_export)
		_probe_export = null
	if bridge != null:
		remove_debugger_plugin(bridge)
		bridge = null
	if ipc != null:
		# Graceful: a Runtime we started shuts itself down (and removes its discovery file).
		# If the editor is killed instead, the Runtime's parent-pid watchdog takes over.
		if ipc.is_open():
			ipc.notify("session.bye", {"reason": "plugin_exit"})
			ipc.flush()
		ipc.close()
		if launcher != null:
			launcher.forget()
	if scanner != null:
		scanner.cancel()
		if EditorInterface.get_resource_filesystem().filesystem_changed.is_connected(_mark_index_dirty):
			EditorInterface.get_resource_filesystem().filesystem_changed.disconnect(_mark_index_dirty)
		scanner = null
	if errors != null:
		OS.remove_logger(errors)
		errors = null
	if EditorInterface.get_selection().selection_changed.is_connected(_mark_context_dirty):
		EditorInterface.get_selection().selection_changed.disconnect(_mark_context_dirty)
	if EditorInterface.get_script_editor().editor_script_changed.is_connected(_mark_context_dirty):
		EditorInterface.get_script_editor().editor_script_changed.disconnect(_mark_context_dirty)
	if scene_changed.is_connected(_mark_context_dirty):
		scene_changed.disconnect(_mark_context_dirty)
	if executor != null:
		if scene_changed.is_connected(executor.bump):
			scene_changed.disconnect(executor.bump)
		var ur := get_undo_redo()
		if ur.has_signal("version_changed") and ur.version_changed.is_connected(executor.bump):
			ur.version_changed.disconnect(executor.bump)
	if dock != null:
		remove_control_from_docks(dock)
		dock.queue_free()
	if diff_panel != null:
		remove_control_from_bottom_panel(diff_panel)
		diff_panel.queue_free()
	if runtime_panel != null:
		remove_control_from_bottom_panel(runtime_panel)
		runtime_panel.queue_free()
		runtime_panel = null
		diff_panel = null
	ipc = null
	executor = null
	dock = null
	launcher = null


func _process(_delta: float) -> void:
	if ipc == null:
		return
	if not ipc.is_open() and not ipc.external:
		var now := Time.get_ticks_msec() / 1000.0
		if now >= _next_ensure:
			_next_ensure = now + 0.5
			var st: String = launcher.ensure(ipc)
			match st:
				"launched", "starting":
					dock.set_status(UI.t("Runtime: 启动中…"))
				"missing", "failed":
					dock.set_status(UI.t("Runtime: 离线（%s）") % launcher.last_error)
	ipc.poll()
	_drain_requests()
	_push_context_if_due()
	_index_step()


func _mark_index_dirty() -> void:
	if not _index_dirty:
		_index_dirty_ms = Time.get_ticks_msec()
	_index_dirty = true
	_index_due = Time.get_ticks_msec() / 1000.0 + INDEX_DEBOUNCE


## IndexScanner (G1-5): a full scan after every connect, incremental scans after file-system changes
## (debounced). Results are forwarded one batch per frame.
func _index_step() -> void:
	if scanner == null:
		return
	var batch: String = scanner.poll_batch()
	if not batch.is_empty():
		if ipc.is_open():
			ipc.notify_raw("index.update", batch)
		else:
			_index_full_due = true  # the Runtime missed it: resend everything on the next connect
		_index_batches += 1
		if batch.contains("\"final\":true"):
			index_files = scanner.file_count()
			_show_status()
			var head = JSON.parse_string(batch)
			if head is Dictionary:
				index_scans.append({"kind": str(head.get("kind", "")), "sent_ms": Time.get_ticks_msec(),
					"batches": _index_batches, "stats": head.get("stats", {}), "dirty_ms": _scan_dirty_ms})
				if index_scans.size() > 50:
					index_scans.pop_front()
			_index_batches = 0
	if scanner.is_running() or not ipc.is_open():
		return
	if _index_full_due:
		if scanner.start("res://", true):
			_index_full_due = false
			_index_dirty = false
			_scan_dirty_ms = -1
	elif _index_dirty and Time.get_ticks_msec() / 1000.0 >= _index_due:
		if scanner.start("res://", false):
			_index_dirty = false
			_scan_dirty_ms = _index_dirty_ms


var _runtime_version := ""


func _show_status() -> void:
	var s := UI.t("Runtime: 已连接 (%s)") % _runtime_version
	if scanner == null:
		s += UI.t(" · 工程索引不可用")
	elif index_files > 0:
		s += UI.t(" · 索引 %d 个文件") % index_files
	dock.set_status(s)


func _mark_context_dirty(_a = null) -> void:
	if not _context_dirty:
		_context_dirty = true
		_context_due = Time.get_ticks_msec() / 1000.0 + CONTEXT_DEBOUNCE


## Debounced context.update: selection / script / scene changes and new errors (ROADMAP G1-3).
func _push_context_if_due() -> void:
	if errors != null and errors.version() != _errors_seen:
		_errors_seen = errors.version()
		_shown_errors = errors.recent(20)
		_shown_errors.reverse()  # newest first
		dock.set_errors(_shown_errors)
		_mark_context_dirty()
	if _context_dirty and ipc.is_open() and Time.get_ticks_msec() / 1000.0 >= _context_due:
		_context_dirty = false
		ipc.notify("context.update", executor.context())


var _test_connects := 0


func _on_connected(info: Dictionary) -> void:
	launcher.on_connected()
	# Test hook (scripts/m1_lifecycle.ps1): quit after the N-th successful connection.
	var quit_after := OS.get_environment("GODOTFORGE_TEST_QUIT_AFTER_CONNECTS")
	if not quit_after.is_empty():
		_test_connects += 1
		print("GodotForge test: connected #%d" % _test_connects)
		if _test_connects >= int(quit_after):
			get_tree().quit(0)
	_runtime_version = str(info.get("runtime_version", "?"))
	if ipc.has_feature("locale"):   # M10, 2.18: the Runtime's text and the model's replies in the developer's language
		ipc.request("session.set_locale", {"locale": UI.language()})
	_show_status()
	dock.set_connected(true)
	dock.set_setup_available(ipc.has_feature("setup"))
	dock.set_level_supported(ipc.has_feature("levels"))
	dock.set_history_supported(ipc.has_feature("conversations"))
	dock.set_mcp_supported(ipc.has_feature("mcp"))
	dock.set_skills_supported(ipc.has_feature("skills"))
	refresh_skills()
	_index_full_due = true
	if not OS.get_environment("GODOTFORGE_TEST_QUIT_AFTER_CONNECTS").is_empty():
		print("GodotForge test: dock online send_enabled=%s" % dock.is_send_enabled())
	ipc.notify("context.update", executor.context())
	refresh_providers(true)
	# M8 (FRONTEND.md 3.2): nothing opens by itself; with no usable model service an empty chat offers 打开设置
	ipc.request("policy.get", {}, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.set_egress_policy(str(msg["result"]["egress"]["mode"]))
			if msg["result"].has("autonomy"):
				dock.autonomy.set_policy(msg["result"]["autonomy"])
			if msg["result"].has("budget"):
				dock.autonomy.set_budget(msg["result"]["budget"])
			dock.set_exec_project_granted(bool(msg["result"].get("exec_project_granted", false)))
			if msg["result"].has("mcp"):
				dock.set_mcp(msg["result"]["mcp"])
	)


func _on_disconnected() -> void:
	dock.set_status(UI.t("Runtime: 已断开，重试中…"))
	dock.set_connected(false)
	if not OS.get_environment("GODOTFORGE_TEST_QUIT_AFTER_CONNECTS").is_empty():
		print("GodotForge test: dock offline send_enabled=%s" % dock.is_send_enabled())


## provider.list -> dock. On (re)connect, re-apply the developer's saved choice if it is available.
func refresh_providers(apply_saved := false) -> void:
	ipc.request("provider.list", {}, func(msg: Dictionary) -> void:
		if not msg.has("result"):
			return
		providers = msg["result"].get("providers", [])
		var selected = msg["result"].get("selected")
		dock.set_providers(providers, selected)
		var saved := str(EditorInterface.get_editor_settings().get_setting(PROVIDER_SETTING)) \
			if EditorInterface.get_editor_settings().has_setting(PROVIDER_SETTING) else ""
		if apply_saved and not saved.is_empty() and not _test_run() and saved != str(selected):
			for p in providers:
				if str(p.get("id", "")) == saved and p.get("available", false):
					_on_provider_selected(saved)
	)


func _on_provider_selected(provider_id: String) -> void:
	ipc.request("provider.select", {"provider_id": provider_id,
		"origin": {"kind": "ui", "widget": "dock", "action": "select_provider"}}, func(msg: Dictionary) -> void:
		if msg.has("result"):
			EditorInterface.get_editor_settings().set_setting(PROVIDER_SETTING, provider_id)
			for p in providers:
				if str(p.get("id", "")) == provider_id:
					var where := UI.t("内容会发送到该服务") if p.get("egress", false) else UI.t("在本机运行")
					dock.note(UI.t("已切换到 %s · %s（%s）") % [str(p.get("label", "")), str(p.get("model", "")), where])
		else:
			dock.note(UI.t("切换模型失败：%s") % str(msg.get("error", {}).get("message", "")), "orange")
		refresh_providers()
	)


## Requests from the Runtime (tool.invoke, edit.apply, edit.undo) are queued and handled on the main
## thread from _process: at most FRAME_BUDGET_US of work per frame, at least one request (G2-1). A
## request that has to wait (opening a script in the script editor) keeps the queue busy until done.
## Over MAX_QUEUE waiting requests, new ones are refused with EDITOR_BUSY (back-pressure).
##
## Idempotency (A2-1): the Runtime resends a request with the SAME id after a reconnect. If this
## editor already handled it (only the reply was lost), the earlier outcome is returned instead of
## executing a second time. Keys: tool.invoke request_id, edit.apply / edit.undo group_id.
const FRAME_BUDGET_US := 4000
const MAX_QUEUE := 64
const RECENT_REQUESTS := 64
var _queue: Array = []
var _busy := false
var _recent: Dictionary = {}          # key -> {"args": canonical JSON, "reply": executor result}
var _recent_order: Array[String] = []


func _on_request(id: String, method: String, params: Dictionary) -> void:
	if not method in ["tool.invoke", "edit.apply", "edit.undo", "fs.status", "fs.refresh", "fs.unsaved", "candidate.scene",
			"classdb.describe"]:
		ipc.respond_error(id, "UNSUPPORTED_OPERATION", "unknown method: %s" % method)
		return
	if _queue.size() >= MAX_QUEUE:
		ipc.respond_error(id, "EDITOR_BUSY", "editor is busy (%d requests waiting)" % _queue.size(), true)
		return
	_queue.append({"id": id, "method": method, "params": params})


func _drain_requests() -> void:
	if _busy:
		return
	var t0 := Time.get_ticks_usec()
	while not _queue.is_empty():
		var req: Dictionary = _queue.pop_front()
		_busy = true
		await _handle_request(req["id"], req["method"], req["params"])
		_busy = false
		if Time.get_ticks_usec() - t0 >= FRAME_BUDGET_US:
			break


func _handle_request(id: String, method: String, params: Dictionary) -> void:
	if method == "classdb.describe":   # M8 (2.14): read-only, a class the Runtime's API reference does not know
		_reply(id, ClassDbDescribe.describe(params))
		return
	# M4 batch transactions: queries and idempotent actions, answered without the de-duplication cache
	if method in ["fs.status", "fs.refresh", "fs.unsaved", "candidate.scene"]:
		var t := Time.get_ticks_usec()
		var res: Dictionary
		match method:
			"fs.status":
				res = executor.fs_status(params)
			"fs.refresh":
				res = executor.fs_refresh(params)
			"fs.unsaved":
				res = executor.fs_unsaved(params)
			_:
				res = executor.candidate_scene(params)
				if res.get("ok", false):
					res["result"]["exec_us"] = Time.get_ticks_usec() - t
		_reply(id, res)
		return
	var key: String
	var args_key: String
	match method:
		"tool.invoke":
			key = "t:" + str(params.get("request_id", ""))
			args_key = JSON.stringify(params.get("arguments", {}), "", true)
		"edit.apply":
			key = "a:" + str(params.get("group_id", ""))
			args_key = JSON.stringify(params.get("operations", []), "", true)
		_:
			key = "u:" + str(params.get("group_id", ""))
			args_key = JSON.stringify(params.get("undo", {}), "", true)
	if _recent.has(key):
		if _recent[key]["args"] != args_key:
			ipc.respond_error(id, "INVALID_ARGUMENT", "%s was already used with different arguments" % key)
		else:
			_reply(id, _recent[key]["reply"])
		return
	var t0 := Time.get_ticks_usec()
	var r: Dictionary
	match method:
		"tool.invoke":
			r = await executor.invoke(params)
		"edit.apply":
			r = await executor.apply_group(params)
		_:
			r = executor.undo_group(params)
	if r.get("ok", false) and method != "edit.undo":
		r["result"]["exec_us"] = Time.get_ticks_usec() - t0
	_recent[key] = {"args": args_key, "reply": r}
	_recent_order.append(key)
	if _recent_order.size() > RECENT_REQUESTS:
		_recent.erase(_recent_order.pop_front())
	_reply(id, r)


func _reply(id: String, r: Dictionary) -> void:
	if r.get("ok", false):
		ipc.respond(id, r["result"])
	else:
		ipc.respond_error(id, str(r.get("gf_code", "ENGINE_ERROR")), str(r.get("message", "")), false, r.get("details"))

func _on_notification(method: String, params: Dictionary) -> void:
	match method:
		"task.event":
			if params.has("session_id") and params.has("sequence"):
				var seq := int(params["sequence"])
				if params["session_id"] == ipc.resume_session_id and seq <= ipc.resume_sequence:
					return  # already shown (replayed after a reconnect)
				if params["session_id"] != ipc.resume_session_id:
					ipc.resume_session_id = params["session_id"]
				ipc.resume_sequence = seq
			_show_event(params)
		"step.proposed":
			var src := str(params.get("source", ""))
			if src.begins_with("mcp:") and str(params.get("session_id", "")) != session_id:
				# M9: an MCP client's change group, while another conversation is shown: a notice, not a switch
				_mcp_groups[str(params["session_id"])] = params
				dock.show_mcp_notice(src.trim_prefix("mcp:"), str(params["session_id"]), params.get("items", []).size())
				_card_waiting("step:" + str(params.get("step_id", "")), UI.t("审查 %s（MCP）提交的修改") % src.trim_prefix("mcp:"))
				refresh_mcp()
				return
			if params.has("plan_id"):
				_adopt_waiting_session(params)
			if dock.card.show_step(params):
				if str(params.get("policy", {}).get("level", "")) == "auto":
					dock.note(UI.t("按自主度设置自动应用 %d 处修改（计划内）") % params.get("items", []).size())
				else:
					dock.note(UI.t("提出了 %d 处修改，请在下方审查；点“查看”看完整的 diff") % params.get("items", []).size())
					_card_waiting("step:" + str(params.get("step_id", "")), UI.t("审查 %d 处修改") % params.get("items", []).size())
		"step.state":
			dock.card.update_step(params)
			var decided := str(params.get("session_id", ""))
			if _mcp_groups.has(decided) and str(_mcp_groups[decided].get("step_id", "")) == str(params.get("step_id", "")):
				_mcp_groups.erase(decided)
				dock.hide_mcp_notice()
		"txn.proposed":
			if params.has("plan_id"):
				_adopt_waiting_session(params)
			if dock.txn_card.show_txn(params):
				dock.note(UI.t("提出了 %d 个文件的批量修改，请在下方查看并批准") % params.get("files", []).size())
				_card_waiting("txn:" + str(params.get("txn_id", "")), UI.t("批准 %d 个文件的批量修改") % params.get("files", []).size())
		"txn.state":
			dock.txn_card.update_txn(params)
			if str(params.get("state", "")) == "RECOVERY_REQUIRED":
				dock.note(UI.t("有一次批量修改需要你决定如何恢复（见下方）"), "orange")
		"ask.question":
			_adopt_waiting_session(params)
			if dock.question_card.state() != "WAITING" or dock.question_card.question_id() != str(params.get("question_id", "")):
				dock.note(UI.t("有一个问题需要你回答（见下方）"))
				_card_waiting("question:" + str(params.get("question_id", "")), UI.t("回答一个问题"))
			dock.question_card.show_question(params)
		"ask.state":
			if str(params.get("question_id", "")) == dock.question_card.question_id():
				dock.question_card.set_state(str(params.get("state", "")))
		"plan.proposed":
			if params.get("auto_confirmed", false):
				# the auto level (M8): nobody is asked; the plan is shown as the progress of the work
				dock.plan_card.show_plan(params)
				dock.plan_card.update_plan({"plan_id": str(params.get("plan_id", "")), "state": "CONFIRMED"})
				dock.note(UI.t("计划（自动档，已自动确认）：%s") % str(params.get("summary", "")))
				return
			_adopt_waiting_session(params)
			if dock.plan_card.state() != "PROPOSED" or dock.plan_card.plan_id() != str(params.get("plan_id", "")):
				dock.note(UI.t("计划已提出，请在下方确认、要求调整或拒绝"))
				_card_waiting("plan:" + str(params.get("plan_id", "")), UI.t("确认计划"))
			dock.plan_card.show_plan(params)
		"plan.state":
			dock.plan_card.update_plan(params)
		"exec.request":
			_adopt_waiting_session(params)
			if dock.exec_card.state() != "WAITING" or dock.exec_card.request_id() != str(params.get("request_id", "")):
				dock.note(UI.t("AI 想运行项目代码来验证修改，请在下方允许或拒绝"))
				_card_waiting("exec:" + str(params.get("request_id", "")), UI.t("允许或拒绝运行项目代码"))
			dock.exec_card.show_request(params)
		"validation.state":
			dock.validation_card.update(params)
			if str(params.get("state", "")) == "done":
				var rep: Dictionary = params.get("report", {})
				dock.note(str(rep.get("summary", UI.t("验证结束"))), "gray" if str(rep.get("overall_status", "")) == "passed" else "orange")
		"m0.done":
			dock.append(UI.t("M0 演示结束：%s") % (UI.t("通过") if params.get("ok", false) else UI.t("失败")))
			if _autoquit:
				get_tree().quit(0 if params.get("ok", false) else 1)


## An execute-mode card: the session is running and waits for the developer. After an editor restart the Dock
## does not know the session yet - the card (re-sent by the Runtime) tells it, so cancel and follow-ups work.
func _adopt_waiting_session(params: Dictionary) -> void:
	_session_mode = "execute"
	var sid := str(params.get("session_id", ""))
	if session_id.is_empty() and not sid.is_empty():
		session_id = sid
	if sid == session_id and not dock.is_running():
		dock.set_waiting(true)


func _show_event(params: Dictionary) -> void:
	var t := str(params.get("type", ""))
	var msg := str(params.get("message", ""))
	var mine: bool = session_id.is_empty() or str(params.get("session_id", "")) == session_id
	match t:
		"text_delta":
			dock.append_delta(str(params.get("text", "")))
		"text_done":
			dock.end_answer()
		"tool_started":
			pass  # tool_finished carries the outcome
		"tool_finished":
			dock.tool_line(_tool_verb(msg), msg)
		"step_state":
			dock.note(msg, "orange")   # e.g. the developer changed a file between steps (S-04)
		"budget":
			dock.note(msg)
			var cost: Dictionary = params.get("cost", {})
			if cost.has("today") and dock.autonomy.budget.has("today"):   # keep "today's spending" current
				var b: Dictionary = dock.autonomy.budget.duplicate(true)
				b["today"]["spent"] = cost["today"]
				b["today"]["tokens"] = int(b["today"].get("tokens", 0)) + int(cost.get("tokens_in", 0)) + int(cost.get("tokens_out", 0))
				dock.autonomy.set_budget(b)
		"error":
			dock.note(msg, "orange")
		"session_state":
			if msg == "running":
				if mine:
					dock.set_waiting(false)
					dock.set_running(true)
			elif msg in ["completed", "failed", "cancelled", "waiting"]:
				if msg == "cancelled":
					dock.note(UI.t("已取消"), "orange")
				elif msg == "failed":
					dock.note(UI.t("未完成"), "orange")
				elif msg == "waiting":
					pass   # the card above says what it waits for
				if msg != "waiting" and dock.exec_card.state() in ["WAITING", "SENDING"] \
						and dock.exec_card.session_id() == str(params.get("session_id", "")):
					dock.exec_card.set_state("CANCELLED")   # the session ended while the card was open
				if mine:
					dock.set_running(false)
					# execute mode waits INSIDE the running task: cancel stays, sending waits for the end
					dock.set_waiting(msg == "waiting" and _session_mode == "execute")
		_:
			dock.note("[%s] %s" % [t, msg])


func _on_send(text: String) -> void:
	if not ipc.is_open():
		dock.note(UI.t("Runtime 未连接"), "orange")
		return
	_start_task(text, dock.mode(), {"kind": "ui", "widget": "dock", "action": "send"})


## Every task starts here - from the Dock or from a touchpoint (M7): the same task.start into the Dock's current
## conversation, so the same policy, review and Undo apply.
func _start_task(text: String, mode: String, origin: Dictionary, touchpoint: Dictionary = {}) -> void:
	var params := {"text": text, "mode": mode, "origin": origin, "context": executor.context()}
	if mode == "execute" and ipc.has_feature("levels"):
		params["level"] = dock.level()   # M8: the permission level picked in the Dock
	if not touchpoint.is_empty():
		params["touchpoint"] = touchpoint
	if not session_id.is_empty():
		params["session_id"] = session_id  # follow-up in the same conversation
	last_task = params
	_session_mode = mode
	dock.set_running(true)
	ipc.request("task.start", params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			session_id = str(msg["result"].get("session_id", ""))
			return
		dock.set_running(false)
		var err: Dictionary = msg.get("error", {})
		var code := str(err.get("data", {}).get("gf_code", ""))
		if code == "POLICY_REQUIRES_APPROVAL":
			_pending_text = text
			_pending_task = {"text": text, "mode": mode, "origin": origin, "touchpoint": touchpoint}
			dock.show_egress_confirm(_provider_label(dock.selected_provider()))
			_card_waiting("egress:" + dock.selected_provider(), UI.t("确认向 %s 发送内容") % _provider_label(dock.selected_provider()))
		elif code == "SESSION_BUSY":
			dock.note(UI.t("GodotForge 正在忙：%s") % str(err.get("message", "")), "orange")
			toast(UI.t("GodotForge 正在忙：%s") % str(err.get("message", "")), EditorToaster.SEVERITY_WARNING)
		else:
			dock.note(UI.t("无法开始：%s") % str(err.get("message", "")), "orange")
			if not touchpoint.is_empty():
				toast(UI.t("GodotForge 无法开始：%s") % str(err.get("message", "")), EditorToaster.SEVERITY_WARNING)
	)


## A touchpoint was picked (M7, PROTOCOL 5.9). The mode follows the action: explain is a question; fix and change
## are proposals for review (execute when the Dock is already in execute mode). The task goes into the Dock's
## conversation; the developer does not have to open the Dock - a toast says where the answer is.
func _on_touchpoint(tp: Dictionary, text: String) -> void:
	if not ipc.is_open():
		toast(UI.t("GodotForge：Runtime 未连接"), EditorToaster.SEVERITY_WARNING)
		return
	if not ipc.has_feature("touchpoints"):
		# M8 (PROTOCOL 9): an older Runtime would refuse the touchpoint field - say so instead of failing
		toast(UI.t("GodotForge：连接的 Runtime 版本较旧，不支持从这里发起任务；请在 GodotForge 面板中提问，或更新 Runtime"),
			EditorToaster.SEVERITY_WARNING)
		return
	if dock.is_running() or dock.is_waiting():
		toast(UI.t("GodotForge 正在处理上一项任务：完成或取消后再试"), EditorToaster.SEVERITY_WARNING)
		return
	var action := str(tp.get("action"))
	var mode := "ask" if action == "explain" else ("execute" if dock.mode() == "execute" else "suggest")
	var where: String = Touchpoints.WHERE.get(str(tp.get("kind")), UI.t("编辑器"))
	dock.user_line(text, where)
	_start_task(text, mode, {"kind": "ui", "widget": "touchpoint", "action": "%s.%s" % [tp.get("kind"), action]}, tp)
	toast(UI.t("GodotForge 正在处理：%s（结果在 GodotForge 面板中）") % text.left(60))


## An applied change group wrote these lines of an open script (M7, G7-2): colour them until the text changes.
func ai_wrote_lines(path: String, from_line: int, to_line: int) -> void:
	if touch != null and to_line >= from_line:
		touch.mark_lines(executor.editing._open_code_edit(path), from_line, to_line)


## A card now waits for the developer (G7-3). When the GodotForge panel is not on screen - another dock tab is in
## front, or a touchpoint started the task - a toast says what is waiting; once per card (a card re-sent after a
## reconnect does not toast again).
func _card_waiting(key: String, what: String) -> void:
	if key in _toasted_cards:
		return
	_toasted_cards.append(key)
	if _toasted_cards.size() > 50:
		_toasted_cards.pop_front()
	if dock.is_visible_in_tree():
		return
	toast(UI.t("GodotForge 需要你：%s（在 GodotForge 面板中）") % what)


## A non-blocking notification (EditorToaster). Recorded for tests.
func toast(message: String, severity := EditorToaster.SEVERITY_INFO) -> void:
	toasts.append([message, severity])
	EditorInterface.get_editor_toaster().push_toast(message, severity)


func _provider_label(provider_id: String) -> String:
	for p in providers:
		if str(p.get("id", "")) == provider_id:
			return UI.t("%s（%s）") % [str(p.get("label", provider_id)), str(p.get("model", ""))]
	return provider_id


## CP-EGRESS confirmed in the Dock: remember it for this project, then send the held question.
func _on_egress_allowed() -> void:
	var provider_id: String = dock.selected_provider()
	ipc.request("egress.grant", {"provider_id": provider_id,
		"origin": {"kind": "ui", "widget": "dock", "action": "allow_egress"}}, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.note(UI.t("已允许本项目向 %s 发送内容") % _provider_label(provider_id))
			refresh_providers()
			var text := _pending_text
			var task := _pending_task
			_pending_text = ""
			_pending_task = {}
			# the held task goes out as it was (M7: a touchpoint keeps its target, mode and origin)
			if not task.is_empty():
				_start_task(task["text"], task["mode"], task["origin"], task["touchpoint"])
			elif not text.is_empty():
				_on_send(text)
		else:
			dock.note(UI.t("未能允许外发：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


# ---- first-run wizard (M8, P8-2) -----------------------------------------------------------------
func setup_done() -> bool:
	var es := EditorInterface.get_editor_settings()
	return es.has_setting(SETUP_DONE_SETTING) and bool(es.get_setting(SETUP_DONE_SETTING))


func _setup_origin(action: String) -> Dictionary:
	return {"kind": "ui", "widget": "setup", "action": action}


## The key goes to the Runtime once, which saves it in the OS credential store; nothing here keeps it.
func _on_setup_key(provider_id: String, api_key: String) -> void:
	ipc.request("provider.set_key", {"provider_id": provider_id, "api_key": api_key,
		"origin": _setup_origin("save_key")}, _on_setup_reply.bind(UI.t("已保存")))


func _on_setup_delete_key(provider_id: String) -> void:
	ipc.request("provider.delete_key", {"provider_id": provider_id, "origin": _setup_origin("delete_key")},
		_on_setup_reply.bind(UI.t("已删除保存的密钥")))


func _on_setup_local(base_url: String, model: String) -> void:
	ipc.request("provider.configure_local", {"base_url": base_url, "model": model,
		"origin": _setup_origin("save_local")}, _on_setup_reply.bind(UI.t("已保存本地模型地址")))


func _on_setup_reply(msg: Dictionary, done_text: String) -> void:
	if msg.has("result"):
		var r: Dictionary = msg["result"]
		var src = r.get("credential_source")
		var text := done_text
		if src != null and str(src) == "env":
			text += UI.t("；注意：环境变量里也有密钥，使用的是环境变量里的那个")
		text += UI.t("。") + (UI.t("可以使用了。") if r.get("available", false) else UI.t("暂不可用：%s") % str(r.get("unavailable_reason", "")))
		dock.setup_card.show_result(r.get("available", false) or r.get("deleted", false), text)
	else:
		dock.setup_card.show_result(false, UI.t("没有保存：%s") % str(msg.get("error", {}).get("message", "")))
	refresh_providers()


func _on_setup_finished(provider_id: String) -> void:
	_on_provider_selected(provider_id)
	EditorInterface.get_editor_settings().set_setting(SETUP_DONE_SETTING, true)
	dock.show_setup(false)
	dock.note(UI.t("设置完成。之后可以点 ⚙（编辑器设置 › Godotforge › 设置）中的“模型服务与 API Key”修改。"))


func _on_egress_declined() -> void:
	_pending_text = ""
	_pending_task = {}
	dock.note(UI.t("未发送。可以切换到本地模型后再问。"), "orange")


func _on_egress_mode(mode: String) -> void:
	ipc.request("policy.update", {"egress": {"mode": mode},
		"origin": {"kind": "ui", "widget": "dock", "action": "set_egress"}}, func(msg: Dictionary) -> void:
		if msg.has("result"):
			var m := str(msg["result"]["egress"]["mode"])
			dock.set_egress_policy(m)
			if msg["result"].has("mcp"):
				dock.set_mcp(msg["result"]["mcp"])   # egress deny switches MCP off
			dock.note({"deny": UI.t("本项目已禁止外发，只能使用本地模型"),
				"redact": UI.t("本项目允许外发，发送前脱敏（规则：%s）") % UI.t("、").join(msg["result"]["egress"].get("redact_rules", [])),
				"confirm": UI.t("本项目允许外发（每个云端模型首次使用时确认）")}.get(m, m))
		else:
			dock.note(UI.t("外发设置没有更新：%s") % str(msg.get("error", {}).get("message", "")), "orange")
		refresh_providers()
	)


## What was last sent to a cloud model, in the bottom panel (egress.last).
func _on_egress_last() -> void:
	ipc.request("egress.last", {}, func(msg: Dictionary) -> void:
		var r: Dictionary = msg.get("result", {})
		make_bottom_panel_item_visible(diff_panel)
		if not r.get("available", false):
			diff_panel.show_text(UI.t("最近发送的内容"), UI.t("本次运行中还没有向云端模型发送过内容。"))
			return
		var red: Array = r.get("redactions", [])
		var head := UI.t("最近发送给 %s（%s）· %s · %s") % [str(r.get("provider", "")), str(r.get("model", "")), str(r.get("sent_at", "")),
			UI.t("已脱敏：") + UI.t("、").join(red.map(func(x): return UI.t("%s %d 处") % [str(x["rule"]), int(x["count"])])) if not red.is_empty()
			else (UI.t("未脱敏") if str(r.get("mode", "")) == "confirm" else UI.t("没有需要脱敏的内容"))]
		var lines := PackedStringArray()
		for m in r.get("messages", []):
			lines.append("── %s%s ──\n%s" % [str(m["role"]), UI.t("（截断）") if m.get("truncated", false) else "", str(m["text"])])
		lines.append(UI.t("（另有 %d 个工具定义）") % int(r.get("tools", 0)))
		diff_panel.show_text(head, "\n\n".join(lines))
	)


## Budget limits from the settings panel (policy.update, control plane).
func _on_budget(limits: Dictionary) -> void:
	ipc.request("policy.update", {"budget": limits, "origin": {"kind": "ui", "widget": "autonomy", "action": "set_budget"}},
		func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.autonomy.set_budget(msg["result"]["budget"])
			dock.note(UI.t("费用预算已更新"))
		else:
			dock.note(UI.t("费用预算没有更新：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


func _on_cancel() -> void:
	if session_id.is_empty() or not ipc.is_open():
		return
	ipc.request("task.cancel", {"session_id": session_id,
		"origin": {"kind": "ui", "widget": "dock", "action": "cancel"}}, func(msg: Dictionary) -> void:
		if not msg.has("result") or not msg["result"].get("cancelled", false):
			dock.set_running(false)  # nothing was running any more
	)


## S-01: the developer picked an error in the Dock and asked why. The error itself is in the
## question; recent_errors in the context carries the full record and its script backtrace.
func _on_explain_error(index: int) -> void:
	if index < 0 or index >= _shown_errors.size():
		return
	var e: Dictionary = _shown_errors[index]
	var where := "%s:%d" % [str(e.get("file", "")), int(e.get("line", 0))]
	var fn := str(e.get("function", ""))
	var ask := UI.t("为什么会出现这条报错？") if dock.mode() == "ask" else UI.t("请修复这条报错：")
	dock.submit(UI.t("%s\n%s（%s%s）") % [ask, str(e.get("message", "")), where, UI.t("，函数 %s") % fn if not fn.is_empty() else ""])


## Change-group review from the Dock card (control plane: origin ui).
func _step_request(method: String, step_id: String, extra: Dictionary) -> void:
	if not ipc.is_open():
		dock.note(UI.t("Runtime 未连接，无法%s") % {"step.apply": UI.t("应用"), "step.reject": UI.t("拒绝"), "step.takeover": UI.t("接手"),
			"step.undo": UI.t("撤销"), "step.skip": UI.t("跳过")}[method], "orange")
		dock.card.set_busy(false)
		return
	var params := {"session_id": str(dock.card.step.get("session_id", "")), "step_id": step_id,
		"origin": {"kind": "ui", "widget": "step_card", "action": method.trim_prefix("step.")}}
	params.merge(extra)
	ipc.request(method, params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			var r: Dictionary = msg["result"]
			dock.card.update_step(r)
			var text := {"APPLIED": UI.t("已应用修改组"), "REJECTED": UI.t("已拒绝修改组"), "TAKEN_OVER": UI.t("好的，你来修改；之后可以继续问"),
				"UNDONE": UI.t("已撤销修改组"), "PARTIALLY_UNDONE": UI.t("修改组部分撤销"), "FAILED": UI.t("修改组没有应用"),
				"CONFLICTED": UI.t("内容已经变化，修改组没有应用，请重新提问生成修改"), "SKIPPED": UI.t("已跳过这一步")}.get(str(r.get("state", "")), str(r.get("state", "")))
			var bad: bool = str(r.get("state", "")) in ["FAILED", "CONFLICTED", "PARTIALLY_UNDONE"]
			dock.note(text + (UI.t("：") + str(r["message"]) if r.has("message") else ""), "orange" if bad else "gray")
		else:
			dock.card.set_busy(false)
			dock.note(UI.t("操作失败：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## Batch-transaction decisions from the Dock card (control plane: origin ui).
func _txn_request(method: String, txn_id: String, extra: Dictionary) -> void:
	if not ipc.is_open():
		dock.note(UI.t("Runtime 未连接，无法处理批量修改"), "orange")
		dock.txn_card.set_busy(false)
		return
	var params := {"session_id": str(dock.txn_card.txn.get("session_id", "")), "txn_id": txn_id,
		"origin": {"kind": "ui", "widget": "txn_card", "action": method.trim_prefix("txn.")}}
	params.merge(extra)
	ipc.request(method, params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			var r: Dictionary = msg["result"]
			dock.txn_card.update_txn(r)
			var st := str(r.get("state", ""))
			var text := {"COMMITTED": UI.t("批量修改已提交"), "DISCARDED": UI.t("已丢弃批量修改"), "ROLLED_BACK": UI.t("批量修改没有提交，已恢复原样"),
				"CONFLICTED": UI.t("内容已经变化，批量修改没有提交"), "RECOVERY_REQUIRED": UI.t("批量修改中断，需要你决定如何恢复")}.get(st, st)
			dock.note(text + (UI.t("：") + str(r["message"]) if r.has("message") else ""), "gray" if st in ["COMMITTED", "DISCARDED"] else "orange")
		else:
			dock.txn_card.set_busy(false)
			dock.note(UI.t("没有提交：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## M9 (MCP.md 9): MCP access for this project (policy.update, control plane).
func _on_mcp_access(access: String) -> void:
	ipc.request("policy.update", {"mcp": {"access": access}, "origin": {"kind": "ui", "widget": "settings", "action": "mcp"}},
		func(msg: Dictionary) -> void:
			if msg.has("result"):
				dock.set_mcp(msg["result"].get("mcp", {}))
				dock.note({"off": UI.t("MCP 接入已关闭"), "read": UI.t("MCP 接入已开启：只读"),
					"suggest": UI.t("MCP 接入已开启：只读 + 建议修改（修改由你审查后应用）")}.get(access, access))
			else:
				dock.note(UI.t("MCP 接入没有更改：%s") % str(msg.get("error", {}).get("message", "")), "orange")
				refresh_mcp())


## M9: the settings page's MCP section from policy.get (the connected clients change without the Dock knowing).
## M9 A9-3 (AGENT.md 7.3.4): the Skills in the project, for the settings page and the /name hints.
func refresh_skills() -> void:
	if not ipc.is_open() or not ipc.has_feature("skills"):
		return
	ipc.request("skill.list", {}, func(m: Dictionary) -> void:
		if m.has("result"):
			dock.set_skills(m["result"]))


const SKILLS_DIR := "res://godotforge/skills/"
var last_opened_skills_dir := ""   # tests: headless cannot show a file manager


func _on_skills_folder_open() -> void:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(SKILLS_DIR))
	last_opened_skills_dir = SKILLS_DIR
	if DisplayServer.get_name() != "headless":
		OS.shell_show_in_file_manager(ProjectSettings.globalize_path(SKILLS_DIR), true)
	refresh_skills()


func refresh_mcp() -> void:
	if not ipc.is_open() or not ipc.has_feature("mcp"):
		return
	ipc.request("policy.get", {}, func(m: Dictionary) -> void:
		if m.has("result") and m["result"].has("mcp"):
			dock.set_mcp(m["result"]["mcp"]))


var last_mcp_config := ""   # what 复制 MCP 配置 put on the clipboard (tests: headless has no clipboard)


## The MCP client configuration ("mcpServers", the common format) to the clipboard. No token in it: the bridge
## reads the project's endpoint file.
func _on_mcp_copy_config() -> void:
	var cfg: Dictionary = dock.mcp_config()
	if cfg.is_empty():
		dock.note(UI.t("还没有 MCP 配置：请先连接 Runtime"), "orange")
		return
	last_mcp_config = JSON.stringify({"mcpServers": {"godotforge": cfg}}, "  ")
	if DisplayServer.get_name() != "headless":
		DisplayServer.clipboard_set(last_mcp_config)
	dock.note(UI.t("已复制 MCP 配置：粘贴到 MCP 客户端的配置中（%s）") % (UI.t("MCP 接入已开启") if dock.mcp_access() != "off" else UI.t("还需要在上面开启 MCP 接入")))


var _mcp_groups: Dictionary = {}   # M9: session id -> step.proposed of an MCP client's group not shown yet


## The notice's 查看: that MCP client's conversation opens, with its change group to review.
func _on_mcp_group_open(sid: String) -> void:
	if dock.is_running() or dock.is_waiting():
		dock.note(UI.t("当前对话还在进行，结束后再查看 MCP 客户端提交的修改"), "orange")
		return
	ipc.request("session.history", {"session_id": sid}, func(msg: Dictionary) -> void:
		if not msg.has("result"):
			dock.note(UI.t("打开对话失败：%s") % str(msg.get("error", {}).get("message", "")), "orange")
			return
		show_conversation(msg["result"])
		dock.hide_mcp_notice()
		var params: Dictionary = _mcp_groups.get(sid, {})
		_mcp_groups.erase(sid)
		if not params.is_empty() and dock.card.show_step(params):
			dock.note(UI.t("%s（MCP）提出了 %d 处修改，请在下方审查；点“查看”看完整的 diff") % [
				str(params.get("source", "")).trim_prefix("mcp:"), params.get("items", []).size()]))


## Execution authorization card (exec.grant, control plane): the developer's own decision.
## "本项目一直允许" withdrawn in the settings page (policy.update, control plane).
func _on_exec_grant_revoke() -> void:
	ipc.request("policy.update", {"exec_grant": "revoke", "origin": {"kind": "ui", "widget": "settings", "action": "revoke_exec"}},
		func(msg: Dictionary) -> void:
			if msg.has("result"):
				dock.set_exec_project_granted(bool(msg["result"].get("exec_project_granted", false)))
				dock.note(UI.t("已撤销：之后运行项目代码时重新询问"))
			else:
				dock.note(UI.t("没有撤销：%s") % str(msg.get("error", {}).get("message", "")), "orange"))


func _on_exec_decided(request_id: String, decision: String) -> void:
	var params := {"session_id": dock.exec_card.session_id(), "request_id": request_id, "decision": decision,
		"origin": {"kind": "ui", "widget": "exec_card", "action": decision}}
	ipc.request("exec.grant", params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.exec_card.set_state(str(msg["result"].get("state", "")))
			if decision == "allow_project":
				dock.set_exec_project_granted(true)
		else:
			dock.exec_card.set_state("WAITING")
			dock.note(UI.t("授权没有送达：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## Validation card (validation.run / validation.cancel, control plane). The developer's click is the
## authorization for this one run; with a session, its confirmed tests are run too.
func _on_validation_run() -> void:
	if not ipc.is_open():
		dock.validation_card.failed_to_start(UI.t("Runtime 未连接"))
		return
	var params := {"origin": {"kind": "ui", "widget": "validation_card", "action": "run"}}
	if not session_id.is_empty():
		params["session_id"] = session_id
	ipc.request("validation.run", params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.validation_card.started(str(msg["result"].get("report_id", "")))
		else:
			dock.validation_card.failed_to_start(UI.t("没有开始：%s") % str(msg.get("error", {}).get("message", "")))
	)


func _on_validation_cancel(report_id: String) -> void:
	ipc.request("validation.cancel", {"report_id": report_id, "origin": {"kind": "ui", "widget": "validation_card", "action": "cancel"}},
		func(msg: Dictionary) -> void:
			if not msg.has("result"):
				dock.note(UI.t("取消没有送达：%s") % str(msg.get("error", {}).get("message", "")), "orange"))


## A game run started, stopped or crashed - the developer's own too (game.state, M6): the AI knows there is a game.
func _on_run_changed(params: Dictionary) -> void:
	game_runs.append(params)
	if runtime_panel != null:
		runtime_panel.set_run(params)
	if ipc != null and ipc.is_open():
		ipc.notify("game.state", params)
	if str(params.get("state", "")) == "running" and str(params.get("probe", "")) == "absent" and ProbeControl.installed() == false:
		dock.note(UI.t("游戏在运行；没有安装运行时探针，AI 看不到它（⚙ → 运行中的游戏 中可以安装）"), "gray")


## Runtime panel: the developer's own screenshot (shown in the panel only, never sent to a model).
func _on_dev_capture() -> void:
	var r: Dictionary = await bridge.request("capture", {"max_width": 960}, 15.0)
	if r.get("ok", false):
		runtime_panel.show_capture(r.get("png", PackedByteArray()))
	else:
		dock.note(UI.t("截图失败：%s") % str(r.get("error", "")), "orange")


func _on_dev_revert(temp_id: String) -> void:
	var r: Dictionary = await bridge.request("revert_temp", {"temp_id": temp_id})
	if r.get("ok", false):
		runtime_panel.temps_reverted(r.get("result", {}).get("reverted", []))
	else:
		dock.note(UI.t("撤销失败：%s") % str(r.get("error", "")), "orange")


## 保留（写回场景）, after the developer confirmed old -> new: a normal edit of the scene file's node (one Undo entry).
func _on_keep_temp(temp: Dictionary) -> void:
	var tid := str(temp.get("temp_id", ""))
	var r: Dictionary = await executor.apply_group({"group_id": "keep-%s-%d" % [tid, Time.get_ticks_msec()], "step_id": "keep-" + tid,
		"undo_label": UI.t("保留运行时调参：%s.%s") % [str(temp.get("node_path", ".")), str(temp.get("property", ""))],
		"operations": [{"request_id": "keep-" + tid, "tool": "node.set_property", "arguments": {
			"scene_path": str(temp.get("scene", "")), "node_path": str(temp.get("node_path", ".")),
			"property": str(temp.get("property", "")), "value": temp.get("new")}}]})
	var ok: bool = r.get("ok", false)
	runtime_panel.temp_kept(tid, ok, "" if ok else str(r.get("message", "")))
	dock.note((UI.t("已写回 %s：%s.%s（保存场景后写入文件，可用 Ctrl+Z 撤销）") % [str(temp.get("scene", "")), str(temp.get("node_path", ".")),
		str(temp.get("property", ""))]) if ok else UI.t("没有写回：%s") % str(r.get("message", "")), "gray" if ok else "orange")


## The audit report of the current session (audit.report, read-only), in the bottom panel.
func _on_audit() -> void:
	if session_id.is_empty():
		dock.note(UI.t("还没有会话：开始一个任务之后才有审计报告"), "orange")
		return
	if not ipc.is_open():
		dock.note(UI.t("Runtime 未连接，无法生成审计报告"), "orange")
		return
	ipc.request("audit.report", {"session_id": session_id}, func(msg: Dictionary) -> void:
		if msg.has("result"):
			make_bottom_panel_item_visible(diff_panel)
			diff_panel.show_text(UI.t("审计报告 · %s") % str(msg["result"].get("session_id", "")), str(msg["result"].get("markdown", "")))
		else:
			dock.note(UI.t("没有生成审计报告：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## The title menu's 复制会话 ID (FRONTEND.md 5.2): for bug reports and the logs.
func _on_copy_session_id() -> void:
	if session_id.is_empty():
		dock.note(UI.t("还没有会话：开始一个任务之后才有会话 ID"), "orange")
		return
	DisplayServer.clipboard_set(session_id)
	dock.note(UI.t("已复制会话 ID：%s") % session_id, "gray")


## A problem in the report: open its file at the engine's line (scripts in the script editor).
func _open_issue(file: String, line: int) -> void:
	if not file.begins_with("res://") or not FileAccess.file_exists(file):
		dock.note(UI.t("文件不存在：%s") % file, "orange")
		return
	if file.get_extension() == "gd":
		var s = load(file)
		if s is Script:
			EditorInterface.edit_script(s, max(line, 1))
			EditorInterface.set_main_screen_editor("Script")
			return
	if file.get_extension() in ["tscn", "scn"]:
		EditorInterface.open_scene_from_path(file)
		return
	EditorInterface.select_file(file)


## Bottom panel: one item's diff. Large text diffs come by reference and are fetched in chunks.
func _show_diff(item: Dictionary) -> void:
	make_bottom_panel_item_visible(diff_panel)
	var ref := str(item.get("proposed", {}).get("blob_ref", ""))
	if ref.is_empty():
		diff_panel.show_item(item)
		return
	var data := PackedByteArray()
	var fetch := [Callable()]
	fetch[0] = func(offset: int) -> void:
		ipc.request("blob.get", {"blob_ref": ref, "offset": offset, "length": 262144}, func(msg: Dictionary) -> void:
			if not msg.has("result"):
				diff_panel.show_item(item, UI.t("（无法取回这段 diff：%s）") % str(msg.get("error", {}).get("message", "")))
				return
			data.append_array(Marshalls.base64_to_raw(str(msg["result"]["data_base64"])))
			if msg["result"]["eof"]:
				diff_panel.show_item(item, data.get_string_from_utf8())
			else:
				fetch[0].call(offset + 262144))
	fetch[0].call(0)


func _on_new_conversation() -> void:
	session_id = ""


## The verb of a tool line: edit tools never run directly (proposals for the change group).
static func _tool_verb(msg: String) -> String:
	var tool_name := msg.get_slice(" ", 0)
	if tool_name in ["script.edit", "script.create", "scene.create", "node.add", "node.set_property", "node.reparent",
			"signal.connect", "script.attach", "resource.assign"]:
		return UI.t("提议 ")
	return {"ask_developer": UI.t("提问 "), "plan.propose": UI.t("计划 ")}.get(tool_name, UI.t("查看 "))


## ⚙ (FRONTEND.md 3.2): Godot's Editor Settings at Godotforge > 设置. Opening it at a section relies on the editor's
## inner structure (settings_editor.gd): when that does not work, the Dock's own settings page opens instead.
func open_settings() -> void:
	refresh_mcp()   # M9: the connected MCP clients, as they are now
	refresh_skills()   # M9 A9-3: the folder may have changed
	var why: String = await SettingsEditor.open(get_tree())
	last_settings_route = "editor" if why == "" else "dock"
	if why != "":
		dock.settings_in_editor = false   # this session: the Dock's own page
		dock.open_settings()
		dock.note(UI.t("没能在编辑器设置中打开 GodotForge 的设置（%s），已在面板中打开。") % why, "orange")


var last_settings_route := ""   # "editor" or "dock": where the last ⚙ went (tests)


## 🕘 (FRONTEND.md 4.2, protocol 2.13): this project's conversations, newest first; before: the next page.
func _on_history_requested(before: String) -> void:
	var params := {"limit": 50}
	if before != "":
		params["before"] = before
	ipc.request("session.list", params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.show_history(msg["result"].get("sessions", []), msg["result"].get("next"), session_id, before != "")
		else:
			dock.note(UI.t("读取过去的对话失败：%s") % str(msg.get("error", {}).get("message", "")), "orange"))


## A past conversation was picked: the chat is rebuilt from its lines and later messages continue it.
func _on_conversation_open(sid: String) -> void:
	if dock.is_running() or dock.is_waiting():
		return
	ipc.request("session.history", {"session_id": sid}, func(msg: Dictionary) -> void:
		if not msg.has("result"):
			dock.note(UI.t("打开对话失败：%s") % str(msg.get("error", {}).get("message", "")), "orange")
			return
		show_conversation(msg["result"]))


## session.history result -> the chat, worded as the live chat words it.
func show_conversation(h: Dictionary) -> void:
	dock.clear_conversation()
	session_id = str(h.get("session_id", ""))
	_session_mode = "execute"
	if h.get("truncated", false):
		dock.note(UI.t("（较早的内容太长，已省略）"))
	for item in h.get("items", []):
		var text := str(item.get("text", ""))
		match str(item.get("kind", "")):
			"user":
				var tp := str(item.get("touchpoint", ""))
				dock.user_line(text, Touchpoints.WHERE.get(tp, UI.t("编辑器")) if tp != "" else "")
			"assistant":
				dock.append_delta(text)
				dock.end_answer()
			"tool":
				dock.tool_line(_tool_verb(text), text)
			"note":
				dock.note(text, "orange" if str(item.get("tone", "")) == "warning" else "gray")
			"card":
				dock.card_line(text)
	dock.set_conversation_title(str(h.get("title", "")))
	dock.show_chat()


## Question card (ask.answer, control plane): the developer's own answer.
## Several questions answered together (M8, ask.answer answers).
func _on_answer_batch(question_id: String, answers: Array) -> void:
	var q: Dictionary = dock.question_card.question
	ipc.request("ask.answer", {"session_id": str(q.get("session_id", "")), "question_id": question_id, "answers": answers,
		"origin": {"kind": "ui", "widget": "question_card", "action": "answer"}}, func(msg: Dictionary) -> void:
			if msg.has("result"):
				dock.question_card.set_state("ANSWERED")
			else:
				dock.question_card.set_state("WAITING")
				dock.note(UI.t("回答没有送达：%s") % str(msg.get("error", {}).get("message", "")), "orange"))


func _on_answer(question_id: String, option_id, text: String) -> void:
	var q: Dictionary = dock.question_card.question
	var params := {"session_id": str(q.get("session_id", "")), "question_id": question_id,
		"origin": {"kind": "ui", "widget": "question_card", "action": "answer"}}
	if option_id != null:
		params["option_id"] = str(option_id)
	if not text.is_empty():
		params["text"] = text
	ipc.request("ask.answer", params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			dock.question_card.set_state("ANSWERED")
		else:
			dock.question_card.set_state("WAITING")
			dock.note(UI.t("回答没有送达：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## Plan card (plan.confirm / plan.revise / plan.reject, control plane).
func _plan_request(method: String, plan_id: String, extra: Dictionary) -> void:
	var params := {"session_id": str(dock.plan_card.plan.get("session_id", "")), "plan_id": plan_id,
		"origin": {"kind": "ui", "widget": "plan_card", "action": method.trim_prefix("plan.")}}
	params.merge(extra)
	ipc.request(method, params, func(msg: Dictionary) -> void:
		if msg.has("result"):
			var state := str(msg["result"].get("state", ""))
			dock.plan_card.update_plan({"plan_id": plan_id, "state": state})
			dock.note({"CONFIRMED": UI.t("计划已确认，开始执行"), "REVISION_REQUESTED": UI.t("已把调整意见交给 AI"),
				"REJECTED": UI.t("已拒绝计划")}.get(state, state))
		else:
			dock.plan_card.set_busy(false)
			dock.note(UI.t("操作失败：%s") % str(msg.get("error", {}).get("message", "")), "orange")
	)


## Autonomy settings (policy.update, control plane).
func _on_autonomy_changed(scope: String, key: String, level: String) -> void:
	ipc.request("policy.update", {"autonomy": {"scope": scope, "levels": {key: level}},
		"origin": {"kind": "ui", "widget": "autonomy", "action": "set_level"}}, func(msg: Dictionary) -> void:
		if msg.has("result") and msg["result"].has("autonomy"):
			dock.autonomy.set_policy(msg["result"]["autonomy"])
			dock.note(UI.t("自主度已更新（%s）") % (UI.t("项目") if scope == "project" else UI.t("我的")))
		else:
			dock.note(UI.t("自主度没有更新：%s") % str(msg.get("error", {}).get("message", "")), "orange")
			ipc.request("policy.get", {}, func(m: Dictionary) -> void:
				if m.has("result"):
					dock.autonomy.set_policy(m["result"]["autonomy"]))
	)

## Send the editor context now instead of after the debounce (tests).
func context_push_now() -> void:
	if ipc != null and ipc.is_open():
		_context_dirty = false
		ipc.notify("context.update", executor.context())


func _run_review_tests() -> void:
	var suite = load("res://addons/godotforge/m2/review_tests.gd").new(self)
	var report: Dictionary = await suite.run()
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m2/review_report%s.json" % \
		("" if DisplayServer.get_name() == "headless" else "_gui")).simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if report.get("ok", false) else 1)


func _run_edit_tests() -> void:
	var suite = load("res://addons/godotforge/m2/edit_tests.gd").new(self)
	var report: Dictionary = await suite.run()
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m2/edit_report%s.json" % \
		("" if DisplayServer.get_name() == "headless" else "_gui")).simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if report.get("ok", false) else 1)


func _run_s01_live() -> void:
	var suite = load("res://addons/godotforge/m1/s01_live_test.gd").new(self)
	var report: Dictionary = await suite.run(OS.get_environment("GODOTFORGE_TEST_S01").split(","))
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m1/s01_report.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if report.get("ok", false) else 1)


## Runs a test suite (run() -> report) and writes docs/<report>[_gui].json; a suite that does not load quits at once.
## Test runs start from the defaults (the Runtime's provider, the 计划 level), whatever the developer - or a test run
## that was killed before it could restore them - saved in the editor settings.
const TEST_HOOKS := ["GODOTFORGE_M0_PROBE", "GODOTFORGE_M0_BEHAVIOR", "GODOTFORGE_TEST_DOCK", "GODOTFORGE_TEST_EDIT",
	"GODOTFORGE_TEST_REVIEW", "GODOTFORGE_TEST_S01", "GODOTFORGE_TEST_S02", "GODOTFORGE_TEST_RESTART_PHASE",
	"GODOTFORGE_TEST_S03", "GODOTFORGE_TEST_EXECUTE", "GODOTFORGE_TEST_S06", "GODOTFORGE_TEST_M6_FEEL", "GODOTFORGE_TEST_M6",
	"GODOTFORGE_TEST_M7_LIVE", "GODOTFORGE_TEST_M7", "GODOTFORGE_TEST_M8_LEVELS", "GODOTFORGE_TEST_M8_UI",
	"GODOTFORGE_TEST_M8_SETUP", "GODOTFORGE_TEST_VALIDATION", "GODOTFORGE_TEST_QUIT_AFTER_CONNECTS"]


static func _test_run() -> bool:
	return TEST_HOOKS.any(func(k): return not OS.get_environment(k).is_empty())


func _run_suite(path: String, report_name: String) -> void:
	var cls = load(path)
	if cls == null or not cls.can_instantiate():
		get_tree().quit(2)
		return
	var report: Dictionary = await cls.new(self).run()
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/%s%s.json" % [report_name,
		"" if DisplayServer.get_name() == "headless" else "_gui"]).simplify_path()
	if OS.get_environment("GODOTFORGE_REPORT_DIR") != "":   # a suite run in another project (M9 G9-2)
		out = OS.get_environment("GODOTFORGE_REPORT_DIR").path_join(report_name.get_file() + ".json")
	DirAccess.make_dir_recursive_absolute(out.get_base_dir())
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if report.get("ok", false) else 1)


func _run_s02_live() -> void:
	var cls = load("res://addons/godotforge/m2/s02_live_test.gd")
	if cls == null or not cls.can_instantiate():
		get_tree().quit(2)   # a broken test script must not leave the editor running
		return
	var suite = cls.new(self)
	var report: Dictionary = await suite.run(OS.get_environment("GODOTFORGE_TEST_S02").split(","))
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m2/s02_report.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	get_tree().quit(0 if report.get("ok", false) else 1)


func _run_dock_tests() -> void:
	var suite = load("res://addons/godotforge/m1/dock_tests.gd").new(self)
	var report: Dictionary = await suite.run()
	var suffix := "_noext" if OS.get_environment("GODOTFORGE_TEST_NO_EXTENSION") == "1" else ""
	if DisplayServer.get_name() != "headless":
		suffix += "_gui"
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m1/dock_report%s.json" % suffix).simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	print("GodotForge dock report written: ", out)
	get_tree().quit(0 if report.get("ok", false) else 1)


func _run_behavior() -> void:
	var suite = load("res://addons/godotforge/m0/behavior_tests.gd").new(self)
	var report: Dictionary = await suite.run()
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m0/behavior_report.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	print("GodotForge behaviour report written: ", out)
	if OS.get_environment("GODOTFORGE_M0_PROBE_QUIT") == "1":
		get_tree().quit(0)


func _run_probe() -> void:
	# loaded only for this run: the test suites (m0/ ... m7/) are not in a release build (M8)
	var report: Dictionary = load("res://addons/godotforge/m0/api_probe.gd").run(self)
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m0/api_probe.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	print("GodotForge API probe written: ", out)
	if OS.get_environment("GODOTFORGE_M0_PROBE_QUIT") == "1":
		get_tree().quit(0)

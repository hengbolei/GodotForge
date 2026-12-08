@tool
extends PanelContainer
## Batch-transaction card in the Dock (M4 step 6, G4-1). A large change group is prepared in a candidate
## workspace and shown here as a whole: the files it creates or changes, each with its diff ("查看").
##   PREVIEWED          批准并提交 (bound to the version shown: the card sends back its candidate hash) / 丢弃
##   during the commit  the state, file by file
##   RECOVERY_REQUIRED  the files that could not be put back automatically, with 还原到事务之前 / 保留现状
## Nothing is in the editor's Undo history: a committed transaction is on disk; reloaded scenes start a new
## Undo history. The card only renders and emits signals; plugin.gd talks to the Runtime.

const UI := preload("res://addons/godotforge/ui.gd")

signal approve_requested(txn_id: String, candidate_sha256: String)
signal discard_requested(txn_id: String)
signal restore_requested(txn_id: String, action: String)
signal diff_requested(item: Dictionary)

const STATE_TEXT := {"PREVIEWED": "待批准", "APPROVED": "已批准", "SNAPSHOTTED": "正在提交", "APPLYING": "正在写入",
	"VERIFYING": "正在核对", "COMMITTED": "已提交", "DISCARDED": "已丢弃", "CANCELLED": "已取消",
	"ROLLING_BACK": "正在恢复", "ROLLED_BACK": "未提交，已恢复原样", "RECOVERY_REQUIRED": "需要你决定如何恢复",
	"CONFLICTED": "内容已变化，未提交"}
const STATE_KIND := {"PREVIEWED": "wait", "APPROVED": "run", "SNAPSHOTTED": "run", "APPLYING": "run", "VERIFYING": "run",
	"COMMITTED": "ok", "DISCARDED": "off", "CANCELLED": "off", "ROLLING_BACK": "run", "ROLLED_BACK": "warn",
	"RECOVERY_REQUIRED": "wait", "CONFLICTED": "fail"}
const STATUS_TEXT := {"staged": "", "applied": "已写入", "restored": "已恢复", "kept": "保留现状", "failed": "未恢复"}
const OP_TEXT := {"create": "新建", "modify": "修改"}

var txn: Dictionary = {}     # txn.proposed params, then updated from txn.state / txn.* results
var _buttons: Dictionary = {}
var _busy := false


func _init() -> void:
	visible = false


## Returns false when this is the same transaction re-sent after a reconnect.
func show_txn(params: Dictionary) -> bool:
	if str(params.get("txn_id", "")) == txn_id() and state() == "PREVIEWED" and txn.has("candidate_sha256"):
		return false
	txn = params.duplicate(true)
	txn["state"] = "PREVIEWED"
	_busy = false
	visible = true
	_render()
	return true


## txn.state notification or a txn.* result. A transaction the card has not shown (e.g. one that needs
## recovery after a restart) is shown from the notification.
func update_txn(params: Dictionary) -> void:
	var id := str(params.get("txn_id", ""))
	if id != txn_id():
		# only a transaction waiting for the recovery decision is shown from a state message; any other is
		# shown by its txn.proposed (which carries the candidate hash the approval needs)
		if str(params.get("state", "")) != "RECOVERY_REQUIRED" or not params.has("files"):
			return
		txn = {"txn_id": id, "session_id": str(params.get("session_id", "")), "title": UI.t("上次的批量修改"), "files": []}
	txn["state"] = str(params.get("state", state()))
	txn["message"] = str(params.get("message", ""))
	if params.has("files"):
		var diffs := {}
		for f in txn.get("files", []):
			if f.has("diff"):
				diffs[f["path"]] = f["diff"]
		txn["files"] = params["files"].duplicate(true)
		for f in txn["files"]:
			if not f.has("diff") and diffs.has(f["path"]):
				f["diff"] = diffs[f["path"]]
	if params.has("recovery"):
		txn["recovery"] = params["recovery"]
	elif txn["state"] != "RECOVERY_REQUIRED":
		txn.erase("recovery")
	_busy = false
	visible = true
	_render()


func set_busy(busy: bool) -> void:
	_busy = busy
	_render()


func state() -> String:
	return str(txn.get("state", ""))


func txn_id() -> String:
	return str(txn.get("txn_id", ""))


# ---- test helpers (the same paths a click takes) ------------------------------------------
func press(action: String) -> bool:
	var b: Button = _buttons.get(action)
	if b == null or b.disabled:
		return false
	b.pressed.emit()
	return true


func button_texts() -> Array:
	return _buttons.keys()


# ---- rendering -------------------------------------------------------------------------------
## One line for the chat history once the card has moved on.
func summary() -> String:
	if txn.is_empty():
		return ""
	return UI.t("批量修改：%s（%d 个文件，%s）") % [str(txn.get("title", "")), txn.get("files", []).size(), UI.t(str(STATE_TEXT.get(state(), state())))]


func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_buttons.clear()
	if txn.is_empty():
		return
	var pending := state() in ["PREVIEWED", "RECOVERY_REQUIRED"]
	UI.card_style(self, pending and not _busy)
	var box := VBoxContainer.new()
	add_child(box)
	var where := (UI.t(" · 计划第 %d 步") % int(txn["plan_step"])) if txn.has("plan_step") else ""
	var files: Array = txn.get("files", [])
	var what := UI.t("AI 批量修改%s：%s（%d 个文件）") % [where, str(txn.get("title", "")), files.size()]
	if pending:
		box.add_child(UI.needs_you(UI.t("批准这次批量修改") if state() == "PREVIEWED" else UI.t("决定如何恢复")))
		box.add_child(UI.label(what, UI.DIM))
	else:
		box.add_child(UI.status_head(UI.t(str(STATE_TEXT.get(state(), state()))), STATE_KIND.get(state(), "off"), what))

	for f in files:
		var row := HBoxContainer.new()
		var name := Label.new()
		var d: Dictionary = f.get("diff", {})
		var counts := (UI.t("（+%d -%d 行）") % [int(d.get("added", 0)), int(d.get("removed", 0))]) if not d.is_empty() else ""
		name.text = "%s %s%s" % [UI.t(str(OP_TEXT.get(str(f.get("op", "")), ""))), str(f["path"]), counts]
		name.tooltip_text = name.text
		name.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		name.clip_text = true
		name.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		row.add_child(name)
		var status := str(UI.t(str(STATUS_TEXT.get(str(f.get("status", "")), f.get("status", "")))))
		if not status.is_empty():
			var s := Label.new()
			s.text = status
			s.tooltip_text = str(f.get("message", ""))
			s.add_theme_color_override("font_color", UI.WARN if f.get("status", "") == "failed" else UI.OK)
			row.add_child(s)
		if not d.is_empty():
			var view := Button.new()
			view.text = UI.t("查看")
			view.tooltip_text = UI.t("在底部面板查看完整的修改")
			var item := {"item_id": str(f["path"]), "tool": "batch", "summary": str(f["path"]), "proposed": d}
			view.pressed.connect(func(): diff_requested.emit(item))
			row.add_child(view)
		box.add_child(row)

	var lines: PackedStringArray = []
	if not str(txn.get("message", "")).is_empty():
		lines.append(str(txn["message"]))
	match state():
		"PREVIEWED":
			lines.append(UI.t("批准后一次性写入磁盘：先保存快照，任何一步失败都恢复原样。受影响的场景或脚本有未保存的修改时不会提交。提交后重新加载的场景，撤销历史从头开始。"))
		"COMMITTED":
			lines.append(UI.t("已写入磁盘，不在编辑器的撤销历史中。"))
		"RECOVERY_REQUIRED":
			for r in txn.get("recovery", []):
				lines.append(UI.t("%s：%s（事务的版本保存在 Runtime 数据目录 %s）") % [str(r["path"]), str(r["reason"]), str(r.get("kept_copy", ""))])
			lines.append(UI.t("还原：恢复为事务之前的内容（现在的内容另存一份）；保留现状：不再恢复。决定之前不能提交新的批量修改。"))
	if not lines.is_empty():
		var info := Label.new()
		info.text = "\n".join(lines)
		info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		var bad := state() in ["RECOVERY_REQUIRED", "CONFLICTED", "ROLLED_BACK"]
		info.add_theme_color_override("font_color", UI.WARN if bad else UI.DIM)
		box.add_child(info)

	var buttons = null
	if state() == "PREVIEWED":
		_add_button(buttons, "approve", UI.t("批准并提交"), func():
			set_busy(true)
			approve_requested.emit(txn_id(), str(txn.get("candidate_sha256", ""))))
		_add_button(buttons, "discard", UI.t("丢弃"), func():
			set_busy(true)
			discard_requested.emit(txn_id()))
	elif state() == "RECOVERY_REQUIRED":
		_add_button(buttons, "restore", UI.t("还原到事务之前"), func():
			set_busy(true)
			restore_requested.emit(txn_id(), "restore"))
		_add_button(buttons, "keep_current", UI.t("保留现状"), func():
			set_busy(true)
			restore_requested.emit(txn_id(), "keep_current"))
	if state() == "PREVIEWED":
		box.add_child(UI.options([_buttons.get("approve"), _buttons.get("discard")]))
	elif state() == "RECOVERY_REQUIRED":
		box.add_child(UI.options([_buttons.get("restore"), _buttons.get("keep_current")]))


func _add_button(row, action: String, text: String, on_press: Callable) -> void:
	var b := Button.new()
	b.text = text
	b.disabled = _busy
	b.pressed.connect(on_press)
	if row != null:
		row.add_child(b)
	_buttons[action] = b

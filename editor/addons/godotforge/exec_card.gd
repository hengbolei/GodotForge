@tool
extends PanelContainer
## Execution authorization card in the Dock (M5, CP-EXEC): exec.request -> exec.grant.
## The first time a session wants to run project code (validation), the developer is asked once. "本会话允许"
## covers this session only; there is no "always" - a new session asks again. The card only renders and emits
## decided(); plugin.gd sends exec.grant (control plane). The model has no way to answer it.

signal decided(request_id: String, decision: String)

const LEVEL_TEXT := {"L1": "L1 结构", "L2": "L2 解析与加载", "L3": "L3 启动场景", "L4": "L4 功能测试"}

var request: Dictionary = {}      # exec.request params
var _state := ""                  # WAITING | SENDING | GRANTED | DENIED | CANCELLED
var _allow: Button
var _deny: Button


func _init() -> void:
	visible = false


## Idempotent: the Runtime re-sends the same request after a reconnect or a restart.
func show_request(params: Dictionary) -> void:
	if str(params.get("request_id", "")) == request_id() and _state in ["WAITING", "SENDING"]:
		return
	request = params.duplicate(true)
	_state = "WAITING"
	visible = true
	_render()


func set_state(state: String) -> void:
	_state = state
	_render()


func state() -> String:
	return _state


func request_id() -> String:
	return str(request.get("request_id", ""))


func session_id() -> String:
	return str(request.get("session_id", ""))


# ---- test helpers (the same paths a click takes) --------------------------------------------
func press_allow() -> bool:
	if _allow == null or _allow.disabled:
		return false
	_allow.pressed.emit()
	return true


func press_deny() -> bool:
	if _deny == null or _deny.disabled:
		return false
	_deny.pressed.emit()
	return true


func text() -> String:
	var parts: PackedStringArray = []
	for n in find_children("*", "Label", true, false):
		parts.append((n as Label).text)
	for n in find_children("*", "Button", true, false):
		parts.append((n as Button).text)
	return "\n".join(parts)


# ---- rendering -----------------------------------------------------------------------------
func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_allow = null
	_deny = null
	if request.is_empty():
		return
	var box := VBoxContainer.new()
	add_child(box)
	if _state in ["GRANTED", "DENIED", "CANCELLED"]:
		var done := Label.new()
		done.text = {"GRANTED": "✔ 已允许本会话运行项目代码（验证）", "DENIED": "✖ 没有允许运行项目代码",
			"CANCELLED": "✖ 运行请求已取消"}[_state]
		done.add_theme_color_override("font_color", Color(0.6, 0.85, 0.6) if _state == "GRANTED" else Color(0.7, 0.7, 0.7))
		box.add_child(done)
		return
	var tool := str(request.get("tool", "validate.run"))
	var head := Label.new()
	head.text = {"validate.run": "▶ AI 想运行项目代码（验证）", "game.run": "▶ AI 想在编辑器中运行游戏",
		"game.stop": "▶ AI 想停止它启动的游戏"}.get(tool, "▶ AI 想操作运行中的游戏")
	head.add_theme_color_override("font_color", Color(1.0, 0.8, 0.4))
	box.add_child(head)
	var summary := Label.new()
	summary.text = str(request.get("summary", ""))
	summary.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	box.add_child(summary)
	var what: PackedStringArray = []
	for lv in request.get("levels", []):
		what.append(LEVEL_TEXT.get(str(lv), str(lv)))
	var detail := Label.new()
	detail.text = "检查：" + "、".join(what) if tool == "validate.run" else "本会话之后的验证、运行与调参不再询问。"
	if request.has("scene"):
		detail.text += "\n场景：" + str(request["scene"])
	if not request.get("tests", []).is_empty():
		detail.text += "\n已确认的测试：" + "、".join(PackedStringArray(request["tests"]))
	if tool == "validate.run":
		detail.text += "\n导入资源与加载脚本会运行工程中的代码（包括 @tool 脚本与插件）；只在副本中运行，可随时取消。"
	else:
		detail.text += "\n运行中的修改只在这次运行中有效，不写磁盘；要保留时会作为修改提出，由你审查。"
	detail.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	detail.add_theme_color_override("font_color", Color(0.75, 0.75, 0.75))
	box.add_child(detail)
	var row := HBoxContainer.new()
	_allow = Button.new()
	_allow.text = "本会话允许"
	_allow.tooltip_text = "这个会话之后的验证不再询问；新的会话会重新询问"
	_allow.disabled = _state != "WAITING"
	_allow.pressed.connect(func():
		_state = "SENDING"
		_render()
		decided.emit(request_id(), "allow_session"))
	row.add_child(_allow)
	_deny = Button.new()
	_deny.text = "拒绝"
	_deny.disabled = _state != "WAITING"
	_deny.pressed.connect(func():
		_state = "SENDING"
		_render()
		decided.emit(request_id(), "deny"))
	row.add_child(_deny)
	box.add_child(row)

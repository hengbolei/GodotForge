@tool
extends RefCounted
## M0 IPC client: connects to the Agent Runtime over loopback WebSocket.
## Speaks the JSON-RPC envelope described in docs/design/PROTOCOL.md.

signal connected(info: Dictionary)
signal disconnected()
signal request_received(id: String, method: String, params: Dictionary)
signal notification_received(method: String, params: Dictionary)

const PROTOCOL_VERSION := "2.0.0-m0"
const BUFFER_SIZE := 4 * 1024 * 1024
const RETRY_SECONDS := 3.0

var editor_instance_id := ""
var project_root := ""

var _ws: WebSocketPeer = null
var _state := "idle" # idle | connecting | handshaking | open
var _next_id := 0
var _pending := {} # id -> Callable
var _retry_at := 0.0
var _token := ""


func _init() -> void:
	editor_instance_id = "ed-%d" % OS.get_process_id()
	project_root = ProjectSettings.globalize_path("res://")


static func discovery_path() -> String:
	var base := OS.get_environment("LOCALAPPDATA")
	return base.path_join("GodotForge").path_join("runtime").path_join("discovery.json")


func is_open() -> bool:
	return _state == "open"


func state() -> String:
	return _state


func poll() -> void:
	var now := Time.get_ticks_msec() / 1000.0
	if _ws == null:
		if now >= _retry_at:
			_try_connect()
		return
	_ws.poll()
	match _ws.get_ready_state():
		WebSocketPeer.STATE_OPEN:
			if _state == "connecting":
				_state = "handshaking"
				_send_hello()
			while _ws != null and _ws.get_available_packet_count() > 0:
				_handle_text(_ws.get_packet().get_string_from_utf8())
		WebSocketPeer.STATE_CLOSED:
			var was_open := _state == "open"
			_ws = null
			_state = "idle"
			_pending.clear()
			_retry_at = now + RETRY_SECONDS
			if was_open:
				disconnected.emit()


func close() -> void:
	if _ws != null:
		_ws.close()
	_ws = null
	_state = "idle"
	_pending.clear()


func request(method: String, params: Dictionary, callback: Callable = Callable()) -> String:
	_next_id += 1
	var id := "e%d" % _next_id
	if callback.is_valid():
		_pending[id] = callback
	_send({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
	return id


func notify(method: String, params: Dictionary) -> void:
	_send({"jsonrpc": "2.0", "method": method, "params": params})


func respond(id: String, result: Dictionary) -> void:
	_send({"jsonrpc": "2.0", "id": id, "result": result})


func respond_error(id: String, gf_code: String, message: String, retryable := false) -> void:
	_send({"jsonrpc": "2.0", "id": id, "error": {
		"code": -32000,
		"message": message,
		"data": {"gf_code": gf_code, "retryable": retryable},
	}})


func _try_connect() -> void:
	_retry_at = Time.get_ticks_msec() / 1000.0 + RETRY_SECONDS
	var path := discovery_path()
	if not FileAccess.file_exists(path):
		return
	var info = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(info) != TYPE_DICTIONARY or not info.has("port") or not info.has("token"):
		return
	_token = str(info["token"])
	var ws := WebSocketPeer.new()
	ws.inbound_buffer_size = BUFFER_SIZE
	ws.outbound_buffer_size = BUFFER_SIZE
	var err := ws.connect_to_url("ws://127.0.0.1:%d" % int(info["port"]))
	if err != OK:
		return
	_ws = ws
	_state = "connecting"


func _send_hello() -> void:
	request("session.hello", {
		"protocol_version": PROTOCOL_VERSION,
		"token": _token,
		"editor_instance_id": editor_instance_id,
		"godot_version": Engine.get_version_info().get("string", ""),
		"project": {"root": project_root, "project_id": ProjectSettings.get_setting("application/config/name", "")},
		"capabilities": ["undo_redo"],
		"resume": {"session_id": null, "last_sequence": null},
	}, _on_hello)


func _on_hello(msg: Dictionary) -> void:
	if msg.has("result"):
		_state = "open"
		connected.emit(msg["result"])
	else:
		push_warning("GodotForge: handshake rejected: %s" % str(msg.get("error", {})))
		close()


func _send(msg: Dictionary) -> void:
	if _ws == null or _ws.get_ready_state() != WebSocketPeer.STATE_OPEN:
		return
	_ws.send_text(JSON.stringify(msg))


func _handle_text(text: String) -> void:
	var msg = JSON.parse_string(text)
	if typeof(msg) != TYPE_DICTIONARY:
		return
	if msg.has("method"):
		var params: Dictionary = msg.get("params", {}) if typeof(msg.get("params")) == TYPE_DICTIONARY else {}
		if msg.has("id"):
			request_received.emit(str(msg["id"]), str(msg["method"]), params)
		else:
			notification_received.emit(str(msg["method"]), params)
	elif msg.has("id"):
		var id := str(msg["id"])
		if _pending.has(id):
			var cb: Callable = _pending[id]
			_pending.erase(id)
			cb.call(msg)

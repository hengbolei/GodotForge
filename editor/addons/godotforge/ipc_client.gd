@tool
extends RefCounted
## IPC client: connects to the Agent Runtime over loopback WebSocket.
## Speaks the JSON-RPC envelope described in docs/design/PROTOCOL.md (schemas/v2).
## Stays in GDScript during M1 (ADR-0004).

signal connected(info: Dictionary)
signal disconnected()
signal request_received(id: String, method: String, params: Dictionary)
signal notification_received(method: String, params: Dictionary)

const PROTOCOL_VERSION := "2.18.0"
## Protocol features and the minor version that introduced each (schemas/v2/registry.json "features"; a contract
## test keeps the two equal). Used when a Runtime older than 2.12 does not list the features it shares (M8).
const FEATURE_SINCE := {"suggest": 4, "execute": 6, "project_settings": 7, "batch": 8, "validation": 9,
	"running_game": 10, "touchpoints": 11, "negotiation": 12, "setup": 12,
	"levels": 12, "ask_batch": 12, "conversations": 13, "api_reference": 14, "mcp": 15, "semantic_diff": 16, "skills": 17, "locale": 18}
const BUFFER_SIZE := 4 * 1024 * 1024
const RETRY_SECONDS := 3.0

var editor_instance_id := ""
var project_root := ""
## true when the Runtime is started by someone else (GODOTFORGE_INSTANCE set), e.g. test scripts.
var external := false
## Resume point: the last session and event sequence this editor has seen.
var resume_session_id = null
var resume_sequence := 0

var _ws: WebSocketPeer = null
var runtime_features := PackedStringArray()   # what the connected Runtime supports (M8)
var _state := "idle" # idle | connecting | handshaking | open
var _next_id := 0
var _pending := {} # id -> Callable
var _retry_at := 0.0
var _token := ""


func _init() -> void:
	var env_instance := OS.get_environment("GODOTFORGE_INSTANCE")
	external = not env_instance.is_empty()
	editor_instance_id = env_instance if external else "ed-%d" % OS.get_process_id()
	project_root = ProjectSettings.globalize_path("res://")


## The per-user data directory; the same rule as the Runtime's platforms.data_dir_for() (M9 G9-2), so each finds
## the other's discovery files: Windows %LOCALAPPDATA%; macOS ~/Library/Application Support; Linux
## $XDG_DATA_HOME (absolute only), else ~/.local/share.
static func data_dir() -> String:
	var override := OS.get_environment("GODOTFORGE_DATA_DIR")
	if not override.is_empty():
		return override
	var home := OS.get_environment("USERPROFILE") if OS.get_name() == "Windows" else OS.get_environment("HOME")
	if OS.get_name() == "Windows":
		var local := OS.get_environment("LOCALAPPDATA")
		return (local if not local.is_empty() else home).path_join("GodotForge")
	if OS.get_name() == "macOS":
		return home.path_join("Library/Application Support").path_join("GodotForge")
	var xdg := OS.get_environment("XDG_DATA_HOME")
	return (xdg if xdg.is_absolute_path() else home.path_join(".local/share")).path_join("GodotForge")


func discovery_path() -> String:
	return data_dir().path_join("runtime").path_join("%s.json" % editor_instance_id)


func read_discovery() -> Dictionary:
	var path := discovery_path()
	if not FileAccess.file_exists(path):
		return {}
	var info = JSON.parse_string(FileAccess.get_file_as_string(path))
	return info if typeof(info) == TYPE_DICTIONARY else {}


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


## Push queued outgoing frames before closing (used for session.bye on unload).
func flush() -> void:
	if _ws != null:
		for i in 3:
			_ws.poll()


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


## Notification whose params are already JSON text (e.g. from the Rust IndexScanner). Avoids a
## parse / stringify round trip in GDScript, which would turn integers into floats.
func notify_raw(method: String, params_json: String) -> void:
	if _ws == null or _ws.get_ready_state() != WebSocketPeer.STATE_OPEN:
		return
	_ws.send_text("{\"jsonrpc\":\"2.0\",\"method\":%s,\"params\":%s}" % [JSON.stringify(method), params_json])


func respond(id: String, result: Dictionary) -> void:
	_send({"jsonrpc": "2.0", "id": id, "result": result})


func respond_error(id: String, gf_code: String, message: String, retryable := false, details = null) -> void:
	var data := {"gf_code": gf_code, "retryable": retryable}
	if details != null:
		data["details"] = details
	_send({"jsonrpc": "2.0", "id": id, "error": {"code": -32000, "message": message, "data": data}})


func _try_connect() -> void:
	_retry_at = Time.get_ticks_msec() / 1000.0 + RETRY_SECONDS
	var info := read_discovery()
	if not info.has("port") or not info.has("token"):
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


## What the connected Runtime supports (M8, PROTOCOL 9): the features it says both sides share, or - a Runtime
## older than 2.12 - those its version implies.
static func features_from_hello(result: Dictionary) -> PackedStringArray:
	if result.has("features"):
		return PackedStringArray(result["features"])
	var parts := str(result.get("protocol_version", "")).split(".")
	var out := PackedStringArray()
	if parts.size() < 2 or parts[0] != PROTOCOL_VERSION.split(".")[0]:
		return out
	var minor := mini(int(parts[1]), int(PROTOCOL_VERSION.split(".")[1]))
	for name in FEATURE_SINCE:
		if FEATURE_SINCE[name] <= minor:
			out.append(name)
	return out


func has_feature(name: String) -> bool:
	return name in runtime_features


func _send_hello() -> void:
	request("session.hello", {
		"protocol_version": PROTOCOL_VERSION,
		"token": _token,
		"editor_instance_id": editor_instance_id,
		"godot_version": Engine.get_version_info().get("string", ""),
		"project": {"root": project_root, "project_id": ProjectSettings.get_setting("application/config/name", "")},
		"language_server": {"port": int(EditorInterface.get_editor_settings().get_setting("network/language_server/remote_port"))},
		"capabilities": ["undo_redo"],
		"resume": {"session_id": resume_session_id,
			"last_sequence": resume_sequence if resume_session_id != null else null},
	}, _on_hello)


func _on_hello(msg: Dictionary) -> void:
	if msg.has("result"):
		_state = "open"
		runtime_features = features_from_hello(msg["result"])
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

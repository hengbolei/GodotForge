@tool
extends Logger
## Captures engine errors and warnings (OS.add_logger) into a ring buffer for errors.read
## and context.update. Logger callbacks can arrive on any thread, so all access is locked.
## Must be @tool: non-tool scripts cannot be instantiated in the editor (M0 finding).

const CAPACITY := 50
const KINDS := ["error", "warning", "script", "shader"]

var _mutex := Mutex.new()
var _ring: Array = []
var _version := 0


func _log_message(_message: String, _error: bool) -> void:
	pass  # plain prints are not errors


func _log_error(function: String, file: String, line: int, code: String, rationale: String,
		_editor_notify: bool, error_type: int, script_backtraces: Array[ScriptBacktrace]) -> void:
	var frames: Array = []
	for bt in script_backtraces:
		if bt == null:
			continue
		for i in min(bt.get_frame_count(), 16 - frames.size()):
			frames.append({"file": bt.get_frame_file(i), "line": bt.get_frame_line(i), "function": bt.get_frame_function(i)})
	var rec := {
		"kind": KINDS[error_type] if error_type >= 0 and error_type < KINDS.size() else "error",
		"message": (rationale if not rationale.is_empty() else code).left(2000),
		# Prefer the innermost script frame: that is where the developer's bug is.
		"file": frames[0]["file"] if not frames.is_empty() else file,
		"line": frames[0]["line"] if not frames.is_empty() else line,
		"function": frames[0]["function"] if not frames.is_empty() else function,
		"script_backtrace": frames,
	}
	_mutex.lock()
	_ring.append(rec)
	if _ring.size() > CAPACITY:
		_ring.pop_front()
	_version += 1
	_mutex.unlock()


## Most recent `limit` records, oldest first.
func recent(limit := 20) -> Array:
	_mutex.lock()
	var out := _ring.slice(max(0, _ring.size() - limit)).duplicate(true)
	_mutex.unlock()
	return out


func version() -> int:
	_mutex.lock()
	var v := _version
	_mutex.unlock()
	return v

@tool
extends Logger
## M0 probe: captures engine log output via OS.add_logger.
## Loaded dynamically so a signature mismatch only fails this test, not the plugin.
## Logger callbacks may run on any thread, hence the mutex.

var _mutex := Mutex.new()
var messages: Array = []
var errors: Array = []


func _log_message(message: String, error: bool) -> void:
	_mutex.lock()
	messages.append({"message": message, "error": error})
	_mutex.unlock()


func _log_error(function: String, file: String, line: int, code: String, rationale: String,
		editor_notify: bool, error_type: int, script_backtraces: Array[ScriptBacktrace]) -> void:
	_mutex.lock()
	errors.append({"function": function, "file": file, "line": line, "code": code,
		"rationale": rationale, "error_type": error_type, "backtraces": script_backtraces.size()})
	_mutex.unlock()


func snapshot() -> Dictionary:
	_mutex.lock()
	var r := {"messages": messages.duplicate(true), "errors": errors.duplicate(true)}
	_mutex.unlock()
	return r

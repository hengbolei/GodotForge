@tool
extends EditorDebuggerPlugin
## DebuggerBridge (M6, G6-1; GODOT.md 4.1): the editor's end of the channel to the probe in the running game.
## Every debug run started from the editor - the developer's own F5 too - becomes a "run" with an id; its start,
## the probe's hello and its end are reported (run_changed -> plugin -> game.state to the Runtime). Requests to the
## probe ("godotforge:<name>" + one Dictionary, schemas/v2/probe.json) are matched to replies by id; large payloads
## (screenshots) arrive as chunks before the reply.
const UI := preload("res://addons/godotforge/ui.gd")

signal run_changed(params: Dictionary)

const PREFIX := "godotforge"
const ProbeControl := preload("res://addons/godotforge/probe_control.gd")

var plugin: EditorPlugin
var run: Dictionary = {}              # the current run: run_id, session, state, started_by, scene, probe, session_id
var _expect_ai = null                 # {"session_id": ...} while game.run waits for the run it started
var _pending: Dictionary = {}         # request id -> {"reply": Dictionary or null, "chunks": Array}
var _seq := 0


func _init(p: EditorPlugin) -> void:
	plugin = p


func _has_capture(capture: String) -> bool:
	return capture == PREFIX


func _setup_session(session_id: int) -> void:
	var s := get_session(session_id)
	s.started.connect(_on_started.bind(session_id))
	s.stopped.connect(_on_stopped.bind(session_id))


func _capture(message: String, data: Array, session_id: int) -> bool:
	var name := message.trim_prefix(PREFIX + ":")
	var d: Dictionary = data[0] if data.size() > 0 and typeof(data[0]) == TYPE_DICTIONARY else {}
	match name:
		"hello":
			if not run.is_empty() and run["session"] == session_id:
				run["probe"] = "connected"
				run["state"] = "running"
				if str(d.get("scene", "")) != "":
					run["scene"] = str(d["scene"])
				_emit()
		"chunk":
			var p = _pending.get(int(d.get("id", -1)))
			if p != null:
				p["chunks"].append(Marshalls.base64_to_raw(str(d.get("data_base64", ""))))
		"reply":
			var p = _pending.get(int(d.get("id", -1)))
			if p != null:
				p["reply"] = d
	return true


func _on_started(session_id: int) -> void:
	var by := "developer"
	var sid := ""
	if _expect_ai != null:
		by = "ai"
		sid = str(_expect_ai.get("session_id", ""))
		_expect_ai = null
	run = {"run_id": "run-%s" % str(Time.get_ticks_usec()).right(10), "session": session_id, "state": "starting",
		"started_by": by, "scene": "", "probe": "absent", "temp_changes": 0}
	if not sid.is_empty():
		run["session_id"] = sid
	if not ProbeControl.installed():
		run["state"] = "running"          # no probe: nothing more to wait for
	_emit()
	if ProbeControl.installed():
		# the probe says hello within a few frames; if it never does, report the run as running without it
		await plugin.get_tree().create_timer(8.0).timeout
		if not run.is_empty() and run["session"] == session_id and run["state"] == "starting":
			run["state"] = "running"
			_emit()


func _on_stopped(session_id: int) -> void:
	if run.is_empty() or run["session"] != session_id:
		return
	run["state"] = "stopped"
	for id in _pending:
		if _pending[id]["reply"] == null:
			_pending[id]["reply"] = {"id": id, "ok": false, "error": UI.t("游戏已经停止")}
	_emit()
	run = {}


func _emit() -> void:
	var p := {"run_id": run["run_id"], "state": run["state"], "started_by": run["started_by"], "probe": run["probe"],
		"scene": run["scene"], "temp_changes": int(run.get("temp_changes", 0))}
	if run.has("session_id"):
		p["session_id"] = run["session_id"]
	run_changed.emit(p)


func running() -> bool:
	return not run.is_empty() and run["state"] in ["starting", "running"]


func probe_connected() -> bool:
	return running() and run["probe"] == "connected"


## game.run is about to start a run: the next session that starts is the AI's.
func expect_ai_run(session_id: String) -> void:
	_expect_ai = {"session_id": session_id}


func cancel_expect() -> void:
	_expect_ai = null


## One request to the probe; returns its reply ({ok, result | error}), with "png" when chunks came first.
func request(name: String, req: Dictionary, timeout_s := 10.0) -> Dictionary:
	if not running():
		return {"ok": false, "error": UI.t("没有正在运行的游戏")}
	if run["probe"] != "connected":
		return {"ok": false, "error": UI.t("运行中的游戏里没有 GodotForge 探针（在 Dock 中安装后重新运行）")}
	_seq += 1
	var id := _seq
	req["id"] = id
	_pending[id] = {"reply": null, "chunks": []}
	get_session(run["session"]).send_message("%s:%s" % [PREFIX, name], [req])
	var t0 := Time.get_ticks_msec()
	while _pending[id]["reply"] == null and Time.get_ticks_msec() - t0 < int(timeout_s * 1000.0):
		await plugin.get_tree().process_frame
	var p: Dictionary = _pending[id]
	_pending.erase(id)
	if p["reply"] == null:
		return {"ok": false, "error": UI.t("探针没有在 %d 秒内回复") % int(timeout_s)}
	var r: Dictionary = p["reply"]
	if not p["chunks"].is_empty():
		var all := PackedByteArray()
		for c in p["chunks"]:
			all.append_array(c)
		r["png"] = all
	if r.get("ok", false) and name == "set_temp":
		run["temp_changes"] = int(run.get("temp_changes", 0)) + 1
	elif r.get("ok", false) and name == "revert_temp":
		run["temp_changes"] = maxi(0, int(run.get("temp_changes", 0)) - r.get("result", {}).get("reverted", []).size())
	return r

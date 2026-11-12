@tool
extends RefCounted
## S-01 helpers for the Dock tests: make the editor capture a genuine script error, then drive
## "pick the error, ask why" through the Dock. The probe script is written at test time
## (res://scripts/m1_s01_probe.gd, git-ignored) so the project never ships a broken script.

const PROBE_PATH := "res://scripts/m1_s01_probe.gd"
const PROBE := """@tool
extends RefCounted
## S-01 probe: a typo in a node name leaves `player` null.


func hit_player(main: Node) -> void:
	var player = main.get_node_or_null("Plyer")
	player.take_damage(1)
"""
const ERROR_LINE := 8


## Runs the probe once; the engine logs "Invalid call ... in base 'Nil'" from PROBE_PATH:ERROR_LINE.
static func trigger_error() -> void:
	var f := FileAccess.open(PROBE_PATH, FileAccess.WRITE)
	f.store_string(PROBE)
	f.close()
	var script: GDScript = ResourceLoader.load(PROBE_PATH, "", ResourceLoader.CACHE_MODE_IGNORE)
	var main := Node.new()
	main.name = "Main"
	var player := Node.new()
	player.name = "Player"
	main.add_child(player)
	script.new().hit_player(main)
	main.free()


## Index of the probe's error in the Dock's picker (newest first), or -1.
static func find_error(plugin) -> int:
	for i in plugin._shown_errors.size():
		var e: Dictionary = plugin._shown_errors[i]
		if str(e.get("file", "")) == PROBE_PATH and int(e.get("line", 0)) == ERROR_LINE:
			return i
	return -1


static func remove_probe() -> void:
	DirAccess.remove_absolute(ProjectSettings.globalize_path(PROBE_PATH))
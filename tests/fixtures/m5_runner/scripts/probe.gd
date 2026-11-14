extends Node
## Reads input the other ways games do, and the autoload and the seeded RNG.

var unhandled_keys := 0
var space_down_ticks := 0
var autoload_ok := false
var roll := 0
var ticks := 0


func _ready() -> void:
	autoload_ok = get_node_or_null("/root/GameState") != null
	roll = randi() % 1000000


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo:
		unhandled_keys += 1


func _physics_process(_delta: float) -> void:
	ticks += 1
	if Input.is_key_pressed(KEY_SPACE):
		space_down_ticks += 1

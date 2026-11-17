extends CharacterBody2D
## S-06 reference solution: the WASD square. Speed in pixels per second, set in the Inspector.

@export var speed := 300.0


func _physics_process(_delta: float) -> void:
	var direction := Input.get_vector("move_left", "move_right", "move_up", "move_down")
	velocity = direction * speed
	move_and_slide()

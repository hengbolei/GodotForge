extends CharacterBody2D
## M6 feel fixture: a jump that feels heavy - a small launch speed against a strong gravity
## (peak about 20 pixels, back on the ground after about a quarter of a second).

@export var jump_velocity := -320.0
@export var gravity := 2600.0


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y += gravity * delta
	if Input.is_action_just_pressed("ui_accept") and is_on_floor():
		velocity.y = jump_velocity
	move_and_slide()

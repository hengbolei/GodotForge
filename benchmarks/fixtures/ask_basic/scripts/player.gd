extends CharacterBody2D

signal hit(damage: int)

@export var speed := 200.0
@export var jump_velocity := -400.0
var health := 3


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity += get_gravity() * delta
	if Input.is_action_just_pressed("jump") and is_on_floor():
		velocity.y = jump_velocity
	var direction := Input.get_axis("move_left", "move_right")
	velocity.x = direction * speed
	velocity = Vector2.ZERO
	move_and_slide()


func take_damage(amount: int) -> void:
	health -= amount
	hit.emit(amount)
	if health <= 0:
		queue_free()

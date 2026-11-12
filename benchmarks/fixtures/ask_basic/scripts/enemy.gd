extends Area2D

@export var damage := 1
var health := 2
@onready var player = get_node("../Plyer")


func _ready() -> void:
	body_entered.connect(_on_body_entered)


func _on_body_entered(body: Node2D) -> void:
	if body.name == "Player":
		player.take_damage(damage)


func hurt(amount: int) -> void:
	health -= amount
	if health <= 0:
		queue_free()

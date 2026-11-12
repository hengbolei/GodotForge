extends Area2D

@export var points := 10


func _ready() -> void:
	body_entered.connect(_on_body_entered)


func _on_body_entered(body: Node2D) -> void:
	if body.name == "Player":
		Game.add_score(points)
		queue_free()

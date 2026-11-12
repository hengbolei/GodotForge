extends CanvasLayer

@onready var score_label: Label = $ScoreLabel


func _ready() -> void:
	Game.score_changed.connect(_on_score_changed)
	_on_score_changed(Game.score)
	var unused := 0


func _on_score_changed(value: int) -> void:
	score_label.text = "分数：%d" % value

extends CharacterBody2D
## 基础 2D 平台跳跃玩家：左右移动 + 跳跃，带土狼时间与跳跃缓冲。

const SPEED := 220.0
const JUMP_VELOCITY := -420.0
const GRAVITY := 980.0
const COYOTE_TIME := 0.1
const JUMP_BUFFER_TIME := 0.1

var _coyote_timer := 0.0
var _jump_buffer_timer := 0.0


func _physics_process(delta: float) -> void:
	# 重力
	if not is_on_floor():
		velocity.y += GRAVITY * delta

	# 土狼时间：刚离开地面的一小段时间内仍可起跳
	if is_on_floor():
		_coyote_timer = COYOTE_TIME
	else:
		_coyote_timer = maxf(_coyote_timer - delta, 0.0)

	# 跳跃缓冲：落地前提前按下也能起跳
	if Input.is_action_just_pressed("jump"):
		_jump_buffer_timer = JUMP_BUFFER_TIME
	else:
		_jump_buffer_timer = maxf(_jump_buffer_timer - delta, 0.0)

	if _jump_buffer_timer > 0.0 and _coyote_timer > 0.0:
		velocity.y = JUMP_VELOCITY
		_jump_buffer_timer = 0.0
		_coyote_timer = 0.0

	# 左右移动
	var direction := Input.get_axis("move_left", "move_right")
	if is_zero_approx(direction):
		velocity.x = move_toward(velocity.x, 0.0, SPEED)
	else:
		velocity.x = direction * SPEED

	move_and_slide()

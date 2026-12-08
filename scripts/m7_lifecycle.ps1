# M7 exit criterion 3 in the real editor: disabling GodotForge leaves the editor as it was - no GodotForge node,
# right-click menu item, shortcut, line gutter or probe autoload - and enabling it again registers everything once.
# A separate test-only checker plugin (tests/fixtures/m7_lifecycle) runs the check, so it keeps running while
# GodotForge is disabled; it is copied into the dev project for the run and removed afterwards. No Runtime or model.
# editor/project.godot (and export_presets.cfg, if any) are restored byte for byte.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m7_lifecycle.ps1
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$m7 = Join-Path $root "docs\m7"
$work = Join-Path $editorDir ".godot\godotforge_test"
$report = Join-Path $m7 "lifecycle_report.json"
$checker = Join-Path $editorDir "addons\godotforge_lifecycle_check"
$life = Join-Path $editorDir "m7_life"
New-Item -ItemType Directory -Force $m7, $work | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

$projectGodot = Join-Path $editorDir "project.godot"
$projectBytes = [System.IO.File]::ReadAllBytes($projectGodot)
$presets = Join-Path $editorDir "export_presets.cfg"
$presetsBytes = if (Test-Path $presets) { [System.IO.File]::ReadAllBytes($presets) } else { $null }
$ed = $null
try {
    Remove-Item $checker, $life -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force $checker, $life | Out-Null
    Copy-Item (Join-Path $root "tests\fixtures\m7_lifecycle\*") $checker
    $u = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText((Join-Path $life "main.tscn"), "[gd_scene format=3]`n`n[node name=`"Main`" type=`"Node2D`"]`n`n[node name=`"Player`" type=`"Sprite2D`" parent=`".`"]`nposition = Vector2(5, 6)`n", $u)
    [System.IO.File]::WriteAllText((Join-Path $life "mover.gd"), "extends Node2D`n`nvar speed := 200.0`n`n`nfunc _process(delta: float) -> void:`n`tposition.x += speed * delta`n", $u)
    # GodotForge starts disabled; only the checker is enabled (it enables and disables GodotForge itself)
    $text = [System.Text.Encoding]::UTF8.GetString($projectBytes)
    $line = 'enabled=PackedStringArray("res://addons/godotforge/plugin.cfg")'
    if (-not $text.Contains($line)) { throw "editor/project.godot: unexpected [editor_plugins] line" }
    [System.IO.File]::WriteAllText($projectGodot, $text.Replace($line, 'enabled=PackedStringArray("res://addons/godotforge_lifecycle_check/plugin.cfg")'), $u)

    $env:GODOTFORGE_INSTANCE = "m7life"      # an external Runtime that never comes: GodotForge does not launch one
    $ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList "--headless", "--editor", "--path", "`"$($editorDir)`"" -PassThru `
        -RedirectStandardOutput (Join-Path $work "m7life_stdout.log") -RedirectStandardError (Join-Path $work "m7life_stderr.log")
    $null = $ed.Handle
    if (-not $ed.WaitForExit(240000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($ed -and -not $ed.HasExited) { $ed.Kill() }
    [System.IO.File]::WriteAllBytes($projectGodot, $projectBytes)
    if ($null -ne $presetsBytes) { [System.IO.File]::WriteAllBytes($presets, $presetsBytes) } else { Remove-Item $presets -ErrorAction SilentlyContinue }
    Remove-Item $checker, $life -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "m7life_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }

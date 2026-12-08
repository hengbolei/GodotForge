# README screenshots (M10): one real task in Plan mode on DeepSeek, in the sample project, in a windowed editor
# (editor/addons/godotforge/m10/readme_shots.gd drives it and saves the whole window at every card that waits).
#
# PAID: the task goes to DeepSeek (a few cents). Needs DEEPSEEK_API_KEY (user environment variable or the credential
# store); it is read into this process only.
#
# Nothing of the developer's own setup is touched or shown:
#   - a copy of Godot in self-contained mode (a _sc_ file: its own editor settings, in the language asked for);
#   - the sample project copied to a neutral folder (C:\Users\Public\GodotForgeDemo), with the repository's plugin;
#   - the Runtime from the repository with a throw-away data folder (the egress confirmation is clicked there).
# Pictures: docs/readme/<lang>/raw/ (full 1600x900 window). Which ones the README uses is picked by hand.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/readme_shots.ps1 [-Lang en|zh]
# -Dry: free layout check, one picture of the editor before any task is sent.
param([ValidateSet("en", "zh")][string]$Lang = "en", [switch]$Dry)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$demo = "C:\Users\Public\GodotForgeDemo"
$godotDir = Join-Path $demo "godot"
$project = Join-Path $demo "GodotForge Sample"
$data = Join-Path $demo "data"
$shots = Join-Path $root "docs\readme\$Lang\raw"
$instance = "readme$Lang"

foreach ($d in $project, $data) { if (Test-Path $d) { Remove-Item $d -Recurse -Force } }
if (Test-Path $shots) { Remove-Item $shots -Recurse -Force }
New-Item -ItemType Directory -Force $godotDir, $project, $data, $shots | Out-Null

# Godot, self-contained, with the editor in the language of the pictures
$exe = Join-Path $godotDir "Godot_v4.7.2-stable_win64.exe"
if (-not (Test-Path $exe)) { Copy-Item (Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64.exe") $exe }
Set-Content (Join-Path $godotDir "_sc_") "" -Encoding ascii
$ed = Join-Path $godotDir "editor_data"
if (Test-Path $ed) { Remove-Item $ed -Recurse -Force }
New-Item -ItemType Directory -Force $ed | Out-Null
$editorLang = if ($Lang -eq "zh") { "zh_Hans" } else { "en" }   # Godot 4.7 names its Chinese editor translation zh_Hans
$settings = "[gd_resource type=`"EditorSettings`" format=3]`n`n[resource]`ninterface/editor/localization/editor_language = `"$editorLang`"`ninterface/editor/display_scale = 2`ngodotforge/interface/language = `"$Lang`"`n"
[IO.File]::WriteAllText((Join-Path $ed "editor_settings-4.7.tres"), $settings, (New-Object Text.UTF8Encoding $false))

# the sample project, with the plugin enabled
Get-ChildItem (Join-Path $root "benchmarks\fixtures\ask_basic") | Where-Object { $_.Name -ne ".godot" } | Copy-Item -Destination $project -Recurse
$pg = (Get-Content (Join-Path $project "project.godot") -Raw -Encoding UTF8) -replace 'config/name="[^"]*"', 'config/name="GodotForge Sample"'
$pg += "`n[editor_plugins]`n`nenabled=PackedStringArray(`"res://addons/godotforge/plugin.cfg`")`n"
[IO.File]::WriteAllText((Join-Path $project "project.godot"), $pg, (New-Object Text.UTF8Encoding $false))
# the eval fixture carries deliberate bugs for other tests; the demo copy is a clean game
function Set-Demo([string]$rel, [string]$from, [string]$to) {
    $f = Join-Path $project $rel
    $t = [IO.File]::ReadAllText($f, [Text.Encoding]::UTF8).Replace($from, $to)
    [IO.File]::WriteAllText($f, $t, (New-Object Text.UTF8Encoding $false))
}
Set-Demo "scripts\player.gd" "`tvelocity = Vector2.ZERO`n" ""
Set-Demo "scripts\enemy.gd" "../Plyer" "../Player"
if ($Lang -eq "en") {
    $score = "$([char]0x5206)$([char]0x6570)$([char]0xFF1A)"   # the Chinese score label
    Set-Demo "scenes\hud.tscn" "${score}0" "Score: 0"
    Set-Demo "scripts\hud.gd" "${score}%d" "Score: %d"
}
New-Item -ItemType Directory -Force (Join-Path $project "addons") | Out-Null
Copy-Item (Join-Path $root "editor\addons\godotforge") (Join-Path $project "addons") -Recurse
# first open: import the assets (headless, so the window opens on a ready project)
$ErrorActionPreference = "Continue"   # Godot's warnings on stderr are not failures
& (Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe") --headless --editor --quit --path $project 2>&1 | Out-Null
$ErrorActionPreference = "Stop"

if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
$rt = $null; $edp = $null
try {
    $env:GODOTFORGE_DATA_DIR = $data
    $env:GODOTFORGE_DEFAULT_PROVIDER = "deepseek"
    $rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
        -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
        -RedirectStandardError (Join-Path $data "runtime_stderr.log") -RedirectStandardOutput (Join-Path $data "runtime_stdout.log")
    $disc = Join-Path $data "runtime\$instance.json"
    $deadline = (Get-Date).AddSeconds(20)
    while (-not (Test-Path $disc)) {
        if ((Get-Date) -gt $deadline) { throw "the Runtime did not start" }
        Start-Sleep -Milliseconds 200
    }
    $env:GODOTFORGE_INSTANCE = $instance
    $env:GODOTFORGE_LANGUAGE = $Lang
    $env:GODOTFORGE_README_SHOTS = $Lang
    $env:GODOTFORGE_SHOTS_DIR = $shots
    $env:GODOTFORGE_REPORT_DIR = $shots
    $env:GODOTFORGE_README_DRY = if ($Dry) { "1" } else { "" }
    $edp = Start-Process -FilePath $exe -ArgumentList "--editor","--path","`"$project`"" -PassThru `
        -RedirectStandardOutput (Join-Path $data "editor_stdout.log") -RedirectStandardError (Join-Path $data "editor_stderr.log")
    $null = $edp.Handle
    if (-not $edp.WaitForExit(1200000)) { $edp.Kill(); Write-Host "editor TIMEOUT" }
} finally {
    if ($edp -and -not $edp.HasExited) { $edp.Kill() }
    if ($rt -and -not $rt.HasExited) { $rt.Kill() }
}
$report = Join-Path $shots "readme_shots_$Lang.json"
if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $data "editor_stdout.log") -Tail 30; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
$r.log | ForEach-Object { Write-Host "  $_" }
Write-Host ("state: {0}; {1} pictures in {2}" -f $r.state, $r.shots.Count, $shots)
if ($r.ok) { exit 0 } else { exit 1 }

# M1 Dock test (G1-4): the real editor's Dock against a Runtime driven by the Fake Provider.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m1_dock.ps1 [-Gui]
#   -Gui  run the windowed editor (also saves docs/m1/dock_screenshot.png); default is headless.
param([switch]$Gui, [switch]$NoExtension)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m1 = Join-Path $root "docs\m1"
$work = Join-Path $editorDir ".godot\godotforge_test"
$instance = "docktest"
$disc = Join-Path $env:LOCALAPPDATA "GodotForge\runtime\$instance.json"
$report = Join-Path $m1 ("dock_report" + $(if ($NoExtension) { "_noext" } else { "" }) + $(if ($Gui) { "_gui" } else { "" }) + ".json")
# -NoExtension: the plugin behaves as if the EditorHost GDExtension had failed to load (G1-1)
if ($NoExtension) { $env:GODOTFORGE_TEST_NO_EXTENSION = "1" } else { Remove-Item Env:GODOTFORGE_TEST_NO_EXTENSION -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force $m1, $work | Out-Null
foreach ($f in @($report, $disc)) { if (Test-Path $f) { Remove-Item $f } }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

# What the "model" says (tests/fixtures/m1_dock_fake_script.json): one question with a tool call,
# then a long answer that the test cancels. Kept out of this file: PowerShell 5.1 reads BOM-less scripts as ANSI.
$fakeFile = Join-Path $root "tests\fixtures\m1_dock_fake_script.json"

# Runtime-only environment (this script's process and its children).
$env:GODOTFORGE_FAKE_SCRIPT = $fakeFile
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:DEEPSEEK_API_KEY = "sk-dock-test-placeholder-not-a-real-key"   # makes DeepSeek selectable
$env:DEEPSEEK_BASE_URL = "http://127.0.0.1:9"   # and any call to it fails locally: nothing leaves this machine
$env:GODOTFORGE_RECORD = Join-Path $root "tests\contract\recordings\m1_dock.jsonl"
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "runtime_stdout.log")
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_DOCK = "1"
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "editor_stdout.log") -RedirectStandardError (Join-Path $work "editor_stderr.log")
if (-not $ed.WaitForExit(120000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill() }

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "editor_stdout.log") -Tail 30; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) {
    Write-Host ("[{0}] {1} {2}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name, $(if ($null -ne $c.detail) { "($($c.detail))" } else { "" }))
}
Write-Host ("overall: {0} ({1})" -f $(if ($r.ok) { "PASS" } else { "FAIL" }), $r.display)
if ($r.ok) { exit 0 } else { exit 1 }

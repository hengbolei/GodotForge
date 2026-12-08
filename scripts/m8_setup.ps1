# M8 first-run wizard in the real editor (m8/setup_tests.gd): pick a service, save / delete an API key, the local
# endpoint (loopback only), the egress choice, finish and reopen. The Runtime is real; keys go to its in-process
# test store (GODOTFORGE_CREDENTIAL_STORE=memory), never to this machine's Credential Manager, and the key is a
# made-up value. Afterwards the recording, the Runtime's data directory and both programs' output are searched for it.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/m8_setup.ps1 [-Gui]
param([switch]$Gui)
$ErrorActionPreference = "Stop"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$editorDir = if ($env:GODOTFORGE_TEST_PROJECT) { $env:GODOTFORGE_TEST_PROJECT } else { Join-Path $root "editor" }   # ci.ps1 runs suites side by side, each lane on its own copy of the project
$exe = if ($Gui) { "Godot_v4.7.2-stable_win64.exe" } else { "Godot_v4.7.2-stable_win64_console.exe" }
$godot = Join-Path $root "engine\bin\$exe"
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$m8 = Join-Path $root "docs\m8"
$work = Join-Path $editorDir ".godot\godotforge_test"
$instance = "m8setup"
$data = Join-Path $env:TEMP ("gf_m8setup_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$report = Join-Path $m8 $(if ($Gui) { "setup_report_gui.json" } else { "setup_report.json" })
$key = "fake-wizard-key-0123456789abcdef"
$rec = Join-Path $root "tests\contract\recordings\m8_setup.jsonl"
New-Item -ItemType Directory -Force $m8, $work, $data | Out-Null
if (Test-Path $report) { Remove-Item $report }
Remove-Item (Join-Path $editorDir ".godot\editor\editor_layout.cfg") -ErrorAction SilentlyContinue

# this process only: no real key reaches the test Runtime, and the wizard starts from "no key"
Remove-Item Env:DEEPSEEK_API_KEY, Env:ANTHROPIC_API_KEY, Env:GODOTFORGE_LOCAL_BASE_URL, Env:GODOTFORGE_LOCAL_MODEL -ErrorAction SilentlyContinue
$env:GODOTFORGE_CREDENTIAL_STORE = "memory"
$env:GODOTFORGE_DATA_DIR = $data
$env:GODOTFORGE_DEFAULT_PROVIDER = "fake"
$env:GODOTFORGE_FAKE_SCRIPT = Join-Path $root "tests\fixtures\m7_touch_fake_script.json"
$env:GODOTFORGE_RECORD = $rec
$rt = Start-Process -FilePath $py -ArgumentList "-m","godotforge_runtime","--mode","serve","--instance",$instance `
    -WorkingDirectory (Join-Path $root "runtime") -NoNewWindow -PassThru `
    -RedirectStandardError (Join-Path $work "m8_runtime_stderr.log") -RedirectStandardOutput (Join-Path $work "m8_runtime_stdout.log")
$disc = Join-Path $data "runtime\$instance.json"
$deadline = (Get-Date).AddSeconds(15)
while (-not (Test-Path $disc)) {
    if ((Get-Date) -gt $deadline) { $rt.Kill(); throw "runtime did not write discovery file" }
    Start-Sleep -Milliseconds 200
}

$env:GODOTFORGE_INSTANCE = $instance
$env:GODOTFORGE_TEST_M8_SETUP = "1"
$edArgs = @("--editor", "--path", "`"$($editorDir)`"")
if (-not $Gui) { $edArgs = @("--headless") + $edArgs }
$ed = Start-Process -FilePath $godot -NoNewWindow -ArgumentList $edArgs -PassThru `
    -RedirectStandardOutput (Join-Path $work "m8_stdout.log") -RedirectStandardError (Join-Path $work "m8_stderr.log")
$null = $ed.Handle
if (-not $ed.WaitForExit(180000)) { $ed.Kill(); Write-Host "editor TIMEOUT" }
if (-not $rt.HasExited) { $rt.Kill(); $rt.WaitForExit(5000) | Out-Null }

$leaks = @()
$files = @(Get-ChildItem $data -Recurse -File) + @(Get-ChildItem $work -Filter "m8_*.log")
if (Test-Path $rec) { $files += Get-Item $rec }
foreach ($f in $files) {
    if (Select-String -Path $f.FullName -SimpleMatch $key -Quiet) { $leaks += $f.Name }
}
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue

if (-not (Test-Path $report)) { Write-Host "NO REPORT"; Get-Content (Join-Path $work "m8_stderr.log") -Tail 20; exit 1 }
$r = Get-Content $report -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($c in $r.checks) { Write-Host ("[{0}] {1}" -f $(if ($c.ok) { "PASS" } else { "FAIL" }), $c.name) }
$clean = $leaks.Count -eq 0
Write-Host ("[{0}] the key is in no recording, log or data file ({1} files searched) {2}" -f $(if ($clean) { "PASS" } else { "FAIL" }), $files.Count, ($leaks -join ", "))
$ok = $r.ok -and $clean
Write-Host ("overall: {0} ({1})" -f $(if ($ok) { "PASS" } else { "FAIL" }), $r.display)
if ($ok) { exit 0 } else { exit 1 }

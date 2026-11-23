# Local CI (ROADMAP P1-1). The same script is meant to run on a hosted CI once there is a remote.
#
# Layers (DESIGN 12 / PERIPHERALS P2):
#   fast    no model, no editor: Rust unit tests and the GDExtension build (first: some Python tests load
#           the installed library), Python unit + contract tests, GDScript static check
#   editor  pinned Godot 4.7.2, headless: round trip, lifecycle, editor behaviour, Dock; then the
#           contract tests again, on the traffic those runs just recorded (both sides of the protocol);
#           M5: the authorization and validation cards (validation runs the pinned Godot on a copy);
#           M5 validation eval: S-06 right / wrong variants and A-08 injected errors (no model);
#           M6: the debug probe and real debug runs, the runtime panel; the feel flow with the Fake Provider;
#           M7: GodotForge in the scene tree / FileSystem / Inspector / code right-click menus (Fake Provider);
#           disabling GodotForge leaves the editor as it was (a separate checker plugin);
#           M8: the first-run wizard (keys in the Runtime's in-process test store, searched for afterwards); the Dock
#           layout (every button reachable at narrow / medium / wide sizes, the waiting card above the input, keys)
#   models  real models, only with -Models (costs money / needs a local GPU): ask eval set v1, suggest
#           eval set v1, execute eval v2 and the M0 execute eval on DeepSeek, live S-01 (ask) and S-02
#           (suggest) in the editor (DeepSeek, then local if configured), live S-03 / S-04 (execute, DeepSeek),
#           M4 A-10 (egress deny under two network monitors) and the budget stop (DeepSeek), M5 live S-06
#           (execute with functional tests, validation, CP-REPAIR; judged by the canonical S-06 tests, DeepSeek),
#           M6 feel problem (curves, temporary tuning, reviewed write-back; judged by measuring the jump, DeepSeek),
#           M7 tasks started only from touchpoints (scene tree explain, code fix reviewed and undone, DeepSeek)
# After every layer: a secret scan of logs, recordings and reports for the real API keys.
#
# Usage: powershell -ExecutionPolicy Bypass -File scripts/ci.ps1 [-Layer fast|editor|all] [-Models]
# Exit code 0 only if every step passed. Editor runs refresh committed test artifacts
# (docs/m0, docs/m1 reports and tests/contract/recordings); review them before committing.
param([ValidateSet("fast", "editor", "all")][string]$Layer = "all", [switch]$Models)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
$steps = New-Object System.Collections.ArrayList
$started = Get-Date

function Step([string]$name, [scriptblock]$body) {
    Write-Host ""
    Write-Host "=== $name" -ForegroundColor Cyan
    $t0 = Get-Date
    $out = & $body 2>&1
    $code = $LASTEXITCODE
    $ok = ($code -eq 0)
    $out | Select-Object -Last 12 | ForEach-Object { Write-Host "    $_" }
    $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
    [void]$steps.Add([pscustomobject]@{ step = $name; ok = $ok; seconds = $secs })
    Write-Host ("--- {0} ({1}s)" -f $(if ($ok) { "PASS" } else { "FAIL (exit $code)" }), $secs) -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}

function SecretScan([string]$label) {
    Step "secret scan ($label)" {
        $keys = @()
        foreach ($n in "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY") {
            foreach ($scope in "Process", "User") {
                $v = [Environment]::GetEnvironmentVariable($n, $scope)
                if ($v -and $v.Length -ge 8 -and $v -notlike "sk-*placeholder*") { $keys += $v }
            }
        }
        $paths = @(
            (Join-Path $root "tests\contract\recordings"), (Join-Path $root "benchmarks\reports"),
            (Join-Path $root "docs"), (Join-Path $env:LOCALAPPDATA "GodotForge\logs"),
            (Join-Path $root "editor\.godot\godotforge_test")
        ) | Where-Object { Test-Path $_ }
        $files = Get-ChildItem $paths -Recurse -File -Include *.jsonl, *.json, *.log, *.md -ErrorAction SilentlyContinue
        $hits = 0
        foreach ($k in ($keys | Select-Object -Unique)) {
            $hits += @($files | Select-String -SimpleMatch $k -List).Count
        }
        # the per-run session token never appears unredacted in recordings
        $tokens = @(Get-ChildItem (Join-Path $root "tests\contract\recordings") -Filter *.jsonl |
            Select-String -Pattern '"token": "(?!<redacted)' -List).Count
        Write-Output ("checked {0} files against {1} key(s): {2} hit(s); unredacted tokens: {3}" -f $files.Count, ($keys | Select-Object -Unique).Count, $hits, $tokens)
        if ($hits -eq 0 -and $tokens -eq 0) { $global:LASTEXITCODE = 0 } else { $global:LASTEXITCODE = 1 }
    }
}

# ---- fast ---------------------------------------------------------------------------
if ($Layer -in "fast", "all") {
    # EditorHost is built and installed first: Python tests that open real Godot with the plugin (the export
    # check) copy the installed library, so testing before the build would test the previous one.
    Step "rust: EditorHost unit tests" { Push-Location (Join-Path $root "editor_host"); cargo test --release -q; $c = $LASTEXITCODE; Pop-Location; $global:LASTEXITCODE = $c }
    Step "rust: build EditorHost and install into the dev project" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\build_editor_host.ps1") }
    Step "release: build the plugin package and load it in a new project" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\build_release.ps1") }
    Step "python: unit + contract tests" { & $py -m pytest (Join-Path $root "tests") -q -p no:cacheprovider }
    # --check-only parses each file with the project's class names; it does not load autoloads,
    # which the plugin does not use. It catches the type-inference error that once stopped the
    # whole plugin from loading (M1 step 7).
    Step "gdscript: static check (godot --check-only)" {
        $files = Get-ChildItem (Join-Path $root "editor\addons\godotforge") -Recurse -Filter *.gd
        $bad = 0
        foreach ($f in $files) {
            $res = "res://" + $f.FullName.Substring((Join-Path $root "editor").Length + 1).Replace("\", "/")
            $o = & $godot --headless --path (Join-Path $root "editor") --check-only --script $res 2>&1 | Out-String
            if ($LASTEXITCODE -ne 0) { $bad++; Write-Output "FAIL $res"; ($o -split "`n" | Select-String "SCRIPT ERROR|Parse Error" | Select-Object -First 3) | ForEach-Object { Write-Output "  $_" } }
        }
        Write-Output ("{0} scripts checked, {1} with errors" -f $files.Count, $bad)
        $global:LASTEXITCODE = [int]($bad -gt 0)
    }
    Step "eval fixture: opens in Godot without script errors" {
        # Opened in the editor rather than --check-only: --check-only does not register the
        # project's autoloads, so scripts using them (Game) would fail falsely.
        $fix = Join-Path $root "benchmarks\fixtures\ask_basic"
        $o = & $godot --headless --editor --quit --path $fix 2>&1 | Out-String
        Get-ChildItem $fix -Recurse -Filter *.uid | Remove-Item
        $errs = @($o -split "`n" | Select-String "SCRIPT ERROR|Parse Error|Compile Error")
        $errs | Select-Object -First 5 | ForEach-Object { Write-Output "  $_" }
        Write-Output "$($errs.Count) script errors"
        $global:LASTEXITCODE = [int]($errs.Count -gt 0)
    }
    SecretScan "fast"
}

# ---- editor -------------------------------------------------------------------------
if ($Layer -in "editor", "all") {
    foreach ($s in "m0_roundtrip", "m1_lifecycle", "m0_behavior", "m1_dock", "m2_edit", "m2_review", "m3_execute", "m3_restart", "m5_validation", "m6_runtime", "m6_feel", "m7_touchpoints", "m7_lifecycle", "m8_setup", "m8_ui", "m8_levels", "m9_mcp", "m9_index") {
        Step "editor: $s" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\$s.ps1") }
    }
    Step "editor: m1_dock without the EditorHost extension (degraded)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m1_dock.ps1") -NoExtension }
    Step "m5: S-06 / A-08 validation eval (pinned Godot, no model)" { & $py (Join-Path $root "benchmarks\evaluator\run_validation.py") --report (Join-Path $root "docs\m5\validation_eval.json") }
    Step "editor: behaviour report has no failed check" {
        $n = (Get-Content (Join-Path $root "docs\m0\behavior_report.json") -Raw | Select-String -AllMatches '": false').Matches.Count
        Write-Output "$n failed checks"
        $global:LASTEXITCODE = [int]($n -gt 0)
    }
    Step "contract: fresh recordings from both sides" { & $py -m pytest (Join-Path $root "tests\contract") -q -p no:cacheprovider }
    SecretScan "editor"
}

# ---- models -------------------------------------------------------------------------
if ($Models) {
    if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable("DEEPSEEK_API_KEY", "User") }
    Step "models: ask eval v1 on DeepSeek" { & $py (Join-Path $root "benchmarks\evaluator\run_ask.py") --provider deepseek --record (Join-Path $root "tests\contract\recordings\ask_v1_deepseek.jsonl") }
    Step "models: suggest eval v1 on DeepSeek (graded by Godot's language server)" { & $py (Join-Path $root "benchmarks\evaluator\run_suggest.py") --provider deepseek --record (Join-Path $root "tests\contract\recordings\suggest_v1_deepseek.jsonl") }
    Step "models: execute eval v2 on DeepSeek (ask rates; pass >= 60%)" { & $py (Join-Path $root "benchmarks\evaluator\run_execute.py") --provider deepseek --min-pass 0.6 --record (Join-Path $root "tests\contract\recordings\execute_v2_deepseek.jsonl") }
    Step "models: execute eval (M0 tasks) on DeepSeek" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m0_eval.ps1") -Repeat 1 }
    $local = ($env:GODOTFORGE_LLAMA_SERVER -or [Environment]::GetEnvironmentVariable("GODOTFORGE_LLAMA_SERVER", "User"))
    $providers = if ($local) { "deepseek,local" } else { "deepseek" }
    Step "models: live S-01 in the editor ($providers)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m1_s01.ps1") -Providers $providers }
    Step "models: live S-02 in the editor, suggest mode ($providers)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m2_s02.ps1") -Providers $providers }
    Step "models: live S-03 / S-04 in the editor, execute mode (deepseek)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m3_s03.ps1") -Provider deepseek }
    Step "models: A-10 egress deny under network monitoring, budget stop (deepseek)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m4_a10.ps1") }
    Step "models: M6 feel problem in the editor, curves and reviewed write-back (deepseek)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m6_feel.ps1") -Provider deepseek }
    Step "models: live S-06 in the editor, execute with validation (deepseek)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m5_s06.ps1") -Provider deepseek }
    Step "models: M7 tasks from touchpoints in the editor (deepseek)" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\m7_live.ps1") -Provider deepseek }
    Step "contract: model traffic" { & $py -m pytest (Join-Path $root "tests\contract") -q -p no:cacheprovider }
    SecretScan "models"
}

# ---- summary ------------------------------------------------------------------------
$failed = @($steps | Where-Object { -not $_.ok })
Write-Host ""
Write-Host "=== summary ($([math]::Round(((Get-Date) - $started).TotalMinutes, 1)) min)"
foreach ($s in $steps) { Write-Host ("[{0}] {1} ({2}s)" -f $(if ($s.ok) { "PASS" } else { "FAIL" }), $s.step, $s.seconds) }
$ciDir = Join-Path $root ".ci"
New-Item -ItemType Directory -Force $ciDir | Out-Null
[pscustomobject]@{ layer = $Layer; models = [bool]$Models; ok = ($failed.Count -eq 0); steps = $steps; finished = (Get-Date).ToString("s") } |
    ConvertTo-Json -Depth 4 | Set-Content (Join-Path $ciDir "last_run.json") -Encoding UTF8
if ($failed.Count -eq 0) { Write-Host "CI: PASS" -ForegroundColor Green; exit 0 }
Write-Host "CI: FAIL ($($failed.Count) step(s))" -ForegroundColor Red
exit 1

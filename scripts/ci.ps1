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
# Speed (fast + editor, about 17-19 min one step after another before): the release build, the Python tests, the
# M5 validation eval and three lanes of editor suites run side by side (see "side by side" below); each parallel step's
# full output is in .ci/logs/.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/ci.ps1 [-Layer fast|editor|all] [-Models]
# Exit code 0 only if every step passed. Editor runs refresh committed test artifacts
# (docs/m0, docs/m1 reports and tests/contract/recordings); review them before committing.
# -Core: also run scripts/ci_core.py (the cross-platform core driver used on Linux / macOS, M9) after the editor layer,
# its suites only, so that it keeps working where it is not the main CI.
param([ValidateSet("fast", "editor", "all")][string]$Layer = "all", [switch]$Models, [switch]$Core)
$ErrorActionPreference = "Continue"
if (-not $env:GODOTFORGE_LANGUAGE) { $env:GODOTFORGE_LANGUAGE = "zh" }   # the suites check the Chinese interface
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
# Godot keeps its editor settings in %APPDATA%\Godot, shared by every editor on this machine - the developer's own
# included. CI gets its own (each editor lane another one, scripts/ci_lane.ps1): a suite that selects a provider or
# finishes the setup wizard must change neither the developer's settings nor another lane's run (M10: m8_setup
# selected DeepSeek in the shared file while m7_touchpoints was running in another lane).
$env:APPDATA = Join-Path $root ".ci\appdata\main"
Remove-Item $env:APPDATA -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $env:APPDATA | Out-Null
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
            (Join-Path $root "editor\.godot\godotforge_test"), (Join-Path $root "editor_ci2\.godot\godotforge_test"),
            (Join-Path $root "editor_ci3\.godot\godotforge_test"), (Join-Path $root ".ci\logs")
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

# ---- side by side --------------------------------------------------------------------
# The long steps run in parallel (each with its output in a log file, not a pipe): the release build, the Python tests
# (scripts/ci_pytest.py, a pool of pytest processes), the M5 validation eval, and the editor suites in three lanes
# (scripts/ci_lane.ps1), each lane on its own copy of the dev project next to editor/ (the suites find the repo by
# res://../). The suites that start the game under the editor's debugger (m0_behavior, m6_*) share a lane.
$lanes = @(
    @{ dir = "editor";     suites = @("m0_roundtrip", "m0_behavior", "m6_runtime", "m6_feel", "m1_lifecycle", "m3_restart", "m2_edit", "m8_setup") },
    @{ dir = "editor_ci2"; suites = @("m9_index", "m5_validation", "m2_review", "m1_dock", "m1_dock -NoExtension") },
    @{ dir = "editor_ci3"; suites = @("m3_execute", "m7_touchpoints", "m8_levels", "m9_mcp", "m7_lifecycle", "m8_ui") }
)
$suiteNames = @{ "m1_dock -NoExtension" = "m1_dock without the EditorHost extension (degraded)" }
$logs = Join-Path $root ".ci\logs"
Remove-Item $logs -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $logs | Out-Null
$jobs = New-Object System.Collections.ArrayList

function Start-Bg([string]$name, [string]$exe, [string[]]$argList, [string]$laneDir = "") {
    $log = Join-Path $logs (($name -replace '[^\w]+', '_') + ".log")
    $p = Start-Process -FilePath $exe -ArgumentList $argList -NoNewWindow -PassThru -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    $null = $p.Handle
    Write-Host "  started: $name" -ForegroundColor DarkCyan
    [void]$jobs.Add([pscustomobject]@{ name = $name; proc = $p; log = $log; t0 = Get-Date; lane = $laneDir })
}
function Show-Tail([string]$name, [string]$log, [bool]$ok, [double]$secs) {
    Write-Host ""
    Write-Host "=== $name" -ForegroundColor Cyan
    $(if ($log) { Get-Content $log -Tail 12 -ErrorAction SilentlyContinue }) | ForEach-Object { Write-Host "    $_" }
    if (-not $ok -and $log -and (Test-Path $log)) {
        # the failed checks themselves, wherever they are in the log (.ci/logs is replaced by the next run)
        Select-String -Path $log -Pattern '\[FAIL\]|^FAIL|^E  |FAILED|TIMEOUT|Exception|SCRIPT ERROR' | Select-Object -First 25 |
            ForEach-Object { Write-Host "    ! $($_.Line)" -ForegroundColor Yellow }
    }
    Write-Host ("--- {0} ({1}s)" -f $(if ($ok) { "PASS" } else { "FAIL" }), $secs) -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
    [void]$steps.Add([pscustomobject]@{ step = $name; ok = $ok; seconds = $secs })
}
$ps = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File")

# ---- fast ---------------------------------------------------------------------------
if ($Layer -in "fast", "all") {
    # EditorHost is built and installed first: Python tests that open real Godot with the plugin (the export
    # check) copy the installed library, so testing before the build would test the previous one.
    Step "rust: EditorHost unit tests" { Push-Location (Join-Path $root "editor_host"); cargo test --release -q; $c = $LASTEXITCODE; Pop-Location; $global:LASTEXITCODE = $c }
    Step "rust: build EditorHost and install into the dev project" { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\build_editor_host.ps1") }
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
    # M10: no Chinese string reaches the English interface untranslated (plugin and the Runtime's user-facing modules)
    Step "i18n: every interface text has its English" { & $py (Join-Path $root "scripts\i18n_check.py") }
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
    Start-Bg "release: build the plugin package and load it in a new project" "powershell.exe" ($ps + "`"$(Join-Path $root 'scripts\build_release.ps1')`"")
    # with the editor layer, the contract tests run once afterwards, on the traffic the suites just recorded
    # (the suites rewrite the recordings meanwhile)
    $pyRel = if ($Layer -eq "all") { @("tests\runtime") } else { @("tests") }
    $pyPaths = @($pyRel | ForEach-Object { "`"$(Join-Path $root $_)`"" })
    Start-Bg $(if ($Layer -eq "all") { "python: unit tests (parallel)" } else { "python: unit + contract tests (parallel)" }) $py (@("`"$(Join-Path $root 'scripts\ci_pytest.py')`"") + $pyPaths)
}

# ---- editor -------------------------------------------------------------------------
if ($Layer -in "editor", "all") {
    # every copy first: once a lane runs, editor/ is in use (a fresh mirror, its import cache included; robocopy:
    # below 8 is success)
    $ready = @{}
    foreach ($l in $lanes) {
        $ready[$l.dir] = $true
        if ($l.dir -eq "editor") { continue }
        & robocopy (Join-Path $root "editor") (Join-Path $root $l.dir) /MIR /NFL /NDL /NJH /NJS /NP /R:1 /W:1 | Out-Null
        if ($LASTEXITCODE -ge 8) { $ready[$l.dir] = $false; Show-Tail "editor lane $($l.dir): copy of editor/ failed (robocopy $LASTEXITCODE)" "" $false 0 }
    }
    foreach ($l in $lanes | Where-Object { $ready[$_.dir] }) {
        $dir = Join-Path $root $l.dir
        $laneArgs = $ps + @("`"$(Join-Path $root 'scripts\ci_lane.ps1')`"", "-Project", "`"$dir`"", "-OutDir", "`"$(Join-Path $logs $l.dir)`"", "-Suites", "`"$($l.suites -join ',')`"")
        Start-Bg "editor lane $($l.dir)" "powershell.exe" $laneArgs $l.dir
    }
    Start-Bg "m5: S-06 / A-08 validation eval (pinned Godot, no model)" $py @("`"$(Join-Path $root 'benchmarks\evaluator\run_validation.py')`"", "--report", "`"$(Join-Path $root 'docs\m5\validation_eval.json')`"")
}

# ---- wait for the parallel steps ---------------------------------------------------------
foreach ($j in $jobs) {
    $j.proc.WaitForExit()
    if ((Test-Path "$($j.log).err") -and (Get-Item "$($j.log).err").Length -gt 0) { Get-Content "$($j.log).err" | Add-Content $j.log }
    Remove-Item "$($j.log).err" -ErrorAction SilentlyContinue
    $secs = [math]::Round(((Get-Date) - $j.t0).TotalSeconds, 1)
    if (-not $j.lane) { Show-Tail $j.name $j.log ($j.proc.ExitCode -eq 0) $secs; continue }
    Write-Host ""
    Write-Host "=== $($j.name): done after ${secs}s" -ForegroundColor DarkCyan
    $res = Join-Path (Join-Path $logs $j.lane) "results.jsonl"
    $done = @(if (Test-Path $res) { Get-Content $res | ForEach-Object { $_ | ConvertFrom-Json } })
    foreach ($r in $done) {
        $n = if ($suiteNames.ContainsKey($r.suite)) { $suiteNames[$r.suite] } else { $r.suite }
        Show-Tail "editor: $n" $r.log ([bool]$r.ok) ([double]$r.seconds)
    }
    $lane = $lanes | Where-Object { $_.dir -eq $j.lane }
    foreach ($s in $lane.suites | Where-Object { $_ -notin @($done | ForEach-Object { $_.suite }) }) {
        Show-Tail "editor: $s (lane ended before it ran)" $j.log $false 0
    }
}
if ($Layer -in "fast", "all") { SecretScan "fast" }

if ($Layer -in "editor", "all") {
    Step "editor: behaviour report has no failed check" {
        $n = (Get-Content (Join-Path $root "docs\m0\behavior_report.json") -Raw | Select-String -AllMatches '": false').Matches.Count
        Write-Output "$n failed checks"
        $global:LASTEXITCODE = [int]($n -gt 0)
    }
    Step "contract: fresh recordings from both sides" { & $py -m pytest (Join-Path $root "tests\contract") -q -p no:cacheprovider }
    if ($Core) { Step "core: cross-platform driver (scripts/ci_core.py, suites only)" { & $py (Join-Path $root "scripts\ci_core.py") --skip-build --skip-unit } }
    SecretScan "editor"
    foreach ($l in $lanes | Where-Object { $_.dir -ne "editor" }) { Remove-Item (Join-Path $root $l.dir) -Recurse -Force -ErrorAction SilentlyContinue }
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

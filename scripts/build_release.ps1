# Release build (M8 G8-1, P8-1; layout M10 G10-1): the plugin as it goes into a release - EditorHost built with the
# "dist" profile (symbols stripped), the plugin's own files only (no test suites m0/ ... m7/), and the Runtime with its
# own Python in runtime/ at the top of the zip (M10: installed once per machine and shared by every project):
# the official Windows embeddable Python 3.12 (dist/cache, downloaded once with the developer's consent, SHA-256 in
# toolchain.lock.json) plus the Runtime's dependencies copied from runtime/.venv (scripts/bundle_deps.py). A manifest
# lists every file's SHA-256; the zip is dist/godotforge-<version>.zip. Next to addons/ and runtime/ the zip holds
# install.ps1 with install.cmd / remove.cmd (scripts/release), the tester documents (docs/alpha: install, trial
# guide, feedback template, uninstall) and sample/, a small project to try the three modes on
# (benchmarks/fixtures/ask_basic: the player does not move).
# Then a check in a copy of sample/ with no Python on PATH: installed with install.ps1, plugin enabled, EditorHost
# loaded, no script error, and the plugin starts the shared Runtime itself and connects to it; installing again keeps
# the Runtime, and -Remove takes the plugin out.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1 [-SkipBuild]
param([switch]$SkipBuild)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = Split-Path -Parent $PSScriptRoot
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
$addon = Join-Path $root "editor\addons\godotforge"
$version = ((Get-Content (Join-Path $addon "plugin.cfg") -Encoding UTF8) | Where-Object { $_ -match '^version="(.+)"' } | ForEach-Object { $Matches[1] })
if (-not $version) { throw "plugin.cfg has no version" }
$stage = Join-Path $root "dist\godotforge-$version"
$out = Join-Path $stage "addons\godotforge"
Write-Host "GodotForge $version -> $stage"

# 1. EditorHost, release-built for distribution
if (-not $SkipBuild) {
    Push-Location (Join-Path $root "editor_host")
    # no local paths in the published binary: source paths rustc keeps (panic locations) are written relative to
    # the repository and to cargo's own folder, not as the builder's folders (they name the user)
    $cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { Join-Path $env:USERPROFILE ".cargo" }
    $oldFlags = $env:RUSTFLAGS
    $env:RUSTFLAGS = "--remap-path-prefix=$root=godotforge --remap-path-prefix=$cargoHome=cargo"
    try {
        cargo build --profile dist
        if ($LASTEXITCODE -ne 0) { throw "cargo build --profile dist failed" }
    } finally { $env:RUSTFLAGS = $oldFlags; Pop-Location }
}
$dll = Join-Path $root "editor_host\target\dist\editor_host.dll"
if (-not (Test-Path $dll)) { throw "no dist build of EditorHost ($dll); run without -SkipBuild" }

# 2. the plugin's files: everything except the test suites (m0/ ... m7/) and the dev build of EditorHost
Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $out | Out-Null
$files = Get-ChildItem $addon -Recurse -File | Where-Object {
    $rel = $_.FullName.Substring($addon.Length + 1)
    -not ($rel -match '^m\d+\\') -and -not ($rel -match '^bin\\')
}
foreach ($f in $files) {
    $rel = $f.FullName.Substring($addon.Length + 1)
    $dest = Join-Path $out $rel
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    Copy-Item $f.FullName $dest
}
New-Item -ItemType Directory -Force (Join-Path $out "bin") | Out-Null
Copy-Item $dll (Join-Path $out "bin\editor_host.dll")

# 2b. the Runtime with its own Python (P8-1), in runtime/ next to addons/ (M10: install.ps1 puts it in the data
# directory, app/<version>/). .gdignore: Godot does not scan it if someone copies it into a project anyway
$embed = Join-Path $root "dist\cache\python-3.12.10-embed-amd64.zip"
$embedSha = "4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3"   # also in toolchain.lock.json
if (-not (Test-Path $embed)) { throw "missing $embed (python.org, python-3.12.10-embed-amd64.zip; see docs/m8 5.3)" }
if ((Get-FileHash $embed -Algorithm SHA256).Hash -ne $embedSha) { throw "embeddable Python: SHA-256 differs from toolchain.lock.json" }
$rt = Join-Path $stage "runtime"
New-Item -ItemType Directory -Force $rt | Out-Null
[System.IO.File]::WriteAllText((Join-Path $rt ".gdignore"), "", (New-Object System.Text.UTF8Encoding $false))
[IO.Compression.ZipFile]::ExtractToDirectory($embed, (Join-Path $rt "python"))   # the folder is new (stage removed above)
# the embeddable Python reads its module path from python312._pth only (PYTHONPATH and the registry are ignored)
[System.IO.File]::WriteAllText((Join-Path $rt "python\python312._pth"), "python312.zip`r`n.`r`n..\lib`r`n..`r`n", (New-Object System.Text.UTF8Encoding $false))
$py = Join-Path $root "runtime\.venv\Scripts\python.exe"
$depsJson = & $py (Join-Path $root "scripts\bundle_deps.py") (Join-Path $root "runtime\requirements.txt") (Join-Path $rt "lib")
if ($LASTEXITCODE -ne 0) { throw "bundle_deps.py failed" }
$deps = $depsJson | ConvertFrom-Json
$pkg = Join-Path $root "runtime\godotforge_runtime"
# (godotforge_runtime/m0/ is left out: the demo and eval modes of the dev scripts only)
Get-ChildItem $pkg -Recurse -File | Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -ne ".pyc" -and $_.FullName.Substring($pkg.Length) -notmatch '^\\m0\\' } | ForEach-Object {
    $dest = Join-Path (Join-Path $rt "godotforge_runtime") $_.FullName.Substring($pkg.Length + 1)
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    Copy-Item $_.FullName $dest
}
Copy-Item (Join-Path $root "runtime\run.py") $rt
New-Item -ItemType Directory -Force (Join-Path $rt "schemas"), (Join-Path $rt "tools\test_runner"), (Join-Path $rt "models") | Out-Null
Copy-Item (Join-Path $root "schemas\v2") (Join-Path $rt "schemas") -Recurse
Copy-Item (Join-Path $root "tools\test_runner\runner.gd") (Join-Path $rt "tools\test_runner")
Copy-Item (Join-Path $root "models\manifests") (Join-Path $rt "models") -Recurse
# the official class reference of the pinned engine (AGENT.md 7.1.7; MIT, LICENSE.txt and COPYRIGHT.txt inside)
$docsZip = @(Get-ChildItem (Join-Path $root "dist\cache") -Filter "godot-docs-*.zip" -ErrorAction SilentlyContinue)
if ($docsZip.Count -ne 1) { throw "need exactly one dist\cache\godot-docs-<tag>.zip (scripts/pack_godot_docs.py; toolchain.lock.json godot.docs)" }
New-Item -ItemType Directory -Force (Join-Path $rt "godot_docs") | Out-Null
Copy-Item $docsZip[0].FullName (Join-Path $rt "godot_docs")
# byte code compiled here, by the bundled Python itself: the first start on a tester's machine does not compile
# 25 packages (it took over a minute in a fresh folder). unchecked-hash: valid whatever the files' timestamps
# become when the zip is unpacked.
# -s: the byte code names each source relative to runtime/ (lib\..., godotforge_runtime\...), not the folder it was built in
& (Join-Path $rt "python\python.exe") -m compileall -q -j 0 --invalidation-mode unchecked-hash -s $rt -p runtime (Join-Path $rt "lib") (Join-Path $rt "godotforge_runtime") | Out-Null
if ($LASTEXITCODE -ne 0) { throw "compileall failed" }

# 2c. licenses (M10 P10-1): GodotForge's own LICENSE and THIRD_PARTY_NOTICES.md, generated from what is in the release
# and checked against the copy in the repository (a new or updated dependency must be reviewed and committed). Both go
# with each part that travels on its own: the zip, the plugin folder (copied into projects; editor_host.dll links
# godot-rust, MPL-2.0) and the Runtime (installed into the data directory).
$notices = Join-Path $stage "THIRD_PARTY_NOTICES.md"
& $py (Join-Path $root "scripts\third_party.py") --stage $stage --out $notices --check (Join-Path $root "THIRD_PARTY_NOTICES.md")
if ($LASTEXITCODE -ne 0) { throw "third-party license check failed (scripts/third_party.py)" }
Copy-Item (Join-Path $root "LICENSE") $stage
foreach ($d in $out, $rt) { Copy-Item (Join-Path $root "LICENSE"), $notices $d }

# 3. manifest; release.json tells the plugin which shared Runtime it goes with, and install.ps1 whether the copy
# already installed is this build (a hash of every Runtime file)
function Get-Entries([string]$dir, [string]$prefix) {
    Get-ChildItem $dir -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
        [pscustomobject][ordered]@{ path = $prefix + $_.FullName.Substring($dir.Length + 1).Replace("\", "/"); size = $_.Length;
                    sha256 = (Get-FileHash $_.FullName -Algorithm SHA256).Hash }
    }
}
$rtEntries = @(Get-Entries $rt "runtime/")
$sha = [Security.Cryptography.SHA256]::Create()
$build = ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes((($rtEntries | ForEach-Object { "$($_.path) $($_.size) $($_.sha256)" }) -join "`n")))) -replace "-", "").Substring(0, 16)
$releaseInfo = [ordered]@{ version = $version; runtime = $version; build = $build }
[System.IO.File]::WriteAllText((Join-Path $out "release.json"), ($releaseInfo | ConvertTo-Json), (New-Object System.Text.UTF8Encoding $false))
foreach ($f in "install.ps1", "install.cmd", "remove.cmd") { Copy-Item (Join-Path $root "scripts\release\$f") $stage }
$entries = @(Get-Entries $out "addons/godotforge/") + $rtEntries
$manifest = [ordered]@{ name = "GodotForge"; version = $version; build = $build; godot = "4.7.2"; python = "3.12.10 (embeddable, amd64)";
              python_packages = @($deps); files = @($entries) }
[System.IO.File]::WriteAllText((Join-Path $stage "release_manifest.json"), ($manifest | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding $false))
$total = ($entries | Measure-Object -Property size -Sum).Sum
Write-Host ("{0} files, {1:N1} MB (plugin {5:N1} MB with EditorHost {2:N1} MB; Runtime with Python {3:N1} MB, {4} packages; build {6})" -f $entries.Count, ($total / 1MB),
    ((Get-Item $dll).Length / 1MB), ((Get-ChildItem $rt -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB), $deps.Count,
    ((Get-ChildItem $out -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB), $build)
# the tester documents and the sample project (plugin not enabled in it: enabling is an install step)
foreach ($d in "INSTALL", "TESTING", "FEEDBACK", "UNINSTALL") {   # Chinese and English (M10)
    foreach ($ext in ".md", ".en.md") { Copy-Item (Join-Path $root "docs\alpha\$d$ext") $stage }
}
$sample = Join-Path $stage "sample"
# only the project itself: not a .godot cache that a local eval run may have left in the fixture folder
New-Item -ItemType Directory -Force $sample | Out-Null
Get-ChildItem (Join-Path $root "benchmarks\fixtures\ask_basic") | Where-Object { $_.Name -ne ".godot" } | Copy-Item -Destination $sample -Recurse
$pg = (Get-Content (Join-Path $sample "project.godot") -Raw -Encoding UTF8) -replace '(?m)^; .*\r?\n', "; GodotForge sample project: a tiny platformer to try the three modes on (see TESTING.md).`n" -replace 'config/name="[^"]*"', 'config/name="GodotForge Sample"'
[System.IO.File]::WriteAllText((Join-Path $sample "project.godot"), $pg, (New-Object System.Text.UTF8Encoding $false))
# the score label follows the system language (M10): Chinese on a Chinese system, "Score:" elsewhere. Only in the
# release copy - the eval fixture keeps its text (its evals and recordings read it). The scene's text is the English
# one: the game sets the label as it starts.
$hud = Join-Path $sample "scripts\hud.gd"
$hudText = [IO.File]::ReadAllText($hud, [Text.Encoding]::UTF8)
$hudNew = [regex]::Replace($hudText, 'score_label\.text = "([^"]+)" % value', 'score_label.text = ("$1" if OS.get_locale_language() == "zh" else "Score: %d") % value')
if ($hudNew -eq $hudText) { throw "sample: the score label line in scripts/hud.gd was not found" }
[IO.File]::WriteAllText($hud, $hudNew, (New-Object System.Text.UTF8Encoding $false))
$hudScene = Join-Path $sample "scenes\hud.tscn"
$sceneText = [IO.File]::ReadAllText($hudScene, [Text.Encoding]::UTF8)
$sceneNew = [regex]::Replace($sceneText, '(?m)^text = "[^"0-9]+0"$', 'text = "Score: 0"')
if ($sceneNew -eq $sceneText) { throw "sample: the score label in scenes/hud.tscn was not found" }
[IO.File]::WriteAllText($hudScene, $sceneNew, (New-Object System.Text.UTF8Encoding $false))
$zip = Join-Path $root "dist\godotforge-$version.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
# .NET's ZipFile, not Compress-Archive: the same entries (paths relative to the stage folder, forward slashes) in
# seconds instead of three minutes for 7000+ files
[IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip, [IO.Compression.CompressionLevel]::Optimal, $false)
Write-Host ("zip: {0} ({1:N1} MB)" -f $zip, ((Get-Item $zip).Length / 1MB))

# 4. check: no test suite, and the plugin loads in a brand-new project
$bad = @($entries | Where-Object { ($_.path -match '/m\d+/' -or $_.path -match '_tests?\.gd$' -or $_.path -match 'live_test') -and $_.path -notmatch '/runtime/lib/' })
if ($bad.Count -gt 0) { throw "test files in the release: $($bad.path -join ', ')" }
# no local paths anywhere in the release, binaries included (the builder's folders name the user): the repository
# and the user profile, with either slash
$needles = @($root, $env:USERPROFILE) | ForEach-Object { $_; $_.Replace("\", "/") } | Select-Object -Unique
$latin1 = [Text.Encoding]::GetEncoding(28591)
$leaks = @(Get-ChildItem $stage -Recurse -File | Where-Object {
    $t = [IO.File]::ReadAllText($_.FullName, $latin1)
    @($needles | Where-Object { $t.IndexOf($_, [StringComparison]::OrdinalIgnoreCase) -ge 0 }).Count -gt 0
})
if ($leaks.Count -gt 0) { throw "local paths in the release: $(($leaks | Select-Object -First 5 | ForEach-Object { $_.FullName.Substring($stage.Length + 1) }) -join ', ')" }
Write-Host "no local paths in the release"
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$check = Join-Path $env:TEMP ("gf_release_check_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
# the sample project, installed with install.ps1 as INSTALL.md says (the shared Runtime goes into the check's own
# data directory)
Copy-Item $sample $check -Recurse
$data = Join-Path $check "gfdata"
$env:GODOTFORGE_DATA_DIR = $data
$installOut = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $stage "install.ps1") -Project $check 2>&1 | Out-String
$installCode = $LASTEXITCODE
Write-Host ($installOut.Trim() -replace "(?m)^", "  [install] ")
$appDir = Join-Path $data "app\$version"
# as on a tester's machine: no Python on PATH, no Python variables; the plugin launches the bundled Runtime itself
Remove-Item Env:GODOTFORGE_INSTANCE, Env:PYTHONPATH, Env:PYTHONHOME, Env:VIRTUAL_ENV -ErrorAction SilentlyContinue
$savedPath = $env:PATH
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$log = Join-Path $check "editor.log"
$p = Start-Process -FilePath $godot -NoNewWindow -PassThru -ArgumentList "--headless", "--path", "`"$check`"", "--import" `
    -RedirectStandardOutput (Join-Path $check "import.log") -RedirectStandardError (Join-Path $check "import_err.log")
$null = $p.Handle; $p.WaitForExit(180000) | Out-Null
$importCode = $p.ExitCode
$started = Get-Date
$p = Start-Process -FilePath $godot -NoNewWindow -PassThru -ArgumentList "--headless", "--editor", "--path", "`"$check`"" `
    -RedirectStandardOutput $log -RedirectStandardError (Join-Path $check "editor_err.log")
$null = $p.Handle
# wait for the bundled Runtime to report the editor connected (its own log in the data directory)
$connected = $false; $bundledPython = $false
$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline -and -not $p.HasExited) {
    # every Runtime log: the --import pass above also started one (it never connected)
    $rlogs = @(Get-ChildItem (Join-Path $data "logs") -Filter "runtime-*.log" -ErrorAction SilentlyContinue)
    if ($rlogs.Count -gt 0 -and (Select-String -Path $rlogs.FullName -Pattern "editor connected" -Quiet)) {
        $connected = $true
        $connectSeconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
        $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -like "$appDir\python\*" }
        $bundledPython = @($procs).Count -gt 0
        break
    }
    Start-Sleep -Milliseconds 500
}
if (-not $connected) {
    # diagnostics: what the plugin and the Runtime said
    Write-Host "  [diag] python processes from the check project:"
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -like "$check*" } | ForEach-Object { Write-Host "    $($_.ProcessId) $($_.CommandLine)" }
    Get-ChildItem (Join-Path $data "logs") -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  [diag] $($_.Name):"; Get-Content $_.FullName -Tail 15 | ForEach-Object { Write-Host "    $_" } }
    Get-Content $log, (Join-Path $check "editor_err.log") -ErrorAction SilentlyContinue | Select-String -Pattern "GodotForge|Runtime|python" | Select-Object -Last 15 | ForEach-Object { Write-Host "  [diag] editor: $($_.Line)" }
}# the console wrapper started the editor, which started the Runtime: end the whole tree
& "$env:SystemRoot\System32\taskkill.exe" /T /F /PID $p.Id 2>&1 | Out-Null; $p.WaitForExit(10000) | Out-Null
Start-Sleep -Seconds 2   # the Runtime's parent watchdog notices the editor is gone
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -like "$check*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
# the project index leaves the bundled Runtime out (.gdignore): a one-file project stays small
$indexed = -1
$scanLine = Select-String -Path (Join-Path $data "logs\runtime-*.log") -Pattern "index full scan done: (\d+) files" -ErrorAction SilentlyContinue | Select-Object -Last 1
if ($scanLine) { $indexed = [int]$scanLine.Matches[0].Groups[1].Value }
$env:PATH = $savedPath
# installing again keeps the shared Runtime and does not enable the plugin twice; -Remove takes it out again
$markerTime = [IO.File]::GetLastWriteTimeUtc((Join-Path $appDir ".installed"))
$again = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $stage "install.ps1") -Project $check 2>&1 | Out-String
$againOk = ($LASTEXITCODE -eq 0) -and ([IO.File]::GetLastWriteTimeUtc((Join-Path $appDir ".installed")) -eq $markerTime) -and (([regex]::Matches([IO.File]::ReadAllText((Join-Path $check "project.godot")), [regex]::Escape("res://addons/godotforge/plugin.cfg"))).Count -eq 1)
$removed = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $stage "install.ps1") -Project $check -Remove 2>&1 | Out-String
$removeOk = ($LASTEXITCODE -eq 0) -and -not (Test-Path (Join-Path $check "addons\godotforge")) -and -not ([IO.File]::ReadAllText((Join-Path $check "project.godot")).Contains("godotforge")) -and (Test-Path (Join-Path $appDir "run.py"))
if (-not $againOk) { Write-Host ($again.Trim() -replace "(?m)^", "  [install again] ") }
if (-not $removeOk) { Write-Host ($removed.Trim() -replace "(?m)^", "  [remove] ") }
Remove-Item Env:GODOTFORGE_DATA_DIR -ErrorAction SilentlyContinue
$editorCode = 0
$text = (Get-Content (Join-Path $check "import.log"), (Join-Path $check "import_err.log"), $log, (Join-Path $check "editor_err.log") -Raw -ErrorAction SilentlyContinue) -join "`n"
$problems = @($text -split "`n" | Where-Object { $_ -match 'SCRIPT ERROR|Parse Error|Failed to load|Can''t open dynamic library|EditorHost extension not loaded|ERROR:.*(GDExtension|extension)' -and $_ -notmatch 'leaked|still in use' })
Remove-Item $check -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ("sample project (no Python on PATH): install exit {5}, import exit {0}, problems {1}, shared Runtime started and connected: {2} in {4}s (its python.exe: {3}); install again {6}, remove {7}" -f $importCode, $problems.Count, $connected, $bundledPython, $connectSeconds, $installCode, $againOk, $removeOk)
$problems | Select-Object -First 10 | ForEach-Object { Write-Host "  $_" }
Write-Host ("project index: {0} files" -f $indexed)
$docs = @("INSTALL.md", "TESTING.md", "FEEDBACK.md", "UNINSTALL.md", "INSTALL.en.md", "TESTING.en.md", "FEEDBACK.en.md", "UNINSTALL.en.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
          "addons\godotforge\LICENSE", "addons\godotforge\THIRD_PARTY_NOTICES.md", "runtime\THIRD_PARTY_NOTICES.md", "install.ps1", "install.cmd", "remove.cmd", "addons\godotforge\release.json", "runtime\run.py", "sample\project.godot", "sample\scripts\player.gd") | Where-Object { -not (Test-Path (Join-Path $stage $_)) }
if ($docs.Count -gt 0) { Write-Host "missing from the release: $($docs -join ', ')"; Write-Host "release check: FAIL"; exit 1 }
if ($installCode -ne 0 -or -not $againOk -or -not $removeOk -or (Test-Path (Join-Path $out "runtime")) -or $importCode -ne 0 -or $problems.Count -gt 0 -or -not $connected -or -not $bundledPython -or $indexed -lt 0 -or $indexed -gt 200) { Write-Host "release check: FAIL"; exit 1 }
Write-Host "release check: PASS"
exit 0

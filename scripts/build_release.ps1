# M8 release build (G8-1): the plugin as it goes into a release - EditorHost built with the "dist" profile (symbols
# stripped), the plugin's own files only (no test suites m0/ ... m7/), a manifest with every file's SHA-256 - and a
# check that it loads in a brand-new project: plugin enabled, EditorHost loaded, no script error.
# Output: dist/godotforge-<version>/addons/godotforge/ and dist/godotforge-<version>/release_manifest.json
# Usage: powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1 [-SkipBuild]
param([switch]$SkipBuild)
$ErrorActionPreference = "Stop"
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
    try {
        cargo build --profile dist
        if ($LASTEXITCODE -ne 0) { throw "cargo build --profile dist failed" }
    } finally { Pop-Location }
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

# 3. manifest
$entries = Get-ChildItem $out -Recurse -File | Sort-Object FullName | ForEach-Object {
    [pscustomobject][ordered]@{ path = "addons/godotforge/" + $_.FullName.Substring($out.Length + 1).Replace("\", "/"); size = $_.Length;
                sha256 = (Get-FileHash $_.FullName -Algorithm SHA256).Hash }
}
$manifest = [ordered]@{ name = "GodotForge"; version = $version; godot = "4.7.2"; files = @($entries) }
[System.IO.File]::WriteAllText((Join-Path $stage "release_manifest.json"), ($manifest | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding $false))
$total = ($entries | Measure-Object -Property size -Sum).Sum
Write-Host ("{0} files, {1:N1} MB (EditorHost {2:N1} MB)" -f $entries.Count, ($total / 1MB), ((Get-Item $dll).Length / 1MB))

# 4. check: no test suite, and the plugin loads in a brand-new project
$bad = @($entries | Where-Object { $_.path -match '/m\d+/' -or $_.path -match '_tests?\.gd$' -or $_.path -match 'live_test' })
if ($bad.Count -gt 0) { throw "test files in the release: $($bad.path -join ', ')" }
$godot = Join-Path $root "engine\bin\Godot_v4.7.2-stable_win64_console.exe"
$check = Join-Path $env:TEMP ("gf_release_check_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Force (Join-Path $check "addons") | Out-Null
Copy-Item $out (Join-Path $check "addons") -Recurse
[System.IO.File]::WriteAllText((Join-Path $check "project.godot"),
    "config_version=5`n`n[application]`n`nconfig/name=`"ReleaseCheck`"`n`n[editor_plugins]`n`nenabled=PackedStringArray(`"res://addons/godotforge/plugin.cfg`")`n",
    (New-Object System.Text.UTF8Encoding $false))
$env:GODOTFORGE_INSTANCE = "releasecheck"     # an external Runtime that never comes: the plugin does not launch one
$log = Join-Path $check "editor.log"
$p = Start-Process -FilePath $godot -NoNewWindow -PassThru -ArgumentList "--headless", "--path", "`"$check`"", "--import" `
    -RedirectStandardOutput (Join-Path $check "import.log") -RedirectStandardError (Join-Path $check "import_err.log")
$null = $p.Handle; $p.WaitForExit(180000) | Out-Null
$importCode = $p.ExitCode
$p = Start-Process -FilePath $godot -NoNewWindow -PassThru -ArgumentList "--headless", "--editor", "--path", "`"$check`"", "--quit-after", "600" `
    -RedirectStandardOutput $log -RedirectStandardError (Join-Path $check "editor_err.log")
$null = $p.Handle; $p.WaitForExit(180000) | Out-Null
$editorCode = $p.ExitCode
$text = (Get-Content (Join-Path $check "import.log"), (Join-Path $check "import_err.log"), $log, (Join-Path $check "editor_err.log") -Raw -ErrorAction SilentlyContinue) -join "`n"
$problems = @($text -split "`n" | Where-Object { $_ -match 'SCRIPT ERROR|Parse Error|Failed to load|Can''t open dynamic library|EditorHost extension not loaded|ERROR:.*(GDExtension|extension)' -and $_ -notmatch 'leaked|still in use' })
Remove-Item $check -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ("clean project: import exit {0}, editor exit {1}, problems {2}" -f $importCode, $editorCode, $problems.Count)
$problems | Select-Object -First 10 | ForEach-Object { Write-Host "  $_" }
if ($importCode -ne 0 -or $editorCode -ne 0 -or $problems.Count -gt 0) { Write-Host "release check: FAIL"; exit 1 }
Write-Host "release check: PASS"
exit 0

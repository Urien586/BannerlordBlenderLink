# Off-engine test run for BlenderLink (no Modding Kit needed). Windows PowerShell 5.1.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests\run-harness.ps1
# Needs: dotnet SDK, game installed (DLL references), Blender (for the end-to-end part; skipped if missing).
# The vanilla animation part reads the game's animation packages (read-only; -Game, BANNERLORD_DIR or the Steam path).
# Exit code = number of failed parts. Takes ~2 minutes. Port 52740 must be free (close the Modding Kit first).
param(
    [string]$Blender = 'C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe',
    [switch]$SkipBlender,
    [string]$Game = $(if ($env:BANNERLORD_DIR) { $env:BANNERLORD_DIR } else { 'C:\Program Files (x86)\Steam\steamapps\common\Mount & Blade II Bannerlord' })
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$bin = Join-Path $repo 'tests\Harness\bin'
$exe = Join-Path $bin 'Win64_Shipping_wEditor\Harness.exe'
$tmp = Join-Path $repo 'tests\e2e_tmp'
$fail = 0

function Step($t) { Write-Host "`n=== $t ===" -ForegroundColor Cyan }

Step 'build BlenderLink + Harness'
dotnet build (Join-Path $repo 'src') -c Release --nologo -v q
if ($LASTEXITCODE) { throw 'src build failed' }
dotnet build (Join-Path $repo 'tests\Harness') -c Release --nologo -v q
if ($LASTEXITCODE) { throw 'harness build failed' }

Step 'selftest (module loaded from a ...\Win64_Shipping_wEditor\ folder)'
& $exe selftest
Write-Host "selftest failures: $LASTEXITCODE"
$fail += $LASTEXITCODE

Step 'gate (same DLLs from a folder WITHOUT Win64_Shipping_wEditor: port must stay closed)'
$ng = Join-Path $bin 'nogate'
if (Test-Path $ng) { Remove-Item $ng -Recurse -Force }
Copy-Item (Join-Path $bin 'Win64_Shipping_wEditor') $ng -Recurse
& (Join-Path $ng 'Harness.exe') gate
$fail += $LASTEXITCODE

function Run-E2E($label, $extra) {
    Step "end to end: real add-on in headless Blender -> harness listener ($label)"
    $mod = Join-Path $tmp 'mod'
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    New-Item -ItemType Directory -Path $mod | Out-Null
    Copy-Item (Join-Path $repo 'SubModule.xml') $mod
    $hOut = Join-Path $tmp 'harness.txt'
    $h = Start-Process $exe -ArgumentList 'serve', '60', '1' -PassThru -WindowStyle Hidden -RedirectStandardOutput $hOut
    $up = $false
    for ($i = 0; $i -lt 50 -and -not $up; $i++) {
        Start-Sleep -Milliseconds 200
        try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', 52740); $c.Close(); $up = $true } catch { }
    }
    if (-not $up) { Write-Host 'harness listener did not come up' -ForegroundColor Red; $script:fail++; return }
    $bOut = Join-Path $tmp 'blender.txt'
    $bArgs = @('--background', '--factory-startup', '--python', (Join-Path $repo 'tests\blender_e2e.py'), '--', $mod) + $extra
    $b = Start-Process $Blender -ArgumentList $bArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput $bOut
    $null = $b.Handle  # keeps the handle so ExitCode is readable
    $b.WaitForExit(); $bCode = $b.ExitCode
    if (-not $h.WaitForExit(30000)) { $h.Kill() }
    Get-Content $bOut | Where-Object { $_ -match '^E2E_' } | Write-Host
    Get-Content $hOut -Encoding UTF8 | Where-Object { $_ -match 'RECEIVED_JOB|BlenderLink|SERVE DONE' } | Write-Host
    Write-Host "blender exit code: $bCode"
    $script:fail += [int]($bCode -ne 0) + @(Get-Content $bOut | Where-Object { $_ -match "^E2E_FAIL" }).Count
}

function Run-BlenderScript($label, $script, $argList, $pattern) {
    New-Item -ItemType Directory -Force $tmp | Out-Null
    $o = Join-Path $tmp ($label + '.txt')
    $bArgs = @('--background', '--factory-startup', '--python', (Join-Path $repo $script), '--') + $argList
    $p = Start-Process $Blender -ArgumentList $bArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput $o
    $null = $p.Handle  # keeps the handle so ExitCode is readable
    $p.WaitForExit()
    Get-Content $o | Where-Object { $_ -match $pattern } | Write-Host
    Write-Host "$label exit code: $($p.ExitCode)"
    $script:fail += [int]($p.ExitCode -ne 0)
}

if ($SkipBlender -or -not (Test-Path $Blender)) { Write-Host "`n(Blender part skipped)" }
else {
    Run-E2E 'normal' @()
    Run-E2E 'idle blocker connection held open' @('--blocker')

    Step 'add-on zip: Install from Disk into an isolated user scripts folder'
    & (Join-Path $repo 'tools\make-addon-zip.ps1')
    $env:BANNERLORD_DIR = $Game  # the Blender scripts read the game path from here (Start-Process does not quote args)
    $us = Join-Path $tmp 'userscripts'
    New-Item -ItemType Directory -Force $us | Out-Null
    $env:BLENDER_USER_SCRIPTS = $us
    try { Run-BlenderScript 'install' 'tests\blender_install_check.py' @((Join-Path $repo 'dist\bannerlord_blender_link.zip')) '^INSTALL_' }
    finally { Remove-Item Env:BLENDER_USER_SCRIPTS }

    Step 'vanilla animation on real game data (skipped if the game is missing)'
    if (-not (Test-Path (Join-Path $Game 'Modules\Native\AssetPackages\animations.tpac'))) { Write-Host "(game not found at ${Game}: skipped)" }
    else {
        Run-BlenderScript 'tpac_reader' 'tests\test_tpac_reader.py' @() '^(PASS|FAIL|SKIP|took)'
        Run-BlenderScript 'anim_e2e' 'tests\blender_anim_e2e.py' @() '^ANIM_(PASS|FAIL|SKIP|FAILS)'
    }
}
Write-Host "`nTOTAL failed parts: $fail"
exit $fail

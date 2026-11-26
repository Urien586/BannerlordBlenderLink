# Off-engine test run for BlenderLink (no Modding Kit needed). Windows PowerShell 5.1.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests\run-harness.ps1
# Needs: dotnet SDK, game installed (DLL references), Blender (for the end-to-end part; skipped if missing).
# Exit code = number of failed parts. Takes ~1.5 minutes. Port 52740 must be free (close the Modding Kit first).
param(
    [string]$Blender = 'C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe',
    [switch]$SkipBlender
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

if ($SkipBlender -or -not (Test-Path $Blender)) { Write-Host "`n(Blender part skipped)" }
else {
    Run-E2E 'normal' @()
    Run-E2E 'idle blocker connection held open' @('--blocker')
}
Write-Host "`nTOTAL failed parts: $fail"
exit $fail

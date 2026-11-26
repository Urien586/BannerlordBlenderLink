# In-engine test of BlenderLink in the normal game client (no Modding Kit needed).
# Builds BlenderLink + tests\InGame, installs them, starts Bannerlord minimized with
# Native + BlenderLinkTest, waits for the test module to quit the game, prints the result file.
# Exit code: 0 all checks passed, 1 a check failed / game died, 2 timeout.
param([int]$TimeoutSeconds = 300, [switch]$NoBuild)
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$game = 'C:\Program Files (x86)\Steam\steamapps\common\Mount & Blade II Bannerlord'
$bin = Join-Path $game 'bin\Win64_Shipping_Client'
$cfg = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Mount and Blade II Bannerlord\Configs'

if (Get-Process Bannerlord -ErrorAction SilentlyContinue) { 'Bannerlord is already running, close it first.'; exit 1 }
if (-not (Get-Process steam -ErrorAction SilentlyContinue)) { 'Steam is not running.'; exit 1 }

if (-not $NoBuild) {
  dotnet build (Join-Path $repo 'src') -c Release --nologo -v q; if ($LASTEXITCODE) { exit 1 }
  dotnet build (Join-Path $repo 'tests\InGame') -c Release --nologo -v q; if ($LASTEXITCODE) { exit 1 }
}

# BlenderLink keeps its shipped layout (wEditor only); the test loads that DLL with Assembly.LoadFrom.
$link = Join-Path $game 'Modules\BlenderLink'
New-Item -ItemType Directory -Force (Join-Path $link 'bin\Win64_Shipping_wEditor') | Out-Null
Copy-Item (Join-Path $repo 'SubModule.xml') $link -Force
Copy-Item (Join-Path $repo 'src\bin\Release\BlenderLink.dll') (Join-Path $link 'bin\Win64_Shipping_wEditor') -Force

$mod = Join-Path $game 'Modules\BlenderLinkTest'
New-Item -ItemType Directory -Force (Join-Path $mod 'bin\Win64_Shipping_Client') | Out-Null
Copy-Item (Join-Path $repo 'tests\InGame\SubModule.xml') $mod -Force
Copy-Item (Join-Path $repo 'tests\InGame\bin\Release\BlenderLinkTest.dll') (Join-Path $mod 'bin\Win64_Shipping_Client') -Force
$result = Join-Path $mod 'result.txt'
Remove-Item $result -ErrorAction SilentlyContinue

Add-Type @'
using System; using System.Text; using System.Runtime.InteropServices;
public static class BLW {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr h, EnumProc p, IntPtr l);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet=CharSet.Auto)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  // Clicks "No" in the process's "Safe Mode" dialog (BM_CLICK by message, no focus change).
  public static bool AnswerSafeModeNo(uint pid) {
    bool done = false;
    EnumWindows((h, l) => {
      uint p; GetWindowThreadProcessId(h, out p);
      var t = new StringBuilder(64); GetWindowText(h, t, 64);
      if (p == pid && t.ToString() == "Safe Mode")
        EnumChildWindows(h, (c, l2) => {
          var ct = new StringBuilder(64); GetWindowText(c, ct, 64);
          string s = ct.ToString().Replace("&", "");
          if (s == "Hayır" || s == "No") { PostMessage(c, 0x00F5, IntPtr.Zero, IntPtr.Zero); done = true; return false; }
          return true; }, IntPtr.Zero);
      return true; }, IntPtr.Zero);
    return done;
  }
}
'@

$p = Start-Process -FilePath (Join-Path $bin 'Bannerlord.exe') -ArgumentList '/singleplayer', '_MODULES_*Native*BlenderLinkTest*_MODULES_' -WorkingDirectory $bin -WindowStyle Minimized -PassThru
"started pid $($p.Id)"
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$code = 2
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 3
  if ([BLW]::AnswerSafeModeNo([uint32]$p.Id)) { 'answered Safe Mode: No' }
  if ($p.HasExited) { "game exited, code $($p.ExitCode)"; $code = 1; break }
}
if (-not $p.HasExited) { 'timeout, killing the game'; Stop-Process -Id $p.Id -Force; $p.WaitForExit(15000) | Out-Null }

'----- result.txt -----'
if (Test-Path $result) { Get-Content $result } else { '(no result file)' }
'----- engine_config -----'
Select-String -Path (Join-Path $cfg 'engine_config.txt') -Pattern 'safely_exited' | ForEach-Object { $_.Line }
if ((Test-Path $result) -and (Select-String -Path $result -Pattern 'DONE fails=0' -Quiet)) { $code = 0 } elseif ($code -eq 2) { } else { $code = 1 }
exit $code

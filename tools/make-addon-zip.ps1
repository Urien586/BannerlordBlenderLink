# Zips blender\bannerlord_blender_link into dist\bannerlord_blender_link.zip for
# Blender > Preferences > Add-ons > Install from Disk. Windows PowerShell 5.1.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\make-addon-zip.ps1
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$repo = Split-Path -Parent $PSScriptRoot
$src = Join-Path $repo 'blender\bannerlord_blender_link'
$dist = Join-Path $repo 'dist'
$zip = Join-Path $dist 'bannerlord_blender_link.zip'
New-Item -ItemType Directory -Force $dist | Out-Null
if (Test-Path $zip) { Remove-Item $zip }
$z = [IO.Compression.ZipFile]::Open($zip, 'Create')
try {
    # forward slashes in entry names (Compress-Archive on 5.1 writes backslashes)
    Get-ChildItem $src -Recurse -File | Where-Object { $_.FullName -notlike '*__pycache__*' } | ForEach-Object {
        $name = 'bannerlord_blender_link/' + $_.FullName.Substring($src.Length + 1).Replace('\', '/')
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, $_.FullName, $name) | Out-Null
    }
    foreach ($f in 'LICENSE', 'THIRD-PARTY.md') {
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, (Join-Path $repo $f), "bannerlord_blender_link/$f") | Out-Null
    }
} finally { $z.Dispose() }
Write-Host "wrote $zip"

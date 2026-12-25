# Builds dist\DroidPane-<version>-windows-setup.exe and a portable .zip. Run on Windows:
#   pip install -r packaging\windows\requirements.txt pyinstaller
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
# The setup.exe also needs Inno Setup 6 (winget install JRSoftware.InnoSetup).
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $root
$version = (Get-Content VERSION -Raw).Trim()
New-Item -ItemType Directory -Force dist, stage\windows | Out-Null

python -m PyInstaller --noconfirm --clean --distpath stage\windows --workpath stage\pyinstaller packaging\windows\droidpane.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
$ffmpeg = python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
if ($LASTEXITCODE -ne 0) { throw 'ffmpeg was not found (pip install imageio-ffmpeg)' }
Copy-Item $ffmpeg stage\windows\DroidPane\ffmpeg.exe
Copy-Item LICENSE, README.md, packaging\windows\THIRD-PARTY.txt stage\windows\DroidPane\
Compress-Archive -Force -Path stage\windows\DroidPane -DestinationPath "dist\DroidPane-$version-windows-portable.zip"

$found = Get-Command iscc -ErrorAction SilentlyContinue
$iscc = @($(if ($found) { $found.Source }), "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
    Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 was not found; only the portable .zip was made.' }
& $iscc /Qp "/DAppVersion=$version" packaging\windows\droidpane.iss
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }
Get-ChildItem dist

# Runs DroidPane from this folder without installing it. Needs Python 3.9 or later from python.org.
#   powershell -ExecutionPolicy Bypass -File packaging\windows\run-from-source.ps1
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$venv = Join-Path $env:LOCALAPPDATA 'DroidPane\venv'
if (-not (Test-Path "$venv\Scripts\python.exe")) {
    Write-Host 'First run: creating a private Python environment...'
    & py -3 -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Python was not found. Install it from https://www.python.org/downloads/' }
}
& "$venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r "$PSScriptRoot\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'Installing the Python packages failed.' }
Start-Process "$venv\Scripts\pythonw.exe" -ArgumentList "`"$root\daemon\droidpane_gui.py`""

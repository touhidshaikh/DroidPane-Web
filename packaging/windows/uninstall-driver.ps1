# Removes the virtual monitor device that install-driver.ps1 added. Run as administrator.
# Do not run it if another program (Sunshine, Virtual Driver Control ...) uses the same driver.
$ErrorActionPreference = 'Stop'
$found = Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Enum\ROOT\DISPLAY' -ErrorAction SilentlyContinue |
    Where-Object { (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).HardwareID -contains 'Root\MttVDD' }
if (-not $found) { Write-Host 'The Virtual Display Driver is not installed.'; exit 0 }
$code = 0
foreach ($d in $found) {
    & pnputil.exe /remove-device "ROOT\DISPLAY\$($d.PSChildName)"
    if ($LASTEXITCODE -ne 0) { $code = $LASTEXITCODE }
}
$settings = 'C:\VirtualDisplayDriver\vdd_settings.xml'
if (Test-Path "$settings.before-droidpane") { Move-Item -Force "$settings.before-droidpane" $settings }
exit $code

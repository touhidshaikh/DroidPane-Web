# Installs the Virtual Display Driver (https://github.com/VirtualDrivers/Virtual-Display-Driver, MIT),
# which gives DroidPane a real extra monitor. Run as administrator:
#   powershell -ExecutionPolicy Bypass -File install-driver.ps1
#
# The downloads are pinned to one version and checked before anything is installed. No boot setting
# and no test-signing mode is touched. Undo: uninstall-driver.ps1
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$vdd = 'https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/25.7.23'
$packages = @{
    # the project names its 64-bit package "x86"
    'AMD64' = @{ Url = "$vdd/VirtualDisplayDriver-x86.Driver.Only.zip"; Tool = 'x64'
                 Hash = 'E24210692B442B39AF763536330CE78B423F19342B7A7792C26DE3944E418B3A' }
    'ARM64' = @{ Url = "$vdd/VirtualDisplayDriver-ARM64.Driver.Only.zip"; Tool = 'ARM64'
                 Hash = 'DCD487161469C726BAB60F174A7E7F70EE02AFD437CAD0D5C0E6755953DE5A25' }
}
$nefcon = @{ Url = 'https://github.com/nefarius/nefcon/releases/download/v1.14.0/nefcon_v1.14.0.zip'
             Hash = 'A15557DA24A9EFCA203158DE3B43B0EAF982DB231F0194031F1ED428BC13E669' }

function Get-Verified($url, $hash, $path) {
    Write-Host "Downloading $url"
    Invoke-WebRequest -Uri $url -OutFile $path -UseBasicParsing
    $got = (Get-FileHash -Path $path -Algorithm SHA256).Hash
    if ($got -ne $hash) { throw "The download does not match the expected file (SHA-256 $got). Nothing was installed." }
}

function Find-Device {
    Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Enum\ROOT\DISPLAY' -ErrorAction SilentlyContinue |
        Where-Object { (Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue).HardwareID -contains 'Root\MttVDD' }
}

$me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Please run this as administrator.'
    exit 5
}
if ([Environment]::OSVersion.Version.Build -lt 19041) {
    Write-Host 'Windows 10 version 2004 or later is needed.'
    exit 6
}
if (Find-Device) {
    Write-Host 'The Virtual Display Driver is already installed.'
    exit 0
}

$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
$pkg = $packages[$arch]
if (-not $pkg) { Write-Host "No driver for this processor ($arch)."; exit 7 }

$tmp = Join-Path $env:TEMP ('droidpane-driver-' + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    Get-Verified $pkg.Url $pkg.Hash "$tmp\driver.zip"
    Get-Verified $nefcon.Url $nefcon.Hash "$tmp\nefcon.zip"
    Expand-Archive "$tmp\driver.zip" "$tmp\driver"
    Expand-Archive "$tmp\nefcon.zip" "$tmp\nefcon"
    $dir = "$tmp\driver\VirtualDisplayDriver"
    $sig = Get-AuthenticodeSignature "$dir\mttvdd.cat"
    Write-Host "Driver signature: $($sig.Status), $($sig.SignerCertificate.Subject)"
    if ($sig.Status -ne 'Valid') { throw 'Windows does not accept the signature of the driver. Nothing was installed.' }

    # The driver reads its settings from this folder. Settings from an earlier install are kept.
    New-Item -ItemType Directory -Force -Path 'C:\VirtualDisplayDriver' | Out-Null
    if (-not (Test-Path 'C:\VirtualDisplayDriver\vdd_settings.xml')) {
        Copy-Item "$dir\vdd_settings.xml" 'C:\VirtualDisplayDriver\vdd_settings.xml'
    }
    Write-Host 'Installing. If Windows asks about the publisher "SignPath Foundation", choose Install.'
    Push-Location $tmp
    try { & "$tmp\nefcon\$($pkg.Tool)\nefconc.exe" install "$dir\MttVDD.inf" 'Root\MttVDD' }
    finally { Pop-Location }
    $code = $LASTEXITCODE
    $dev = $null
    for ($i = 0; $i -lt 20 -and -not $dev; $i++) { Start-Sleep -Milliseconds 500; $dev = Find-Device }
    if (-not $dev) { throw "The driver was not installed (code $code)." }

    # Off until a tablet connects; DroidPane switches it on and off.
    Start-Sleep -Seconds 3
    foreach ($d in $dev) { & pnputil.exe /disable-device "ROOT\DISPLAY\$($d.PSChildName)" | Out-Null }
    Write-Host 'Done. The extra monitor appears when a tablet connects.'
    exit 0
} catch {
    Write-Host "ERROR $($_.Exception.Message)"
    exit 1
} finally {
    Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

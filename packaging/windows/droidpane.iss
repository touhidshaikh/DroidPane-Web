; Inno Setup script. Built by build.ps1:  iscc /DAppVersion=0.3.0 droidpane.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6B0C2B0E-6E0B-4B53-9D8B-3C1D7F1A9E52}
AppName=DroidPane
AppVersion={#AppVersion}
AppPublisher=DroidPane
DefaultDirName={autopf}\DroidPane
DefaultGroupName=DroidPane
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
SetupIconFile=droidpane.ico
UninstallDisplayIcon={app}\DroidPane.exe
OutputDir=..\..\dist
OutputBaseFilename=DroidPane-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
MinVersion=10.0.19041
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "driver"; Description: "Install the free Virtual Display Driver (downloaded from GitHub; needed for a real extra monitor)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\..\stage\windows\DroidPane\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"
Source: "..\..\README.md"; DestDir: "{app}"
Source: "THIRD-PARTY.txt"; DestDir: "{app}"

[Icons]
Name: "{group}\DroidPane"; Filename: "{app}\DroidPane.exe"
Name: "{autodesktop}\DroidPane"; Filename: "{app}\DroidPane.exe"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\_internal\install-driver.ps1"""; StatusMsg: "Installing the display driver (your monitors may blink)..."; Tasks: driver; Flags: waituntilterminated
Filename: "{app}\DroidPane.exe"; Description: "Open DroidPane"; Flags: postinstall nowait skipifsilent shellexec

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/im DroidPane.exe /f"; Flags: runhidden; RunOnceId: "stopapp"
Filename: "taskkill.exe"; Parameters: "/im droidpane-daemon.exe /f"; Flags: runhidden; RunOnceId: "stopdaemon"
Filename: "{app}\droidpane-daemon.exe"; Parameters: "--cleanup"; Flags: runhidden; RunOnceId: "monitoroff"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=DroidPane"; Flags: runhidden; RunOnceId: "firewall"
Filename: "schtasks.exe"; Parameters: "/delete /f /tn DroidPane"; Flags: runhidden; RunOnceId: "autostart"

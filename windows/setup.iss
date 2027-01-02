; Makes the installer. It installs for one Windows account and needs no admin rights.
#define File FileOpen("VERSION")
#define Version Trim(FileRead(File))
[Setup]
AppId={{6F0B7C52-5B0E-4E0D-9C1B-0A6E8E3B2D71}
AppName=Kuraboshi
AppVersion={#Version}
AppPublisher=Kuraboshi
AppPublisherURL=https://github.com/PGNGamer/kuraboshi
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\Kuraboshi
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
MinVersion=10.0.18362
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=out
OutputBaseFilename=Kuraboshi-Windows-Setup
SetupIconFile=kuraboshi.ico
UninstallDisplayIcon={app}\Kuraboshi.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=force
RestartApplications=no

[Tasks]
Name: desktop; Description: "Add an icon to the desktop"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{localappdata}\Kuraboshi\update"
; Up to 1.0.1 this was a 32-bit file that the 64-bit app couldn't use
Type: files; Name: "{app}\WebView2Loader.dll"

[Files]
Source: "bin\Release\net48\*"; DestDir: "{app}"; Excludes: "*.pdb,*.xml,\WebView2Loader.dll"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Kuraboshi"; Filename: "{app}\Kuraboshi.exe"
Name: "{autodesktop}\Kuraboshi"; Filename: "{app}\Kuraboshi.exe"; Tasks: desktop

[Run]
Filename: "{app}\Kuraboshi.exe"; Description: "Open Kuraboshi"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Kuraboshi.exe"; Flags: nowait; Check: WizardSilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/f /im Kuraboshi.exe"; Flags: runhidden; RunOnceId: "stop"
Filename: "{app}\Kuraboshi.exe"; Parameters: "--goodbye"; RunOnceId: "goodbye"

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\Kuraboshi"

[Code]
function InitializeSetup(): Boolean;
var
  Release: Cardinal;
begin
  Result := RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full', 'Release', Release) and (Release >= 528040);
  if not Result then
    MsgBox('Kuraboshi needs a newer Windows 10. Run Windows Update, then try again.', mbError, MB_OK);
end;

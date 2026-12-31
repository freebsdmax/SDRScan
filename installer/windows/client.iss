#define MyAppName "SDR Scan Client"
#ifndef MyAppVersion
  #define MyAppVersion "0.2.6f"
#endif
#define MyAppExe "SdrScan.exe"
#define MyAppId "C41B7E92-5A6D-4F18-8B27-9D0E4A6C2F53"

[Setup]
AppId={{{#MyAppId}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=SDR Scan
SetupIconFile=client.ico
DefaultDirName={autopf}\SDR Scan Client
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\..\dist\windows
OutputBaseFilename=SDRScan-Client-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\{#MyAppExe}

[Files]
Source: "..\..\dist\windows\client-build\SdrScan.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows\client-build\dsd-fme\*"; DestDir: "{app}\dsd-fme"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "client\README.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\SDR Scan Client"; Filename: "{app}\{#MyAppExe}"; WorkingDir: "{app}"
Name: "{group}\Uninstall SDR Scan Client"; Filename: "{uninstallexe}"
Name: "{autodesktop}\SDR Scan Client"; Filename: "{app}\{#MyAppExe}"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{commonstartup}\SDR Scan Client"; Filename: "{app}\{#MyAppExe}"; WorkingDir: "{app}"; Tasks: autostart

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"
Name: "autostart"; Description: "Start the client automatically with Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "Start SDR Scan Client"; Flags: nowait postinstall skipifsilent
; Silent self-update (/UPDATE=1): start the updated client again.
Filename: "{app}\{#MyAppExe}"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
function IsUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

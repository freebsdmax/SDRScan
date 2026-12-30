#define MyAppName "SDR Scan Server"
#ifndef MyAppVersion
  #define MyAppVersion "0.2.6e"
#endif
#define MyAppExe "sdrscan-server.exe"
#define MyAppId "8F2A1C64-7B3E-4D2A-9E51-3C6B0A1D5E71"

[Setup]
AppId={{{#MyAppId}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=SDR Scan
SetupIconFile=server.ico
DefaultDirName={autopf}\SDR Scan Server
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\..\dist\windows
OutputBaseFilename=SDRScan-Server-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\SdrScanServerGui.exe

[Files]
Source: "..\..\dist\windows\server-gui-build\SdrScanServerGui.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows\build\sdrscan-server.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows\build\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\dist\windows\build\sdrscan-server-rust.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows\build\sdrscan-agent.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\dist\windows\build\sdr_dsp.dll"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "..\..\vendor\windows-uhd\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
Source: "..\..\vendor\windows-sdrplay\SDRplay_RSP_API-Windows-3.15.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Tasks: sdrplay
Source: "..\..\vendor\windows-rtlsdr\*"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\vendor\windows-hackrf\*"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\vendor\windows-dsd-fme\*"; DestDir: "{app}\dsd-fme"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "server\README.txt"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SdrScanAgent"; ValueData: """{app}\sdrscan-agent.exe"""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SdrScanServerGui"; ValueData: """{app}\SdrScanServerGui.exe"" --start"; Flags: uninsdeletevalue

[Icons]
Name: "{group}\SDR Scan Server"; Filename: "{app}\SdrScanServerGui.exe"; WorkingDir: "{app}"
Name: "{group}\SDR Scan Agent (фоновий процес)"; Filename: "{app}\sdrscan-agent.exe"; WorkingDir: "{app}"
Name: "{group}\SDR Scan Server (console)"; Filename: "{app}\sdrscan-server.exe"; WorkingDir: "{app}"
Name: "{group}\SDR Scan Server (Rust, console)"; Filename: "{app}\sdrscan-server-rust.exe"; WorkingDir: "{app}"
Name: "{group}\Zadig (драйвер RTL-SDR)"; Filename: "{app}\zadig.exe"; WorkingDir: "{app}"
Name: "{group}\UHD — знайти USRP (uhd_find_devices)"; Filename: "{app}\uhd-find-devices.cmd"; WorkingDir: "{app}"
Name: "{group}\UHD — діагностика USRP (uhd_usrp_probe)"; Filename: "{app}\uhd-usrp-probe.cmd"; WorkingDir: "{app}"
Name: "{group}\Uninstall SDR Scan Server"; Filename: "{uninstallexe}"
Name: "{autodesktop}\SDR Scan Server"; Filename: "{app}\SdrScanServerGui.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"
Name: "firewall"; Description: "Open TCP ports 47391-47392 in Windows Firewall"; GroupDescription: "Network:"; Flags: checkedonce
Name: "sdrplay"; Description: "SDRplay API 3.15 + RSP driver (for SDRplay RSP receivers)"; GroupDescription: "SDRplay:"

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""SDR Scan Server"" dir=in action=allow protocol=TCP localport=47391"; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""SDR Scan Agent"" dir=in action=allow protocol=TCP localport=47392"; Flags: runhidden; Tasks: firewall
Filename: "{sys}\cmd.exe"; Parameters: "/c ""{app}\uhd-usbdriver\install-uhd-drivers.cmd"""; StatusMsg: "Встановлення USB-драйвера Ettus USRP B200mini (для всіх користувачів)…"; Flags: runhidden waituntilterminated
Filename: "{tmp}\SDRplay_RSP_API-Windows-3.15.exe"; Parameters: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-"; StatusMsg: "Встановлення SDRplay API та драйвера RSP…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{sys}\cmd.exe"; Parameters: "/c sc.exe failure SDRplayAPIService reset= 86400 actions= restart/5000/restart/10000/restart/30000 >nul 2>&1 || exit /b 0"; StatusMsg: "Налаштування автоперезапуску служби SDRplay…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{sys}\cmd.exe"; Parameters: "/c sc.exe start SDRplayAPIService >nul 2>&1 || exit /b 0"; StatusMsg: "Запуск служби SDRplayAPIService…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{app}\zadig.exe"; Description: "Встановити драйвер RTL-SDR (Zadig: виберіть донгл → WinUSB → Replace Driver)"; Flags: postinstall nowait skipifsilent
Filename: "{app}\sdrscan-agent.exe"; Description: "Start SDR Scan Agent"; Flags: nowait runasoriginaluser
Filename: "{app}\SdrScanServerGui.exe"; Parameters: "--start"; Description: "Start SDR Scan Server GUI"; Flags: nowait runasoriginaluser
; Silent self-update from the client (installer /UPDATE=1): restart the
; server GUI after the files have been replaced.
Filename: "{app}\SdrScanServerGui.exe"; Parameters: "--start"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
function IsUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM sdrscan-agent.exe', '',
       SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM sdrscan-agent.exe', '',
         SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

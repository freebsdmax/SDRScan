#define MyAppName "SDR Scan Server"
#ifndef MyAppVersion
  #define MyAppVersion "0.2.7"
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
Filename: "{sys}\cmd.exe"; Parameters: "/c ""{app}\uhd-usbdriver\install-uhd-drivers.cmd"""; StatusMsg: "Встановлення USB-драйвера Ettus USRP B200mini (для всіх користувачів)…"; Flags: runhidden waituntilterminated; Check: not IsUpdate
Filename: "{tmp}\SDRplay_RSP_API-Windows-3.15.exe"; Parameters: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-"; StatusMsg: "Встановлення SDRplay API та драйвера RSP…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{sys}\cmd.exe"; Parameters: "/c sc.exe failure SDRplayAPIService reset= 86400 actions= restart/5000/restart/10000/restart/30000 >nul 2>&1 || exit /b 0"; StatusMsg: "Налаштування автоперезапуску служби SDRplay…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{sys}\cmd.exe"; Parameters: "/c sc.exe start SDRplayAPIService >nul 2>&1 || exit /b 0"; StatusMsg: "Запуск служби SDRplayAPIService…"; Flags: runhidden waituntilterminated; Tasks: sdrplay
Filename: "{app}\zadig.exe"; Description: "Встановити драйвер RTL-SDR (Zadig: виберіть донгл → WinUSB → Replace Driver)"; Flags: postinstall nowait skipifsilent
Filename: "{app}\sdrscan-agent.exe"; Description: "Start SDR Scan Agent"; Flags: nowait runasoriginaluser; Check: not IsUpdate
Filename: "{app}\SdrScanServerGui.exe"; Parameters: "--start"; Description: "Start SDR Scan Server GUI"; Flags: nowait runasoriginaluser; Check: not IsUpdate
; Silent self-update from the client (installer /UPDATE=1): restart the agent
; and server GUI after the files have been replaced (exactly one instance).
Filename: "{app}\sdrscan-agent.exe"; Flags: nowait runasoriginaluser; Check: IsUpdate
Filename: "{app}\SdrScanServerGui.exe"; Parameters: "--start"; Flags: nowait runasoriginaluser; Check: IsUpdate

[Code]
var
  ClientExeToRestart: string;
  ClientWasRunning: Boolean;

function IsUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

function FindClientExe(): string;
var
  loc: string;
begin
  Result := '';
  if RegQueryStringValue(HKLM,
       'Software\Microsoft\Windows\CurrentVersion\Uninstall\{C41B7E92-5A6D-4F18-8B27-9D0E4A6C2F53}_is1',
       'InstallLocation', loc) and (loc <> '') then
  begin
    if FileExists(AddBackslash(loc) + 'SdrScan.exe') then
      Result := AddBackslash(loc) + 'SdrScan.exe';
  end;
  if Result = '' then
  begin
    loc := ExpandConstant('{autopf}\SDR Scan Client\SdrScan.exe');
    if FileExists(loc) then Result := loc;
  end;
end;

procedure KillServerProcess(const ImageName: string);
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM ' + ImageName, '',
       SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  // The updater starts this installer from the running server core, then the
  // core exits.  The agent, GUI and (on the same PC) the WPF client may still
  // be alive: the client auto-launches the local agent when it disappears,
  // which starts the old core again and locks the .exe files.  Stop the local
  // client first, then all server processes, before replacing files.  Without
  // this, DeleteFile fails with code 5 and the silent install rolls back,
  // leaving the old version running after the "restart".
  ClientWasRunning := False;
  ClientExeToRestart := '';
  if IsUpdate() then
  begin
    ClientExeToRestart := FindClientExe();
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM SdrScan.exe', '',
         SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if ResultCode = 0 then ClientWasRunning := True;
    Sleep(300);
  end;
  KillServerProcess('SdrScanServerGui.exe');
  KillServerProcess('sdrscan-agent.exe');
  KillServerProcess('sdrscan-server-rust.exe');
  KillServerProcess('sdrscan-server.exe');
  KillServerProcess('rtl_tcp.exe');
  KillServerProcess('sdrscan-uhd-bridge.exe');
  KillServerProcess('dsd-fme.exe');
  Sleep(800);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if (CurStep = ssDone) and ClientWasRunning and
     (ClientExeToRestart <> '') and FileExists(ClientExeToRestart) then
    ExecAsOriginalUser(ClientExeToRestart, '', ExtractFileDir(ClientExeToRestart),
                       SW_SHOWNORMAL, ewNoWait, ResultCode);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM sdrscan-agent.exe', '',
         SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;
